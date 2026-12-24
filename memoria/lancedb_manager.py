import asyncio
import importlib.util
import json
import logging
import os
import re
import sys
from datetime import timedelta

import lancedb
import pyarrow as pa
import yaml
from langchain_text_splitters import RecursiveCharacterTextSplitter

from core import paths
from core.adapters.ingest_audit import JsonlIngestAudit
from core.domain.ingest_gate import (
    DUPLICATE,
    Discard,
    IngestConfig,
    closest,
    content_id,
    normalize_text,
    split_duplicates,
)
from core.ports.ingest import IngestAuditPort

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] LobeTemporal: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("LanceDBManager")

DEFAULT_HOT_PATH = "memoria_activa"
DEFAULT_COLD_PATH = "memoria_historica"


def _resolve_storage_path(path: str) -> str:
    """Relative storage paths from memory_tiering.yaml live under the writable data root."""
    if os.path.isabs(path):
        return os.path.normpath(path)
    return str(paths.data_path(path))


def sql_string_literal(value: str) -> str:
    """Quote a value as a SQL string literal for LanceDB filters (they accept no bound parameters)."""
    return "'" + value.replace("'", "''") + "'"


def emotion_where_clause(emotion_filter: str | None) -> str | None:
    """Build the metadata LIKE filter for an emotion, or None when there is nothing safe to filter by."""
    if not emotion_filter or emotion_filter == "neutral":
        return None
    if not re.fullmatch(r"[\w-]+", emotion_filter):
        logger.warning(f"Ignoring invalid emotion filter: {emotion_filter!r}")
        return None
    return f"metadata LIKE '%{emotion_filter}%'"


class EmbedderUnavailableError(RuntimeError):
    """The embedding model could not be loaded."""


class EmbedderMismatchError(RuntimeError):
    """A vector store holds vectors from a different (or unrecorded) embedder than the current one."""


MOCK_EMBEDDER_ID = "mock-hash"
EMBEDDER_RECORD = "embedder.json"


def neural_embeddings_available() -> bool:
    """False only in a frozen build packaged without torch, which cannot be fixed by installing anything.

    In a source checkout a missing torch is an error the user can fix, so it stays loud (EmbedderUnavailableError).
    """
    return not paths.is_frozen() or importlib.util.find_spec("torch") is not None


class BGEM3Embedder:
    """BGE-M3 sentence embeddings (1024 dimensions).

    force_mock=True returns deterministic bag-of-words hash vectors for tests and explicit mock runs. Those are
    recorded as MOCK_EMBEDDER_ID, so check_embedder_compatibility() never lets them mix with real vectors.
    A frozen build without torch always runs in this mode.
    """

    dimension = 1024

    def __init__(self, model_name="BAAI/bge-m3", force_mock=False):
        self.force_mock = force_mock
        self.model_id = MOCK_EMBEDDER_ID if force_mock else model_name
        self.model = None
        self.tokenizer = None
        self._torch = None
        self.device = "cpu"
        if not force_mock and not neural_embeddings_available():
            logger.warning("This build ships without torch: memory search uses lexical hash vectors, not BGE-M3.")
            self.force_mock, self.model_id = True, MOCK_EMBEDDER_ID
        if self.force_mock:
            return
        try:
            # Heavy dependencies are imported lazily so the module imports without them.
            import torch
            from transformers import AutoModel, AutoTokenizer

            self._torch = torch
            logger.info(f"Loading local BGE-M3 embedding model: {model_name}...")
            self.tokenizer = AutoTokenizer.from_pretrained(model_name)
            self.model = AutoModel.from_pretrained(model_name)
            self.device = "cuda" if torch.cuda.is_available() else "cpu"
            self.model.to(self.device)
            logger.info(f"BGE-M3 loaded on device: {self.device}")
        except Exception as e:
            raise EmbedderUnavailableError(
                f"Could not load the embedding model {model_name}: {e}. It downloads from Hugging Face on first use; "
                "check the connection and disk space, or set modos_mock.lancedb_manager: true in "
                "config/arranque.yaml to run with mock vectors."
            ) from e

    def embed_query(self, text: str) -> list[float]:
        if self.force_mock:
            return self._hash_vector(text)
        inputs = self.tokenizer(text, padding=True, truncation=True, max_length=8192, return_tensors="pt")
        inputs = {k: v.to(self.device) for k, v in inputs.items()}
        torch = self._torch
        with torch.no_grad():
            outputs = self.model(**inputs)
        # BGE-M3: extract normalized CLS token embedding
        cls_embeddings = outputs.last_hidden_state[:, 0, :]
        normalized_embeddings = torch.nn.functional.normalize(cls_embeddings, p=2, dim=1)
        return normalized_embeddings[0].tolist()

    def _hash_vector(self, text: str) -> list[float]:
        import hashlib

        vector = [0.0] * self.dimension
        for word in re.findall(r"\w+", text.lower()):
            vector[int(hashlib.md5(word.encode("utf-8")).hexdigest(), 16) % self.dimension] += 1.0
        norm = sum(x * x for x in vector) ** 0.5
        return [x / norm for x in vector] if norm > 0 else vector


