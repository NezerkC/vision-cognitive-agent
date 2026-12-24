import httpx
import pytest

from core.adapters.huggingface_catalog import HuggingFaceCatalog, group_quants, parameter_count
from core.ports.model_catalog import CatalogError
from tests.unit.gguf_builder import build_gguf

META = {"general.architecture": "llama", "llama.block_count": 1, "tokenizer.ggml.tokens": ["x" * 50] * 20_000}
FILES = {
    "m-Q4_K_M.gguf": build_gguf(META, [("token_embd.weight", 3200), ("blk.0.attn_q.weight", 6400)]),
    "m-Q8_0.gguf": build_gguf(META, [("token_embd.weight", 6400), ("blk.0.attn_q.weight", 12800)]),
}


class FakeHub:
    """Serves the Hub API and redirects downloads to a CDN on another host, like the real one."""

    def __init__(self, files=FILES, ignore_range=False):
        self.files, self.ignore_range = files, ignore_range
        self.requests = []
        self.bytes_sent = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/api/models":
            return httpx.Response(200, json=[
                {"id": "org/m-GGUF", "downloads": 10, "likes": 2, "gated": False, "lastModified": "2026-12-01T00:00:00Z",
                 "gguf": {"total": "30000000000", "architecture": "llama", "context_length": "131072"}},
                {"id": "org/empty-GGUF"},
            ])  # fmt: skip
        if path.startswith("/api/models/"):
            siblings = [{"rfilename": name, "size": size} for name, (_, size) in self.files.items()]
            siblings += [{"rfilename": "mmproj-F16.gguf", "size": 9}, {"rfilename": "README.md", "size": 5}]
            return httpx.Response(200, json={"id": "org/m-GGUF", "sha": "abc123", "siblings": siblings, "gated": False})
        if request.url.host == "huggingface.co":
            return httpx.Response(302, headers={"location": f"https://cdn.example/{path.rsplit('/', 1)[-1]}"})
        data, _ = self.files[path.lstrip("/")]
        if self.ignore_range:
            return httpx.Response(200, content=data)
        start, end = (int(x) for x in request.headers["range"].removeprefix("bytes=").split("-"))
        self.bytes_sent += len(data[start : end + 1])
        return httpx.Response(206, content=data[start : end + 1])


def sizes(header):
    return {t.name: t.size for t in header.tensors}


def catalog(hub, token=None):
    return HuggingFaceCatalog(token=lambda: token, transport=httpx.MockTransport(hub))


async def test_search_returns_gguf_models_with_their_size():
    hub = FakeHub()

    first, second = await catalog(hub).search("muse glimmer", 20)

    assert (first.repo, first.parameters, first.downloads) == ("org/m-GGUF", 30e9, 10)
    assert second.parameters is None
    assert hub.requests[0].url.params["filter"] == "gguf"
    assert hub.requests[0].url.params["search"] == "muse glimmer"


@pytest.mark.parametrize(
    ("repo", "total", "expected"),
    [
        ("org/Qwen4-35B-A3B-GGUF", "27000000", 35e9),  # the Hub read a helper file
        ("org/Qwen4-35B-A3B-GGUF", "56000000000", 56e9),
        ("org/Qwen4-35B-A3B-GGUF", "20300000000", 35e9),  # and here, only its lookup table
        ("org/Llama-3.2-1B-GGUF", "1230000000", 1.23e9),
        ("org/tiny-GGUF", "27000000", 27e6),
        ("org/Some-7B-GGUF", None, 7e9),
    ],
)
def test_model_size_ignores_helper_files(repo, total, expected):
    assert parameter_count(repo, total) == pytest.approx(expected)


async def test_download_links_are_not_logged(caplog):
    """The Hub redirects to signed links, which give access to whoever reads the log."""
    caplog.set_level("INFO")
    client = catalog(FakeHub())
    listing = await client.quants("org/m-GGUF")
    await client.headers(listing, listing.quants)

    assert "cdn.example" not in caplog.text


async def test_reads_tensor_sizes_of_every_quant():
    listing = await catalog(FakeHub()).quants("org/m-GGUF")
    headers = await catalog(FakeHub()).headers(listing, listing.quants)

    assert [q.label for q in listing.quants] == ["Q4_K_M", "Q8_0"]
    assert sizes(headers["Q4_K_M"]) == {"token_embd.weight": 3200, "blk.0.attn_q.weight": 6400}
    assert sizes(headers["Q8_0"]) == {"token_embd.weight": 6400, "blk.0.attn_q.weight": 12800}


