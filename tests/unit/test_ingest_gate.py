"""Ingestion gate: normalization, exact duplicates, near-duplicate marks and the audit of every discard."""

import asyncio
import json
import threading

import pytest
import yaml

from core import paths
from core.adapters.ingest_audit import JsonlIngestAudit
from core.domain.ingest_gate import (
    Discard,
    IngestConfig,
    closest,
    content_id,
    normalize_text,
    similarity,
    split_duplicates,
)
from memoria.lancedb_manager import LanceDBManager

# --- Domain ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("cafe\u0301", "café"),  # NFC
        ("\ufeffhola", "hola"),  # byte order mark
        ("a\r\nb\rc", "a\nb\nc"),
        ("a\x00b\x07c", "abc"),  # control characters
        ("a  \t\nb ", "a\nb"),  # trailing whitespace
        ("a\n\n\n\n\nb", "a\n\nb"),
        ("\n\n  \n", ""),
        ("def f():\n    return  1\n\tx", "def f():\n    return  1\n\tx"),  # code keeps indentation and spacing
        ("👩\u200d💻", "👩\u200d💻"),  # joiners carry meaning
        ("bad \ud800 surrogate", "bad \ufffd surrogate"),  # cannot be stored as UTF-8
        ("Hola HOLA", "Hola HOLA"),
    ],
)
def test_normalize_text(raw, expected):
    assert normalize_text(raw) == expected
    assert normalize_text(expected) == expected


def test_content_id_depends_only_on_the_text():
    assert content_id("hola") == content_id("hola") != content_id("Hola")


def test_split_duplicates_keeps_order_and_drops_stored_and_repeated_chunks():
    assert split_duplicates(["a", "b", "a", "c"], stored={"c"}) == (["a", "b"], ["a", "c"])


def test_similarity_bounds():
    assert similarity("hola mundo", "Hola   MUNDO") == 1.0
    assert similarity("hola mundo", "xyz") == 0.0
    assert similarity("", "") == 0.0
    assert 0.8 < similarity("la reunión es a las 15", "la reunión es a las 16") < 1.0


def test_closest_picks_the_most_similar_above_the_threshold():
    candidates = ["la reunión es a las 16", "la reunión es mañana", "otra cosa"]
    assert closest("la reunión es a las 15", candidates, 0.8)[0] == "la reunión es a las 16"
    assert closest("nada que ver", candidates, 0.8) is None
    assert closest("la reunión es a las 15", [], 0.8) is None


def test_config_falls_back_on_missing_or_invalid_values():
    assert IngestConfig.from_mapping(None) == IngestConfig()
    assert IngestConfig.from_mapping({"enabled": "no", "near_duplicate_threshold": 7, "other": 1}) == IngestConfig()
    assert IngestConfig.from_mapping({"near_duplicate_threshold": True}) == IngestConfig()
    assert IngestConfig.from_mapping({"enabled": False, "near_duplicate_threshold": 0.9}) == IngestConfig(False, 0.9)


def test_shipped_config_matches_the_defaults():
    shipped = yaml.safe_load((paths.resource_dir() / "config" / "memory_tiering.yaml").read_text(encoding="utf-8"))
    assert set(shipped["ingestion"]) == {"enabled", "near_duplicate_threshold"}
    assert IngestConfig.from_mapping(shipped["ingestion"]) == IngestConfig()


# --- Audit ----------------------------------------------------------------------------------------------------


def test_audit_appends_one_line_per_discard_and_rotates(tmp_path):
    audit = JsonlIngestAudit(tmp_path / "sub" / "audit.jsonl", max_bytes=1)
    audit.record([Discard("id1", "duplicate", {"source": "ñ"}), Discard("id2", "duplicate", {})])

    lines = [json.loads(line) for line in audit.path.read_text(encoding="utf-8").splitlines()]
    assert [line["content_id"] for line in lines] == ["id1", "id2"]
    assert lines[0]["reason"] == "duplicate"
    assert lines[0]["metadata"] == {"source": "ñ"}
    assert lines[0]["at"] > 0

    audit.record([Discard("id3", "duplicate", {})])
    assert "id3" in audit.path.read_text(encoding="utf-8")
    assert "id1" in (tmp_path / "sub" / "audit.jsonl.1").read_text(encoding="utf-8")


def test_audit_never_raises(tmp_path):
    (tmp_path / "file").write_text("x")
    JsonlIngestAudit(tmp_path / "file" / "audit.jsonl").record([Discard("id", "duplicate", {})])


# --- Against a real temporary LanceDB -------------------------------------------------------------------------


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setenv("VISION_DATA_DIR", str(tmp_path))
    manager = LanceDBManager()
    manager.init_db(mock_embedder=True)
    return manager


async def save(manager, text, w=90.0, writer=None, **metadata):
    return await manager.handle_guardar(writer, {"text": text, "coordenada_w": w, "metadata": metadata})


def rows(table):
    table.checkout_latest()
    return table.to_arrow().to_pylist()


def texts(table):
    return [r["text"] for r in rows(table)]


def audit_lines(tmp_path):
    path = tmp_path / "ingest_audit.jsonl"
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


