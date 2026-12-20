"""Command-line contract of the backend entry point (core.main.cli), shared by the source and frozen builds."""

import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from core import main

PROJECT_ROOT = Path(main.__file__).resolve().parent.parent


def test_version_matches_pyproject():
    from core import __version__

    pyproject = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert __version__ == pyproject["project"]["version"]


class TestVersionFlag:
    def test_prints_version_and_exits_zero_without_starting_anything(self, monkeypatch, capsys):
        def fail(*args, **kwargs):
            raise AssertionError("--version must not start the runtime")

        monkeypatch.setattr(main, "prepare_in_process_runtime", fail)
        monkeypatch.setattr(main.asyncio, "run", fail)

        assert main.cli(["--version"]) == 0
        assert capsys.readouterr().out.strip() == main.version_string()

    def test_version_string_names_the_binary_and_version(self):
        from core import __version__

        assert main.version_string() == f"vision-backend {__version__}"

    def test_version_flag_works_as_a_script(self, tmp_path):
        result = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "core" / "main.py"), "--version"],
            capture_output=True,
            text=True,
            cwd=tmp_path,
            timeout=60,
        )
        assert result.returncode == 0, result.stderr[-2000:]
        assert result.stdout.strip() == main.version_string()
        assert list(tmp_path.iterdir()) == []


class TestRunMode:
    def test_in_process_is_the_default(self):
        assert main.wants_multi_process([], frozen=False) is False

    def test_multi_process_flag_is_honored_in_a_source_checkout(self):
        assert main.wants_multi_process(["--multi-process"], frozen=False) is True

    def test_frozen_build_ignores_multi_process(self, caplog):
        with caplog.at_level("WARNING", logger="Watchdog"):
            assert main.wants_multi_process(["--multi-process"], frozen=True) is False
        assert "--multi-process" in caplog.text


class TestCliDispatch:
    @pytest.fixture
    def captured(self, monkeypatch):
        calls = {}

        async def fake_main(argv):
            calls["argv"] = list(argv)

        monkeypatch.setattr(main, "main", fake_main)
        return calls

    def test_cli_passes_arguments_to_main(self, captured):
        assert main.cli(["--mock"]) == 0
        assert captured["argv"] == ["--mock"]

    def test_cli_treats_ctrl_c_as_clean_exit(self, monkeypatch):
        async def interrupted(argv):
            raise KeyboardInterrupt

        monkeypatch.setattr(main, "main", interrupted)
        assert main.cli([]) == 0

    async def test_frozen_main_runs_in_process_even_with_multi_process(self, monkeypatch):
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        started = {}

        def no_watchdog(*args, **kwargs):
            raise AssertionError("the frozen build must not start the multi-process watchdog")

        class FakeOrchestrator:
            def __init__(self, use_mock):
                started["use_mock"] = use_mock

            async def start(self):
                started["started"] = True

            async def stop(self):
                started["stopped"] = True

        import core.orchestrator

        monkeypatch.setattr(main, "BrainstemWatchdog", no_watchdog)
        monkeypatch.setattr(main, "prepare_in_process_runtime", lambda: started.setdefault("prepared", True))
        monkeypatch.setattr(core.orchestrator, "BrainstemOrchestrator", FakeOrchestrator)

        await main.main(["--multi-process", "--mock"])

        assert started == {"prepared": True, "use_mock": True, "started": True, "stopped": True}
