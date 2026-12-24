"""Unit tests for core.paths, the single source of truth for filesystem locations."""

import sys
from pathlib import Path

import pytest

from core import paths

PROJECT_ROOT = Path(paths.__file__).resolve().parent.parent


@pytest.fixture
def dev_mode(monkeypatch):
    """Simulate an unfrozen (source checkout) interpreter with no overrides."""
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    monkeypatch.delenv("VISION_DATA_DIR", raising=False)


@pytest.fixture
def frozen_mode(monkeypatch, tmp_path):
    """Simulate a PyInstaller bundle with bundled resources and an APPDATA root."""
    bundle = tmp_path / "bundle"
    (bundle / "config").mkdir(parents=True)
    (bundle / "config" / "arranque.yaml").write_text("default: true\n", encoding="utf-8")
    (bundle / "config" / "emotions.json").write_text("{}", encoding="utf-8")
    appdata = tmp_path / "appdata"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    monkeypatch.delenv("VISION_DATA_DIR", raising=False)
    monkeypatch.setenv("APPDATA", str(appdata))
    return bundle, appdata


class TestResourceDir:
    def test_dev_mode_is_project_root(self, dev_mode):
        assert paths.resource_dir() == PROJECT_ROOT

    def test_frozen_mode_is_meipass(self, frozen_mode):
        bundle, _ = frozen_mode
        assert paths.resource_dir() == bundle


class TestDataDir:
    def test_dev_mode_is_project_root(self, dev_mode):
        assert paths.data_dir() == PROJECT_ROOT

    def test_env_override_wins_and_is_created(self, dev_mode, monkeypatch, tmp_path):
        target = tmp_path / "custom" / "data"
        monkeypatch.setenv("VISION_DATA_DIR", str(target))
        assert paths.data_dir() == target
        assert target.is_dir()

    def test_env_override_wins_over_frozen(self, frozen_mode, monkeypatch, tmp_path):
        target = tmp_path / "override"
        monkeypatch.setenv("VISION_DATA_DIR", str(target))
        assert paths.data_dir() == target

    def test_frozen_mode_uses_appdata(self, frozen_mode):
        _, appdata = frozen_mode
        assert paths.data_dir() == appdata / "VisionOS"
        assert (appdata / "VisionOS").is_dir()

    def test_frozen_mode_without_appdata_falls_back_to_home(self, frozen_mode, monkeypatch, tmp_path):
        monkeypatch.delenv("APPDATA", raising=False)
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
        assert paths.data_dir() == tmp_path / "home" / "AppData" / "Roaming" / "VisionOS"


class TestHelpers:
    def test_config_dir_env_file_and_data_path(self, dev_mode, monkeypatch, tmp_path):
        monkeypatch.setenv("VISION_DATA_DIR", str(tmp_path))
        assert paths.config_dir() == tmp_path / "config"
        assert paths.env_file() == tmp_path / ".env"
        assert paths.data_path("memoria_activa", "cuadernos") == tmp_path / "memoria_activa" / "cuadernos"

    def test_helpers_do_not_create_anything(self, dev_mode, monkeypatch, tmp_path):
        # Resolvers are safe to call at import time: only data_dir()/ensure_seeded() write.
        root = tmp_path / "not-yet"
        monkeypatch.setenv("VISION_DATA_DIR", str(root))
        paths.data_path("artifacts")
        paths.config_dir()
        paths.config_path("arranque.yaml")
        paths.env_file()
        assert not root.exists()


class TestEnsureSeeded:
    def test_copies_defaults_when_missing(self, frozen_mode):
        _, appdata = frozen_mode
        paths.ensure_seeded()
        seeded = appdata / "VisionOS" / "config"
        assert sorted(p.name for p in seeded.iterdir()) == ["arranque.yaml", "emotions.json"]
        assert (seeded / "arranque.yaml").read_text(encoding="utf-8") == "default: true\n"

    def test_never_overwrites_user_edits(self, frozen_mode):
        _, appdata = frozen_mode
        seeded = appdata / "VisionOS" / "config"
        seeded.mkdir(parents=True)
        (seeded / "arranque.yaml").write_text("user: edited\n", encoding="utf-8")
        paths.ensure_seeded()
        assert (seeded / "arranque.yaml").read_text(encoding="utf-8") == "user: edited\n"
        assert (seeded / "emotions.json").exists()

    def test_noop_when_resource_and_data_dir_match(self, frozen_mode, monkeypatch):
        bundle, _ = frozen_mode
        monkeypatch.setenv("VISION_DATA_DIR", str(bundle))
        before = sorted(p.name for p in (bundle / "config").iterdir())
        paths.ensure_seeded()
        assert sorted(p.name for p in (bundle / "config").iterdir()) == before

    def test_dev_mode_is_noop(self, dev_mode):
        # resource_dir() == data_dir() == project root: nothing must be copied or raised.
        paths.ensure_seeded()
