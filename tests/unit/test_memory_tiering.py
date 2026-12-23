"""Hot/cold tier routing and the pineal move between tiers, against real temporary LanceDB stores."""

import json

import pytest

from core import paths
from daemons.pineal_daemon import PinealDaemon
from memoria.lancedb_manager import LanceDBManager


def test_suite_never_uses_the_checkout_as_data_dir():
    assert paths.data_dir().resolve() != paths.resource_dir().resolve()
    assert paths.config_path("memory_tiering.yaml").is_file()


@pytest.fixture
def data_root(tmp_path, monkeypatch):
    monkeypatch.setenv("VISION_DATA_DIR", str(tmp_path))
    return tmp_path


@pytest.fixture
def manager(data_root):
    manager = LanceDBManager()
    manager.init_db(mock_embedder=True)
    return manager


@pytest.fixture
def pineal(manager):
    """Like in the orchestrator, the daemon opens the same stores through its own manager."""
    daemon = PinealDaemon(is_mock=True)
    daemon.cerebelo.init_memory(mock_embedder=True)
    return daemon


def row(manager, text, w):
    return {
        "vector": manager.embedder.embed_query(text),
        "text": text,
        "coordenada_x": 0.0,
        "coordenada_y": 0.0,
        "coordenada_z": 0.0,
        "coordenada_w": w,
        "escala_magnitud": "KB",
        "metadata": json.dumps({"source": "test"}),
    }


def texts(table):
    table.checkout_latest()
    return sorted(table.to_arrow()["text"].to_pylist())


async def test_low_weight_memory_goes_to_an_empty_cold_tier(manager):
    await manager.handle_guardar(None, {"text": "faint memory", "coordenada_w": 20.0})
    await manager.handle_guardar(None, {"text": "strong memory", "coordenada_w": 90.0})

    assert texts(manager.cold_table) == ["faint memory"]
    assert texts(manager.table) == ["strong memory"]


async def test_consolidation_moves_faded_rows_exactly_once(manager, pineal):
    manager.table.add([row(manager, "faded", 10.0), row(manager, "vivid", 90.0)])

    first = await pineal.run_consolidation()
    second = await pineal.run_consolidation()

    assert (first["consolidated_items"], second["consolidated_items"]) == (1, 0)
    assert texts(manager.cold_table) == ["faded"]
    assert texts(manager.table) == ["vivid"]


async def test_consolidation_does_not_duplicate_rows_already_copied(manager, pineal):
    """Older versions copied without removing, and a crash can leave a copy behind."""
    faded = row(manager, "faded", 10.0)
    manager.table.add([faded])
    manager.cold_table.add([faded])

    await pineal.run_consolidation()

    assert texts(manager.cold_table) == ["faded"]
    assert texts(manager.table) == []


async def test_failed_copy_keeps_the_hot_rows(manager, pineal, monkeypatch):
    manager.table.add([row(manager, "faded", 10.0)])

    def broken_add(rows):
        raise OSError("disk full")

    monkeypatch.setattr(pineal.db_manager.cold_table, "add", broken_add)
    result = await pineal.run_consolidation()

    assert result["status"] == "error"
    assert result["consolidated_items"] == 0
    assert texts(manager.table) == ["faded"]


async def test_moved_memory_stays_searchable_from_another_manager(manager):
    manager.table.add([row(manager, "faded lighthouse", 10.0)])
    pineal = PinealDaemon(is_mock=True)  # opened after the row exists, so it sees it even as a snapshot
    pineal.cerebelo.init_memory(mock_embedder=True)
    assert (await pineal.run_consolidation())["consolidated_items"] == 1
    # Any later hot write refreshes the hot handle, so the moved row is only reachable through the cold one.
    await manager.handle_guardar(None, {"text": "unrelated", "coordenada_w": 90.0})

    found = await manager.buscar_hibrido_rrf_impl("faded lighthouse", top_n=5)

    assert "faded lighthouse" in [r["text"] for r in found]