def _embedder_record(embedder) -> dict:
    return {"model_id": embedder.model_id, "dimension": embedder.dimension}


def _write_embedder_record(db_path: str, embedder) -> None:
    os.makedirs(db_path, exist_ok=True)
    with open(os.path.join(db_path, EMBEDDER_RECORD), "w", encoding="utf-8") as f:
        json.dump(_embedder_record(embedder), f)


def read_embedder_id(db_path: str) -> str | None:
    """Model id recorded for a store, or None when it has no readable record."""
    try:
        with open(os.path.join(db_path, EMBEDDER_RECORD), encoding="utf-8") as f:
            return json.load(f).get("model_id")
    except (OSError, json.JSONDecodeError):
        return None


def check_embedder_compatibility(db_path: str, embedder, has_rows: bool) -> None:
    """Refuse to mix vector spaces: the store must have been written by the current embedder.

    A new store records the embedder in embedder.json. A store with rows but no record predates this check and
    may hold the hash vectors older versions fell back to silently, so it must be re-indexed first.
    """
    current = _embedder_record(embedder)
    path = os.path.join(db_path, EMBEDDER_RECORD)
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            stored = json.load(f)
        if stored != current:
            raise EmbedderMismatchError(
                f"The vectors in '{db_path}' were made with {stored.get('model_id')} ({stored.get('dimension')} "
                f"dims) but the current embedder is {current['model_id']} ({current['dimension']} dims). Run "
                f"`python -m memoria.reindex {db_path}` to recompute them, or switch back to the previous embedder."
            )
        return
    # Frozen builds never shipped torch before stores were recorded, so their unrecorded rows are hash vectors.
    known_lexical = embedder.model_id == MOCK_EMBEDDER_ID and not neural_embeddings_available()
    if has_rows and not known_lexical:
        raise EmbedderMismatchError(
            f"'{db_path}' holds vectors from an unrecorded embedder (older versions silently fell back to hash "
            f"vectors). Run `python -m memoria.reindex {db_path}` to recompute them with {current['model_id']}."
        )
    _write_embedder_record(db_path, embedder)


def reindex_store(db_path: str, embedder) -> int:
    """Recompute the vector of every row in every table from its text, then record the embedder.

    Returns the number of rows re-embedded. Full-text indexes on `text` are rebuilt because overwriting drops them.
    """
    db = lancedb.connect(db_path)
    total = 0
    for name in db.table_names():
        table = db.open_table(name)
        schema = table.schema
        if "vector" not in schema.names or "text" not in schema.names:
            continue
        rows = table.to_arrow().to_pylist()
        for row in rows:
            row["vector"] = embedder.embed_query(row["text"] or "")
        db.create_table(name, data=rows, schema=schema, mode="overwrite")
        if rows:
            try:
                db.open_table(name).create_fts_index("text", replace=True)
            except Exception as e:
                logger.warning(f"Could not rebuild the full-text index on '{name}': {e}")
        total += len(rows)
        logger.info(f"Re-embedded {len(rows)} rows in '{db_path}/{name}' with {embedder.model_id}.")
    _write_embedder_record(db_path, embedder)
    return total