async def test_the_tokenizer_is_downloaded_only_once():
    hub = FakeHub()
    client = catalog(hub)
    listing = await client.quants("org/m-GGUF")

    await client.headers(listing, listing.quants)

    header_size = len(FILES["m-Q8_0.gguf"][0])
    assert hub.bytes_sent < 1.6 * header_size


async def test_a_server_that_ignores_ranges_still_works():
    client = catalog(FakeHub(ignore_range=True))
    listing = await client.quants("org/m-GGUF")

    assert set(await client.headers(listing, listing.quants)) == {"Q4_K_M", "Q8_0"}


async def test_split_models_are_merged():
    files = {
        "Q2/m-Q2_K-00001-of-00002.gguf": build_gguf(META, [("blk.0.attn_q.weight", 6400)]),
        "Q2/m-Q2_K-00002-of-00002.gguf": build_gguf({"split.no": 1}, [("per_layer_token_embd.weight", 32000)]),
    }
    hub = FakeHub({name.rsplit("/", 1)[-1]: value for name, value in files.items()})
    client = catalog(hub)
    listing = await client.quants("org/m-GGUF")

    header = (await client.headers(listing, listing.quants))["Q2_K"]

    assert len(listing.quants) == 1
    assert sizes(header) == {"blk.0.attn_q.weight": 6400, "per_layer_token_embd.weight": 32000}
    assert header.metadata["llama.block_count"] == 1


async def test_a_broken_file_does_not_hide_the_others():
    files = {**FILES, "m-Q2_K.gguf": (b"not a model" * 10, 110)}
    client = catalog(FakeHub(files))
    listing = await client.quants("org/m-GGUF")

    assert set(await client.headers(listing, listing.quants)) == {"Q4_K_M", "Q8_0"}


async def test_token_goes_to_hugging_face_but_not_to_the_download_host():
    hub = FakeHub()
    client = catalog(hub, token="test-token")
    listing = await client.quants("org/m-GGUF")
    await client.headers(listing, listing.quants)

    sent = {(r.url.host, r.headers.get("authorization")) for r in hub.requests}
    assert sent == {("huggingface.co", "Bearer test-token"), ("cdn.example", None)}


@pytest.mark.parametrize(
    "repo", ["", "sin-barra", "../../etc/passwd", "a/b/c", "org/m?x=1", "https://evil.example/a", "../b"]
)
async def test_invalid_repository_names_never_reach_the_network(repo):
    hub = FakeHub()

    with pytest.raises(CatalogError) as error:
        await catalog(hub).quants(repo)

    assert error.value.reason == "invalid"
    assert hub.requests == []


@pytest.mark.parametrize(
    ("status", "reason"), [(401, "auth"), (403, "auth"), (404, "not_found"), (429, "rate_limited"), (500, "offline")]
)
async def test_http_errors_are_classified(status, reason):
    with pytest.raises(CatalogError) as error:
        await catalog(lambda _: httpx.Response(status)).search("x", 5)

    assert error.value.reason == reason


async def test_no_connection_is_reported_as_offline():
    def fail(request):
        raise httpx.ConnectError("no network", request=request)

    with pytest.raises(CatalogError) as error:
        await catalog(fail).search("x", 5)

    assert error.value.reason == "offline"


def test_grouping_skips_helpers_and_names_each_quant():
    names = [
        "UD-IQ3_XXS/M-UD-IQ3_XXS-00001-of-00002.gguf", "UD-IQ3_XXS/M-UD-IQ3_XXS-00002-of-00002.gguf",
        "M-GSQ-RCO-IQ3_S.gguf", "M-BF16.gguf", "M-UD-Q4_K_XL.gguf", "mmproj-BF16.gguf", "gemma-4-26B-it-mmproj.gguf", "dflash-M-Q4_K.gguf",
        "MTP/mtp-M-Q8_0.gguf", "dspark-M-Q8_0.gguf", "imatrix.gguf", "engram/M-BF16.gguf_file",
    ]  # fmt: skip

    quants = {q.label: q.total_bytes for q in group_quants([(n, 10) for n in names])}

    assert quants == {"UD-IQ3_XXS": 20, "IQ3_S": 10, "BF16": 10, "UD-Q4_K_XL": 10}


def test_two_files_with_the_same_quant_keep_separate_names():
    quants = group_quants([("a-Q4_K_M.gguf", 1), ("b-Q4_K_M.gguf", 2)])

    assert sorted(q.label for q in quants) == ["a-Q4_K_M", "b-Q4_K_M"]
