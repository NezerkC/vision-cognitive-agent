"""The LanceDB manager must import and work without torch/transformers installed."""

import importlib
import sys

import pytest

MODULE = "memoria.lancedb_manager"


@pytest.fixture
def lancedb_without_torch(monkeypatch):
    """Re-import the module while torch and transformers raise ImportError."""
    monkeypatch.setitem(sys.modules, "torch", None)
    monkeypatch.setitem(sys.modules, "transformers", None)
    monkeypatch.delitem(sys.modules, MODULE, raising=False)
    module = importlib.import_module(MODULE)
    yield module
    sys.modules.pop(MODULE, None)


def test_module_imports_without_torch(lancedb_without_torch):
    assert hasattr(lancedb_without_torch, "BGEM3Embedder")
    assert "torch" not in vars(lancedb_without_torch)


def test_frozen_embedder_uses_hash_vectors_without_torch(lancedb_without_torch, monkeypatch, caplog):
    monkeypatch.setattr(lancedb_without_torch, "neural_embeddings_available", lambda: False)
    with caplog.at_level("WARNING", logger="LanceDBManager"):
        embedder = lancedb_without_torch.BGEM3Embedder()
    assert embedder.model_id == lancedb_without_torch.MOCK_EMBEDDER_ID
    assert embedder.model is None
    assert any("without torch" in record.getMessage() for record in caplog.records)
    vector = embedder.embed_query("hola mundo")
    assert len(vector) == 1024
    assert vector == embedder.embed_query("hola mundo")


def test_storage_paths_resolve_under_data_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("VISION_DATA_DIR", str(tmp_path))
    config = tmp_path / "config"
    config.mkdir()
    (config / "memory_tiering.yaml").write_text(
        "storage:\n  ssd_hot:\n    path: memoria_activa\n  hdd_cold:\n    path: archivo_profundo\n",
        encoding="utf-8",
    )
    from memoria.lancedb_manager import LanceDBManager

    manager = LanceDBManager()
    assert manager.db_path == str(tmp_path / "memoria_activa")
    assert manager.cold_db_path == str(tmp_path / "archivo_profundo")


def test_absolute_storage_paths_are_kept(monkeypatch, tmp_path):
    monkeypatch.setenv("VISION_DATA_DIR", str(tmp_path / "data"))
    config = tmp_path / "data" / "config"
    config.mkdir(parents=True)
    hot = tmp_path / "ssd" / "hot"
    (config / "memory_tiering.yaml").write_text(
        f"storage:\n  ssd_hot:\n    path: '{hot.as_posix()}'\n",
        encoding="utf-8",
    )
    from memoria.lancedb_manager import LanceDBManager

    manager = LanceDBManager()
    assert manager.db_path == str(hot)
    assert manager.cold_db_path == str(tmp_path / "data" / "memoria_historica")