class LanceDBManager:
    def __init__(self, host: str = "127.0.0.1", port: int = 5000):
        self.host = host
        self.port = port
        self.db_path = _resolve_storage_path(DEFAULT_HOT_PATH)
        self.cold_db_path = _resolve_storage_path(DEFAULT_COLD_PATH)
        self.ingest = IngestConfig()
        self.ingest_audit: IngestAuditPort = JsonlIngestAudit()
        self._save_lock = asyncio.Lock()  # two copies arriving together must not both pass the duplicate check
        self.load_config()
        self.db = None
        self.cold_db = None
        self.table = None
        self.cold_table = None
        self.embedder = None
        self.text_splitter = RecursiveCharacterTextSplitter(chunk_size=512, chunk_overlap=50)

    def load_config(self):
        try:
            with open(paths.config_path("memory_tiering.yaml"), encoding="utf-8") as f:
                config = yaml.safe_load(f)
            self.ingest = IngestConfig.from_mapping(config.get("ingestion"))
            storage_cfg = config.get("storage", {})
            self.db_path = _resolve_storage_path(storage_cfg.get("ssd_hot", {}).get("path", DEFAULT_HOT_PATH))
            self.cold_db_path = _resolve_storage_path(storage_cfg.get("hdd_cold", {}).get("path", DEFAULT_COLD_PATH))
            logger.info(f"Loaded storage paths: Hot='{self.db_path}', Cold='{self.cold_db_path}'")
        except Exception as e:
            logger.warning(f"Could not load memory_tiering.yaml: {e}. Defaulting paths.")
            self.db_path = _resolve_storage_path(DEFAULT_HOT_PATH)
            self.cold_db_path = _resolve_storage_path(DEFAULT_COLD_PATH)

    def init_db(self, mock_embedder=False, embedder=None):
        try:
            os.makedirs(self.db_path, exist_ok=True)
            os.makedirs(self.cold_db_path, exist_ok=True)

            # Several managers open these stores; without a zero interval each one keeps reading its own snapshot.
            self.db = lancedb.connect(self.db_path, read_consistency_interval=timedelta(0))
            self.cold_db = lancedb.connect(self.cold_db_path, read_consistency_interval=timedelta(0))

            # Setup BGE-M3 Embedding Client
            self.embedder = embedder or BGEM3Embedder(force_mock=mock_embedder)

            # PyArrow schema for our 4D spatial index matrix (Euclidean + Cosine)
            schema = pa.schema(
                [
                    ("vector", pa.list_(pa.float32(), self.embedder.dimension)),
                    ("text", pa.string()),
                    ("coordenada_x", pa.float32()),
                    ("coordenada_y", pa.float32()),
                    ("coordenada_z", pa.float32()),
                    ("coordenada_w", pa.float32()),  # Metadata emotion/gravity dimension
                    ("escala_magnitud", pa.string()),
                    ("metadata", pa.string()),
                ]
            )

            # Hot Tier Table (HNSW index)
            if "memoria_fractal" in self.db.table_names():
                self.table = self.db.open_table("memoria_fractal")
                logger.info("Opened existing Hot table 'memoria_fractal'.")
            else:
                self.table = self.db.create_table("memoria_fractal", schema=schema)
                logger.info("Created new Hot table 'memoria_fractal'.")
                try:
                    self.table.create_fts_index("text")
                    logger.info("Created FTS index on Hot table for hybrid search.")
                except Exception as e:
                    logger.warning(f"Could not create FTS index on Hot table: {e}")

            # Cold Tier Table (PQ index)
            if "memoria_fractal" in self.cold_db.table_names():
                self.cold_table = self.cold_db.open_table("memoria_fractal")
                logger.info("Opened existing Cold table 'memoria_fractal'.")
            else:
                self.cold_table = self.cold_db.create_table("memoria_fractal", schema=schema)
                logger.info("Created new Cold table 'memoria_fractal'.")
                try:
                    self.cold_table.create_fts_index("text")
                    logger.info("Created FTS index on Cold table.")
                except Exception as e:
                    logger.warning(f"Could not create FTS index on Cold table: {e}")

            check_embedder_compatibility(self.db_path, self.embedder, has_rows=self.table.count_rows() > 0)
            check_embedder_compatibility(self.cold_db_path, self.embedder, has_rows=self.cold_table.count_rows() > 0)

        except Exception as e:
            logger.critical(f"Failed to initialize database: {e}")
            raise e

    def build_hot_cold_indices(self):
        """Builds HNSW index for Hot tier and PQ index for Cold tier."""
        try:
            if self.table is not None and self.table.count_rows() >= 256:
                try:
                    self.table.create_index(metric="cosine", num_partitions=16, num_sub_vectors=64, index_type="IVF_PQ")
                    logger.info("Created HNSW/IVF index on Hot table.")
                except Exception as e:
                    logger.debug(f"Hot table index creation notice: {e}")

            if self.cold_table is not None and self.cold_table.count_rows() >= 256:
                try:
                    self.cold_table.create_index(
                        metric="cosine", num_partitions=16, num_sub_vectors=32, index_type="IVF_PQ"
                    )
                    logger.info("Created PQ index on Cold table.")
                except Exception as e:
                    logger.debug(f"Cold table PQ index creation notice: {e}")
        except Exception as e:
            logger.warning(f"Index build deferred: {e}")

    async def run(self):
        while True:
            try:
                logger.info("Connecting to event broker...")
                reader, writer = await asyncio.open_connection(self.host, self.port)
                logger.info("Connected to event broker.")

                # Subscribe to memory commands and system commands
                subscribe_msg = json.dumps({"action": "subscribe", "topics": ["canal.memoria", "system"]}) + "\n"
                writer.write(subscribe_msg.encode("utf-8"))
                await writer.drain()

                while True:
                    line = await reader.readline()
                    if not line:
                        break

                    try:
                        event = json.loads(line.decode("utf-8").strip())
                    except json.JSONDecodeError:
                        continue

                    topic = event.get("topic")
                    data = event.get("data", {})

                    if topic == "system" and data.get("action") == "purge":
                        logger.warning("System purge signal received. Resetting search states.")
                        continue

                    if topic == "canal.memoria":
                        action = data.get("action")
                        if action == "guardar":
                            asyncio.create_task(self.handle_guardar(writer, data))
                        elif action in ("buscar", "buscar_escrutinio"):
                            if action == "buscar_escrutinio":
                                data["escrutinio"] = True
                            asyncio.create_task(self.handle_buscar(writer, data))
                        else:
                            logger.warning(f"Unknown action received on canal.memoria: {action}")

            except Exception as e:
                logger.error(f"Error in LanceDB loop: {e}. Reconnecting in 5 seconds...")
                await asyncio.sleep(5)

    def _stored_texts(self, chunks: list[str], tables: list) -> set[str]:
        """Which of these exact texts are already stored in any of the tables."""
        where = f"text IN ({', '.join(sql_string_literal(c) for c in dict.fromkeys(chunks))})"
        return {
            text
            for table in tables
            for text in table.search().where(where).select(["text"]).limit(None).to_arrow()["text"].to_pylist()
        }

    def _similar_texts(self, vector: list[float], tables: list, limit: int = 5) -> list[str]:
        """Texts of the nearest stored vectors: the candidates to compare word by word."""
        return [
            text
            for table in tables
            for text in table.search(vector).select(["text", "_distance"]).limit(limit).to_arrow()["text"].to_pylist()
        ]

    async def _run_check(self, check, *args, default):
        """Run a gate lookup off the event loop. The gate fails open: losing a memory is worse than repeating it."""
        try:
            return await asyncio.get_running_loop().run_in_executor(None, check, *args)
        except Exception as e:
            logger.warning(f"Ingestion check failed, storing without it: {e}")
            return default

    async def _split_stored(self, chunks: list[str], tables: list) -> tuple[list[str], list[str]]:
        """Split chunks into (new, already stored); everything is new when the gate is off."""
        if not self.ingest.enabled:
            return chunks, []
        return split_duplicates(chunks, await self._run_check(self._stored_texts, chunks, tables, default=set()))

    async def _chunk_metadata(self, chunk: str, vector: list[float], meta: dict) -> dict:
        """The metadata of a chunk, marked when a stored memory is almost the same."""
        if not self.ingest.enabled:
            return meta
        tables = [t for t in (self.table, self.cold_table) if t is not None]
        candidates = await self._run_check(self._similar_texts, vector, tables, default=[])
        near = closest(chunk, candidates, self.ingest.near_duplicate_threshold)
        if near is None:
            return meta
        return {**meta, "near_duplicate_of": content_id(near[0]), "near_duplicate_similarity": round(near[1], 3)}

    async def handle_guardar(self, writer, data: dict) -> bool:
        """Clean, chunk, embed and store a memory in the hot or cold tier.

        Returns whether the memory is in the store, which is also true when an exact copy already was.
        """
        try:
            text = data.get("text", "")
            meta = data.get("metadata", {})
            if isinstance(meta, str):
                try:
                    meta = json.loads(meta)
                except Exception:
                    meta = {}

            # Extract 4D spatial metadata
            coord_x = float(data.get("coordenada_x", 0.0))
            coord_y = float(data.get("coordenada_y", 0.0))
            coord_z = float(data.get("coordenada_z", 0.0))
            coord_w = float(data.get("coordenada_w", 100.0))  # Emotional gravity / intrigue weight
            escala = str(data.get("escala_magnitud", "KB"))

            tier = meta.get("tier", "hot" if coord_w >= 70.0 else "cold")

            if text and self.ingest.enabled:
                text = normalize_text(text)
            if not text:
                logger.warning("Attempted to save empty text. Skipped.")
                return False

            # Chunk document using LangChain RecursiveCharacterTextSplitter
            chunks = self.text_splitter.split_text(text)

            # Save rows to designated LanceDB tier table
            # An empty LanceDB table is falsy (len 0), so test for None explicitly.
            to_hot = tier == "hot" or self.cold_table is None
            target_table = self.table if to_hot else self.cold_table
            if target_table is None:
                raise RuntimeError("Memory tables are not initialized.")

            # A copy only counts in the same tier or a hotter one: a cold original must not swallow a copy that now
            # carries more weight.
            tables = [t for t in ((self.table,) if to_hot else (self.table, self.cold_table)) if t is not None]
            chunks, duplicates = await self._split_stored(chunks, tables)

            rows = []
            loop = asyncio.get_running_loop()
            for chunk in chunks:
                vector = await loop.run_in_executor(None, self.embedder.embed_query, chunk)
                rows.append(
                    {
                        "vector": vector,
                        "text": chunk,
                        "coordenada_x": coord_x,
                        "coordenada_y": coord_y,
                        "coordenada_z": coord_z,
                        "coordenada_w": coord_w,
                        "escala_magnitud": escala,
                        "metadata": json.dumps(await self._chunk_metadata(chunk, vector, meta)),
                    }
                )

            if rows:
                # Embedding is slow and runs unlocked, so a copy may have been stored meanwhile: check again.
                async with self._save_lock:
                    new, late = await self._split_stored(chunks, tables)
                    if late:
                        rows = [row for row in rows if row["text"] in new]
                        duplicates += late
                    if rows:
                        target_table.add(rows)

            if duplicates:
                await self._report_duplicates(writer, duplicates, meta)
            logger.info(f"Saved {len(rows)} chunks to {tier.upper()} table ({len(duplicates)} already stored).")
            return True

        except Exception as e:
            logger.error(f"Database error during guardar operation: {e}")
            if writer:
                await self.publish_error(writer, f"Guardar failed: {str(e)}")
            return False

    async def _report_duplicates(self, writer, duplicates: list[str], meta: dict) -> None:
        """No discard is silent: each one goes to the audit file and, with a broker, to the bus."""
        ids = [content_id(chunk) for chunk in duplicates]
        self.ingest_audit.record([Discard(i, DUPLICATE, meta) for i in ids])
        if writer:
            await self._publish(writer, "canal.memoria.descartada", {"reason": DUPLICATE, "content_ids": ids})

    async def buscar_hibrido_rrf_impl(
        self,
        query: str,
        top_n: int = 5,
        k_rrf: int = 60,
        emotion_filter: str | None = None,
        vector: list[float] | None = None,
    ) -> list[dict]:
        """
        Executes Reciprocal Rank Fusion (RRF k=60) Hybrid Search combining dense vector similarity
        and Tantivy Full-Text Search (FTS). Calculates 4D spatial distance D² = X² + Y² + Z² + W².
        """
        import math

        if not query or not query.strip():
            return []

        loop = asyncio.get_running_loop()
        if vector is None and self.embedder is not None:
            vector = await loop.run_in_executor(None, self.embedder.embed_query, query)
        emotion_clause = emotion_where_clause(emotion_filter)

        # 1. Retrieve Vector Dense Search candidates from Hot & Cold tables
        vec_candidates = []
        for tbl in [self.table, self.cold_table]:
            if tbl is None:
                continue
            try:
                q = tbl.search(vector).limit(top_n * 3)
                if emotion_clause:
                    q = q.where(emotion_clause)
                vec_candidates.extend(q.to_list())
            except Exception as e:
                logger.debug(f"Dense vector query notice: {e}")

        # 2. Retrieve Full-Text Search (FTS) candidates from Hot & Cold tables
        fts_candidates = []
        for tbl in [self.table, self.cold_table]:
            if tbl is None:
                continue
            try:
                q = tbl.search(query, query_type="fts").limit(top_n * 3)
                if emotion_clause:
                    q = q.where(emotion_clause)
                fts_candidates.extend(q.to_list())
            except Exception as e:
                logger.debug(f"FTS search notice (Tantivy might be missing): {e}")

        # 3. Apply Reciprocal Rank Fusion (RRF k=60)
        rrf_scores: dict[str, float] = {}
        item_map: dict[str, dict] = {}

        for rank, item in enumerate(vec_candidates):
            text = item.get("text", "")
            if not text:
                continue
            key = text
            item_map[key] = item
            rrf_scores[key] = rrf_scores.get(key, 0.0) + (1.0 / (k_rrf + rank + 1))

        for rank, item in enumerate(fts_candidates):
            text = item.get("text", "")
            if not text:
                continue
            key = text
            item_map[key] = item
            rrf_scores[key] = rrf_scores.get(key, 0.0) + (1.0 / (k_rrf + rank + 1))

        # Fallback to dense if RRF was empty
        if not rrf_scores and vec_candidates:
            for rank, item in enumerate(vec_candidates):
                key = item.get("text", "")
                item_map[key] = item
                rrf_scores[key] = 1.0 / (k_rrf + rank + 1)

        # 4. Re-rank results using 4D Spatial Distance: D² = X² + Y² + Z² + W²
        combined_results = []
        for key, rrf_score in rrf_scores.items():
            r = item_map[key]
            cx = float(r.get("coordenada_x", 0.0))
            cy = float(r.get("coordenada_y", 0.0))
            cz = float(r.get("coordenada_z", 0.0))
            cw = float(r.get("coordenada_w", 0.0))

            d2 = cx * cx + cy * cy + cz * cz + cw * cw
            dist_4d = math.sqrt(d2)

            w_bonus = (cw / 100.0) * 0.2
            final_score = rrf_score + w_bonus

            meta = r.get("metadata", "{}")
            if isinstance(meta, str):
                try:
                    meta = json.loads(meta)
                except Exception:
                    meta = {}

            combined_results.append(
                {
                    "text": r.get("text"),
                    "coordenada_x": cx,
                    "coordenada_y": cy,
                    "coordenada_z": cz,
                    "coordenada_w": cw,
                    "distancia_4d": round(dist_4d, 4),
                    "rrf_score": round(rrf_score, 6),
                    "final_score": round(final_score, 6),
                    "escala_magnitud": r.get("escala_magnitud", "KB"),
                    "metadata": meta,
                }
            )

        combined_results.sort(key=lambda item: item["final_score"], reverse=True)
        return combined_results[:top_n]

    async def buscar_con_escrutinio_progresivo(
        self,
        query: str,
        top_k_inicial: int = 3,
        umbral_similitud_inicial: float = 0.7,
        max_intentos: int = 10,
        paso_adaptativo: int = 3,
        incremento_top_k: int = 2,
        decremento_umbral: float = 0.05,
        emotion_filter: str | None = None,
    ) -> dict:
        """
        Algoritmo de escrutinio progresivo que relaja dinámicamente top_k y umbral_similitud
        cada `paso_adaptativo` intentos (máximo `max_intentos`) si no se obtienen resultados
        suficientes dentro del umbral. Retorna metadatos de telemetría y fallback seguro.
        """
        if not query or not query.strip():
            return {
                "status": "fallback",
                "results": [],
                "telemetria": {
                    "intentos": 0,
                    "top_k_final": top_k_inicial,
                    "umbral_final": umbral_similitud_inicial,
                    "exito": False,
                    "motivo": "Consulta vacía",
                },
            }

        loop = asyncio.get_running_loop()
        query_vector = None
        if self.embedder is not None:
            query_vector = await loop.run_in_executor(None, self.embedder.embed_query, query)

        current_top_k = top_k_inicial
        current_umbral = umbral_similitud_inicial
        intentos = 0

        for intento in range(1, max_intentos + 1):
            intentos = intento
            candidatos = await self.buscar_hibrido_rrf_impl(
                query=query, top_n=current_top_k, emotion_filter=emotion_filter, vector=query_vector
            )

            filtrados = [c for c in candidatos if c.get("final_score", 0.0) >= current_umbral]

            if filtrados:
                logger.info(
                    f"Escrutinio progresivo exitoso en intento {intento}/{max_intentos}. "
                    f"Resultados: {len(filtrados)}, top_k: {current_top_k}, umbral: {current_umbral:.4f}"
                )
                return {
                    "status": "success",
                    "results": filtrados,
                    "telemetria": {
                        "intentos": intento,
                        "top_k_final": current_top_k,
                        "umbral_final": round(current_umbral, 4),
                        "exito": True,
                    },
                }

            if intento % paso_adaptativo == 0:
                current_top_k += incremento_top_k
                current_umbral = max(0.0, current_umbral - decremento_umbral)
                logger.info(
                    f"Escrutinio progresivo: relajando parámetros tras intento {intento}. "
                    f"Nuevo top_k: {current_top_k}, nuevo umbral: {current_umbral:.4f}"
                )

        logger.warning(
            f"Escrutinio progresivo agotó los {max_intentos} intentos sin superar el umbral. Activando fallback seguro."
        )
        return {
            "status": "fallback",
            "results": [],
            "telemetria": {
                "intentos": intentos,
                "top_k_final": current_top_k,
                "umbral_final": round(current_umbral, 4),
                "exito": False,
                "motivo": "Sin coincidencias dentro del margen de confianza",
            },
        }

    async def handle_buscar(self, writer, data: dict):
        query = data.get("query", "")
        top_n = data.get("top_n", 3)
        request_id = data.get("request_id", "default")
        emotion_filter = data.get("emotion_filter", "neutral")
        usar_escrutinio = data.get("escrutinio", False) or data.get("modo") == "escrutinio"

        if not query:
            return

        try:
            if usar_escrutinio:
                top_k_ini = data.get("top_k_inicial", top_n)
                umbral_ini = float(data.get("umbral_similitud_inicial", 0.7))
                max_int = int(data.get("max_intentos", 10))
                paso_adap = int(data.get("paso_adaptativo", 3))

                res = await self.buscar_con_escrutinio_progresivo(
                    query=query,
                    top_k_inicial=top_k_ini,
                    umbral_similitud_inicial=umbral_ini,
                    max_intentos=max_int,
                    paso_adaptativo=paso_adap,
                    emotion_filter=emotion_filter,
                )
                clean_results = res.get("results", [])
                status = res.get("status", "success")
                telemetria = res.get("telemetria", {})
            else:
                clean_results = await self.buscar_hibrido_rrf_impl(
                    query=query, top_n=top_n, emotion_filter=emotion_filter
                )
                status = "success"
                telemetria = None

            response_data = {"request_id": request_id, "results": clean_results, "status": status}
            if telemetria:
                response_data["telemetria"] = telemetria

            response = {"action": "publish", "topic": "canal.memoria.respuesta", "data": response_data}
            if writer:
                writer.write((json.dumps(response) + "\n").encode("utf-8"))
                await writer.drain()
            logger.info(f"Search completed for '{query}'. Found {len(clean_results)} items (status={status}).")

        except Exception as e:
            logger.error(f"Database error during buscar operation: {e}")
            if writer:
                await self.publish_error(writer, f"Buscar failed: {str(e)}")
                response = {
                    "action": "publish",
                    "topic": "canal.memoria.respuesta",
                    "data": {"request_id": request_id, "error": str(e), "status": "failed"},
                }
                try:
                    writer.write((json.dumps(response) + "\n").encode("utf-8"))
                    await writer.drain()
                except Exception:
                    pass

    async def publish_error(self, writer, error_msg: str):
        await self._publish(writer, "canal.memoria.error", {"error": error_msg})

    async def _publish(self, writer, topic: str, data: dict) -> None:
        if not writer:
            return
        try:
            event = {"action": "publish", "topic": topic, "data": data}
            writer.write((json.dumps(event) + "\n").encode("utf-8"))
            await writer.drain()
        except Exception as e:
            logger.error(f"Failed to publish to {topic}: {e}")


if __name__ == "__main__":
    mock_emb = "--mock" in sys.argv
    manager = LanceDBManager()
    try:
        manager.init_db(mock_embedder=mock_emb)
        asyncio.run(manager.run())
    except KeyboardInterrupt:
        logger.info("LanceDB Manager stopped.")