async def test_an_exact_copy_is_not_stored_twice_and_is_audited(manager, tmp_path):
    assert await save(manager, "it's a \\ memory\nwith 'quotes'", source="first") is True
    assert await save(manager, "it's a \\ memory  \r\nwith 'quotes'\n", source="second") is True

    assert texts(manager.table) == ["it's a \\ memory\nwith 'quotes'"]
    (line,) = audit_lines(tmp_path)
    assert line["reason"] == "duplicate"
    assert line["content_id"] == content_id("it's a \\ memory\nwith 'quotes'")
    assert line["metadata"]["source"] == "second"
    assert "memory" not in json.dumps(line)  # the text itself stays in the store only


async def test_a_similar_memory_is_stored_and_marked(manager, tmp_path):
    await save(manager, "la reunión es a las 15")
    await save(manager, "la reunión es a las 16", source="chat")
    await save(manager, "comprar pan")

    stored = {r["text"]: json.loads(r["metadata"]) for r in rows(manager.table)}
    assert len(stored) == 3
    marked = stored["la reunión es a las 16"]
    assert marked["near_duplicate_of"] == content_id("la reunión es a las 15")
    assert 0.8 < marked["near_duplicate_similarity"] < 1.0
    assert marked["source"] == "chat"
    assert "near_duplicate_of" not in stored["la reunión es a las 15"]
    assert "near_duplicate_of" not in stored["comprar pan"]
    assert audit_lines(tmp_path) == []


async def test_a_copy_with_more_weight_than_the_cold_original_is_stored(manager):
    await save(manager, "old idea", w=20.0)
    await save(manager, "old idea", w=20.0)
    assert (texts(manager.table), texts(manager.cold_table)) == ([], ["old idea"])

    await save(manager, "old idea", w=95.0)
    assert (texts(manager.table), texts(manager.cold_table)) == (["old idea"], ["old idea"])

    await save(manager, "old idea", w=20.0)
    assert (texts(manager.table), texts(manager.cold_table)) == (["old idea"], ["old idea"])


async def test_a_deleted_memory_can_be_saved_again(manager):
    await save(manager, "forget me")
    manager.table.delete("text = 'forget me'")
    await save(manager, "forget me")
    assert texts(manager.table) == ["forget me"]


async def test_only_the_new_chunks_of_a_document_are_stored(manager):
    first, second = "alpha " * 80, "omega " * 80
    await save(manager, first)
    before = texts(manager.table)
    await save(manager, f"{first}\n\n{second}")

    after = texts(manager.table)
    assert len(after) == len(set(after)) > len(before)
    assert any("omega" in t for t in after)


async def test_simultaneous_copies_are_stored_once(manager):
    assert await asyncio.gather(*(save(manager, "at the same time") for _ in range(8))) == [True] * 8
    assert texts(manager.table) == ["at the same time"]


async def test_a_slow_document_does_not_block_other_saves(manager, monkeypatch):
    release = threading.Event()
    embed = manager.embedder.embed_query

    def slow(text):
        if text == "slow":
            release.wait(10)
        return embed(text)

    monkeypatch.setattr(manager.embedder, "embed_query", slow)
    pending = asyncio.create_task(save(manager, "slow"))
    await asyncio.sleep(0)
    try:
        assert await asyncio.wait_for(save(manager, "fast"), timeout=5) is True
        assert not pending.done()
    finally:
        release.set()
    assert await pending is True


@pytest.mark.parametrize("broken", ["_stored_texts", "_similar_texts"])
async def test_a_failed_check_never_loses_the_memory(manager, monkeypatch, broken):
    def fail(*args):
        raise OSError("disk")

    monkeypatch.setattr(manager, broken, fail)
    assert await save(manager, "keep me") is True
    assert texts(manager.table) == ["keep me"]


async def test_text_that_normalizes_to_nothing_is_not_saved(manager):
    assert await save(manager, " \ufeff\r\n\x00 ") is False


async def test_disabled_gate_stores_text_as_received(manager, tmp_path):
    manager.ingest = IngestConfig(enabled=False)
    await save(manager, "cafe\u0301")
    await save(manager, "cafe\u0301")
    assert texts(manager.table) == ["cafe\u0301"] * 2
    assert audit_lines(tmp_path) == []


async def test_discards_are_published_on_the_bus(manager):
    class Writer:
        def __init__(self):
            self.events = []

        def write(self, raw):
            self.events.append(json.loads(raw))

        async def drain(self):
            pass

    writer = Writer()
    await save(manager, "once", writer=writer)
    assert writer.events == []
    await save(manager, "once", writer=writer)
    (event,) = writer.events
    assert event["topic"] == "canal.memoria.descartada"
    assert event["data"] == {"reason": "duplicate", "content_ids": [content_id("once")]}


def test_manager_reads_the_ingestion_block(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "memory_tiering.yaml").write_text("ingestion:\n  enabled: false\n", encoding="utf-8")
    monkeypatch.setenv("VISION_DATA_DIR", str(tmp_path))
    assert LanceDBManager().ingest.enabled is False
