import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.domain.gguf_header import GgufHeader, Tensor
from core.domain.model_fit import GIB, HardwareProfile
from core.model_finder import ModelFinder, low_bit_tuning
from core.ports.model_catalog import CatalogError, ModelSummary, QuantFile, RepoListing
from sentidos import rutas_modelos

HARDWARE = HardwareProfile("RTX 5060 Ti", 16, 14, 448, 32, 16, 96)


def quant(label, gb):
    return QuantFile(label, ((f"m-{label}.gguf", int(gb * GIB)),))


class FakeCatalog:
    def __init__(self, error=None, heads=1):
        self.error, self.heads, self.header_requests = error, heads, []

    async def search(self, query, limit):
        if self.error:
            raise CatalogError(self.error)
        base = {
            "downloads": 1,
            "likes": 1,
            "gated": False,
            "updated": None,
            "architecture": "llama",
            "max_context": 4096,
        }
        sizes = {"small": 8e9, "medium": 45e9, "large": 70e9, "huge": 400e9, "unknown": None}
        return [ModelSummary(repo=f"org/{name}", parameters=p, **base) for name, p in sizes.items()]

    async def quants(self, repo):
        sizes = (("Q2_K", 6), ("Q4_K_M", 12), ("Q6_K", 13), ("Q8_0", 25), ("BF16", 90), ("broken", 7))
        return RepoListing(repo, "sha1", False, "mit", tuple(quant(*s) for s in sizes))

    async def headers(self, listing, quants):
        self.header_requests.append([q.label for q in quants])
        meta = {"general.architecture": "llama", "llama.block_count": 1, "llama.context_length": 131072,
                "llama.embedding_length": 128 * self.heads, "llama.attention.head_count": self.heads}  # fmt: skip
        return {
            q.label: GgufHeader(
                meta, (Tensor("blk.0.attn_q.weight", q.total_bytes, 24 * GIB), Tensor("output.weight", 0, 0))
            )
            for q in quants
            if q.label != "broken"
        }


class FakeProbe:
    def read(self):
        return HARDWARE


@pytest.fixture
def finder():
    return ModelFinder(FakeCatalog(), FakeProbe())


async def test_search_says_what_fits_before_reading_any_header(finder):
    results = await finder.search("llama")

    assert {r["repo"]: r["reach"] for r in results} == {
        "org/small": "gpu",
        "org/medium": "compressed",
        "org/large": "mixed",
        "org/huge": "none",
        "org/unknown": None,
    }


async def test_recommends_the_best_quant_that_fits_entirely_in_the_gpu(finder):
    report = await finder.analyze("org/m", 8192)

    assert report["recommended"] == "Q6_K"
    placements = {q["label"]: q["fit"] and q["fit"]["placement"] for q in report["quants"]}
    assert placements == {
        "Q2_K": "gpu",
        "broken": None,
        "Q4_K_M": "gpu",
        "Q6_K": "gpu",
        "Q8_0": "mixed",
        "BF16": "none",
    }


async def test_models_that_cannot_fit_are_not_downloaded_even_in_part(finder):
    await finder.analyze("org/m", 8192)

    assert "BF16" not in finder.catalog.header_requests[0]


async def test_each_version_says_how_close_it_is_to_the_original(finder):
    report = await finder.analyze("org/m", 8192)

    fidelities = {q["label"]: q.get("fidelity") for q in report["quants"]}
    assert fidelities["Q2_K"] == "low"
    assert fidelities["Q6_K"] == "high"
    assert fidelities["broken"] is None


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        (("unsloth/gemma-4-26B-A4B-it-qat-GGUF", "UD-Q4_K_XL"), "qat"),
        (("ISTA-DASLab/Muse-Glimmer-1.5-30B-GSQ-RCO-GGUF", "IQ3_XXS"), "optimized"),
        (("org/qatar-7B-GGUF", "Q4_K_M"), None),
    ],
)
def test_low_bit_tuning_is_read_from_the_name(names, expected):
    assert low_bit_tuning(*names) == expected


