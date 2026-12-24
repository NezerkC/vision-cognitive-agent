"""Single source of truth for filesystem locations.

Two roots exist:

* ``resource_dir()`` holds read-only resources shipped with the application. In a
  PyInstaller bundle it is ``sys._MEIPASS``; in a source checkout it is the project root.
* ``data_dir()`` holds everything the application writes (config edits, ``.env``,
  memory stores, artifacts, uploads, generated skills). Precedence:
  ``VISION_DATA_DIR`` env var, then ``%APPDATA%/VisionOS`` when frozen, then the
  project root (dev mode: identical to the historic repo-relative behavior).

Nothing in this module writes at import time.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

APP_DIR_NAME = "VisionOS"
DATA_DIR_ENV = "VISION_DATA_DIR"

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


def is_frozen() -> bool:
    """True when running from a PyInstaller (or similar) frozen bundle."""
    return bool(getattr(sys, "frozen", False))


def resource_dir() -> Path:
    """Read-only directory with bundled resources (default config, gui, templates)."""
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
        return Path(sys.executable).resolve().parent
    return _PROJECT_ROOT


def _data_root() -> Path:
    """Resolve the writable root without touching the filesystem."""
    override = os.environ.get(DATA_DIR_ENV)
    if override:
        root = Path(override)
    elif is_frozen():
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        root = base / APP_DIR_NAME
    else:
        root = _PROJECT_ROOT
    return root


def data_dir() -> Path:
    """Writable application root. Created if missing."""
    root = _data_root()
    root.mkdir(parents=True, exist_ok=True)
    return root


def config_dir() -> Path:
    """Writable configuration directory (seeded from bundled defaults). Does not create anything."""
    return _data_root() / "config"


def env_file() -> Path:
    """Location of the user's ``.env`` file. Does not create anything."""
    return _data_root() / ".env"


def data_path(*parts: str) -> Path:
    """Path under the writable root. Does not create anything."""
    return _data_root().joinpath(*parts)


def config_path(name: str) -> Path:
    """Path of a config file inside ``config_dir()``."""
    return config_dir() / name


def ensure_seeded() -> None:
    """Copy bundled default config files into ``config_dir()`` when missing.

    Existing files are never overwritten so user edits survive upgrades.
    No-op when resources and data share the same root (dev mode).
    """
    source = resource_dir() / "config"
    target = config_dir()
    if not source.is_dir() or source.resolve() == target.resolve():
        return
    target.mkdir(parents=True, exist_ok=True)
    for item in source.iterdir():
        if not item.is_file() or item.name.startswith(".health_status"):
            continue
        destination = target / item.name
        if not destination.exists():
            shutil.copy2(item, destination)


def generated_skills_dir() -> Path:
    """Where auto-generated CLI skill scripts are written. Does not create anything.

    In a source checkout with the default data root they stay in ``cognitivo/skills`` (historic
    behavior); once the data root is relocated (frozen build or ``VISION_DATA_DIR``) they go to
    ``<data_dir>/skills_generadas`` because the bundle is read-only.
    """
    root = _data_root()
    if root == _PROJECT_ROOT:
        return _PROJECT_ROOT / "cognitivo" / "skills"
    return root / "skills_generadas"


def skill_exists(filename: str) -> bool:
    """True when a skill script exists either as a generated skill or as one bundled with the app."""
    candidates = (generated_skills_dir() / filename, resource_dir() / "cognitivo" / "skills" / filename)
    return any(candidate.exists() for candidate in candidates)
