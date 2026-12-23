"""Runtime code must read config and write data through core.paths, never repo-relative or at import time."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from core import paths

PROJECT_ROOT = Path(paths.__file__).resolve().parent.parent


@pytest.fixture
def data_root(monkeypatch, tmp_path):
    root = tmp_path / "data"
    monkeypatch.setenv("VISION_DATA_DIR", str(root))
    return root


class TestGeneratedSkillsDir:
    def test_dev_mode_keeps_skills_in_the_package(self, monkeypatch):
        monkeypatch.delattr(sys, "frozen", raising=False)
        monkeypatch.delenv("VISION_DATA_DIR", raising=False)
        assert paths.generated_skills_dir() == PROJECT_ROOT / "cognitivo" / "skills"

    def test_relocated_data_dir_uses_skills_generadas(self, data_root):
        assert paths.generated_skills_dir() == data_root / "skills_generadas"

    def test_skill_exists_checks_generated_and_bundled(self, data_root):
        assert paths.skill_exists("websearch_tool.py")  # shipped with the package (resource_dir)
        assert not paths.skill_exists("nonexistent_cli_tool.py")
        (data_root / "skills_generadas").mkdir(parents=True)
        (data_root / "skills_generadas" / "nonexistent_cli_tool.py").write_text("", encoding="utf-8")
        assert paths.skill_exists("nonexistent_cli_tool.py")


def test_importing_runtime_modules_writes_nothing(tmp_path):
    data = tmp_path / "data"
    env = {**os.environ, "VISION_DATA_DIR": str(data), "PYTHONPATH": str(PROJECT_ROOT)}
    modules = [
        "memoria.lancedb_manager",
        "cognitivo.cuadernos_manager",
        "cognitivo.skills.sistema_emocional",
        "cognitivo.gestor_llamacpp",
        "sentidos.imaginacion_occipital",
        "sentidos.sistema_periferico",
    ]
    code = "import importlib, sys\nfor m in sys.argv[1:]:\n    importlib.import_module(m)\n"
    result = subprocess.run(
        [sys.executable, "-c", code, *modules],
        capture_output=True,
        env=env,
        cwd=tmp_path,
        timeout=180,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")[-2000:]
    assert not data.exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == []


class TestMainRuntime:
    def test_prepare_in_process_runtime_seeds_chdirs_and_loads_env(self, data_root, monkeypatch, tmp_path):
        from core import main

        bundle = tmp_path / "bundle"
        (bundle / "config").mkdir(parents=True)
        (bundle / "config" / "arranque.yaml").write_text("modos_mock: {}\n", encoding="utf-8")
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
        data_root.mkdir(parents=True)
        (data_root / ".env").write_text("VISION_TEST_ONLY_KEY=from-data-dir\n", encoding="utf-8")
        monkeypatch.delenv("VISION_TEST_ONLY_KEY", raising=False)
        monkeypatch.chdir(tmp_path)

        main.prepare_in_process_runtime()

        assert (data_root / "config" / "arranque.yaml").exists()
        assert Path.cwd() == data_root
        assert os.environ["VISION_TEST_ONLY_KEY"] == "from-data-dir"

    def test_watchdog_health_status_lives_in_config_dir(self, data_root):
        from core.main import BrainstemWatchdog

        watchdog = BrainstemWatchdog(use_mock_db=True)
        assert Path(watchdog.health_path) == data_root / "config" / ".health_status.json"

    def test_orchestrator_reads_arranque_from_config_dir(self, data_root):
        from core.orchestrator import BrainstemOrchestrator

        (data_root / "config").mkdir(parents=True)
        (data_root / "config" / "arranque.yaml").write_text(
            yaml.safe_dump({"modos_mock": {"vision_parietal": True}}), encoding="utf-8"
        )
        orchestrator = BrainstemOrchestrator(use_mock=False)
        assert orchestrator.modos_mock == {"vision_parietal": True}


class TestGatewayPaths:
    def test_credentials_are_written_to_data_dir_env(self, data_root, monkeypatch):
        from fastapi.testclient import TestClient

        import sentidos.sistema_periferico as sp

        monkeypatch.setenv("TAVILY_API_KEY", "placeholder")
        data_root.mkdir(parents=True)
        client = TestClient(sp.app)
        resp = client.post("/api/config/credenciales", json={"clave": "TAVILY_API_KEY", "valor": "tvly-test-value-123"})
        assert resp.status_code == 200
        assert "TAVILY_API_KEY" in (data_root / ".env").read_text(encoding="utf-8")

    def test_router_config_is_written_to_config_dir(self, data_root):
        from fastapi.testclient import TestClient

        import sentidos.sistema_periferico as sp

        client = TestClient(sp.app)
        resp = client.post("/api/config/modulos", json={"vision": True})
        assert resp.status_code == 200
        assert (data_root / "config" / "modulos.yaml").exists()
        assert not (PROJECT_ROOT / "config" / "modulos.yaml").exists()

    def test_upload_lands_in_data_dir(self, data_root, monkeypatch):
        from fastapi.testclient import TestClient

        import sentidos.sistema_periferico as sp

        async def fake_publish_event(topic, data):
            return True

        monkeypatch.setattr(sp.gateway, "publish_event", fake_publish_event)
        client = TestClient(sp.app)
        resp = client.post("/upload_sensorial", files={"file": ("nota.txt", b"hola", "text/plain")})
        assert resp.status_code == 200
        assert (data_root / "datos_crudos" / "temp" / "nota.txt").read_bytes() == b"hola"


class TestCognitiveWrites:
    def test_emotion_tool_creates_config_dir(self, data_root, monkeypatch):
        import cognitivo.skills.sistema_emocional as emocional

        monkeypatch.setattr(emocional, "EMOTIONS_PATH", str(paths.config_path("emotions.json")))
        emocional.actualizar_emocion.invoke({"estado": "intriga", "intensidad": 0.5})
        assert json.loads((data_root / "config" / "emotions.json").read_text(encoding="utf-8"))["estado"] == "intriga"

    def test_llamacpp_bat_goes_to_data_dir(self, data_root):
        from cognitivo import gestor_llamacpp

        full_path = gestor_llamacpp.generar_script_bat("Perfil Test", {}, "C:/llama")
        assert Path(full_path) == data_root / "scripts" / "bats" / "perfil_test.bat"
        assert Path(full_path).exists()

    def test_occipital_artifacts_go_to_data_dir(self, data_root):
        from sentidos.imaginacion_occipital import ImaginacionOccipital

        lobe = ImaginacionOccipital()
        assert Path(lobe.output_dir) == data_root / "artifacts"

    def test_cuadernos_dirs_are_created_on_first_use(self, data_root, monkeypatch):
        import cognitivo.cuadernos_manager as cm

        base = data_root / "memoria_activa" / "cuadernos"
        # Module constants are resolved once at import; point them at this test's data root.
        monkeypatch.setattr(cm, "CUADERNOS_DIR", str(base))
        monkeypatch.setattr(cm, "METADATA_FILE", str(base / "notebooks.json"))
        monkeypatch.setattr(cm, "SOURCES_DIR", str(base / "sources"))
        monkeypatch.setattr(cm, "LANCE_DB_PATH", str(base / "lancedb_cuadernos"))

        class FakeEmbedder:
            model_id = "fake"
            dimension = 4

            def __init__(self, *args, **kwargs):
                pass

        monkeypatch.setattr(cm, "BGEM3Embedder", FakeEmbedder)
        assert not base.exists()
        cm.CuadernosManager()
        assert (base / "sources").is_dir()


def test_module_level_paths_resolve_under_data_dir(tmp_path):
    """Constants resolved at import time must follow VISION_DATA_DIR (checked in a fresh interpreter)."""
    data = tmp_path / "data"
    code = (
        "import cognitivo.cuadernos_manager as cm, cognitivo.skills.sistema_emocional as se, "
        "cognitivo.llm_router as lr, sentidos.vision_parietal as vp, cognitivo.orquestador_graph as og\n"
        "print(cm.CUADERNOS_DIR); print(se.EMOTIONS_PATH); print(lr.CONFIG_PATH); print(vp.CONFIG_PATH); print(og.EMOTIONS_PATH)\n"
    )
    env = {**os.environ, "VISION_DATA_DIR": str(data), "PYTHONPATH": str(PROJECT_ROOT)}
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, env=env, cwd=tmp_path, timeout=180, text=True
    )
    assert result.returncode == 0, result.stderr[-2000:]
    lines = [Path(line) for line in result.stdout.strip().splitlines()[-5:]]
    assert lines == [
        data / "memoria_activa" / "cuadernos",
        data / "config" / "emotions.json",
        data / "config" / "llm_router.yaml",
        data / "config" / "hardware_interfaces.json",
        data / "config" / "emotions.json",
    ]