async def test_a_separate_lookup_table_counts_as_ram_and_is_not_a_version():
    """Qwen4 ships a table in its own file: every version needs it, and it is useless alone."""

    class WithTable(FakeCatalog):
        async def quants(self, repo):
            return RepoListing(repo, "sha1", False, "mit", (quant("Q4_K_M", 12), quant("ngram-Q8_0", 10)))

        async def headers(self, listing, quants):
            headers = await super().headers(listing, quants)
            table = (Tensor("per_layer_token_embd.weight", 10 * GIB, 10 * GIB),)
            headers["ngram-Q8_0"] = GgufHeader({"general.architecture": "llama"}, table)
            return headers

    report = await ModelFinder(WithTable(), FakeProbe()).analyze("org/m", 8192)

    assert [q["label"] for q in report["quants"]] == ["Q4_K_M"]
    assert report["quants"][0]["fit"]["ram_gb"] >= 10
    assert report["table_file"] == {"label": "ngram-Q8_0", "size_gb": 10}


async def test_no_compressed_cache_is_suggested_when_it_would_not_improve_the_version(finder):
    assert (await finder.analyze("org/m", 8192))["kv_suggestion"] is None


async def test_kv_suggestion_names_the_version_and_the_risk():
    # 13 GB of weights and 1.5 GB of cache: too much for 16 GB of VRAM until the cache is halved.
    finder = ModelFinder(FakeCatalog(heads=96), FakeProbe())

    report = await finder.analyze("org/m", 32768)

    assert report["recommended"] == "Q4_K_M"
    assert report["kv_suggestion"] == {"kv_cache": "q8_0", "label": "Q6_K", "risk": "unknown"}


async def test_changing_the_context_does_not_read_the_headers_again(finder):
    small = await finder.analyze("org/m", 4096)
    large = await finder.analyze("org/m", 131072)

    assert len(finder.catalog.header_requests) == 1
    assert large["quants"][0]["fit"]["vram_gb"] > small["quants"][0]["fit"]["vram_gb"]


def client(monkeypatch, catalog):
    monkeypatch.setattr(rutas_modelos, "_finder", ModelFinder(catalog, FakeProbe()))
    app = FastAPI()
    app.include_router(rutas_modelos.router)
    return TestClient(app)


def test_routes_return_hardware_search_and_analysis(monkeypatch):
    http = client(monkeypatch, FakeCatalog())

    hardware = http.get("/api/modelos/hardware").json()
    found = http.get("/api/modelos/huggingface/buscar", params={"q": "llama"}).json()
    report = http.get(
        "/api/modelos/huggingface/analizar", params={"repo": "org/m", "contexto": 8192, "kv": "q8_0"}
    ).json()

    assert hardware["hardware"]["gpu_name"] == "RTX 5060 Ti"
    assert found["models"][0]["repo"] == "org/small"
    assert report["recommended"] == "Q6_K"


@pytest.mark.parametrize(
    ("reason", "status"), [("auth", 401), ("rate_limited", 429), ("offline", 502), ("not_found", 404)]
)
def test_catalog_failures_have_a_message_for_the_user(monkeypatch, reason, status):
    response = client(monkeypatch, FakeCatalog(error=reason)).get("/api/modelos/huggingface/buscar", params={"q": "x"})

    assert response.status_code == status
    assert response.json()["reason"] == reason
    assert response.json()["message"]


@pytest.mark.parametrize("contexto", [0, -1, 10_000_000])
def test_context_out_of_range_is_rejected(monkeypatch, contexto):
    http = client(monkeypatch, FakeCatalog())

    response = http.get("/api/modelos/huggingface/analizar", params={"repo": "org/m", "contexto": contexto})

    assert response.status_code == 422


def test_gateway_serves_the_model_finder():
    from sentidos import sistema_periferico as gateway

    assert gateway.app.url_path_for("search_models") == "/api/modelos/huggingface/buscar"
