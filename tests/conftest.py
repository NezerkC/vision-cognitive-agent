"""Shared fixtures for Visión OS test suite. Everything the application writes goes to a throwaway data directory."""

import asyncio
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Set at import time, before any test module resolves a path. A value from the shell is replaced on purpose:
# it could point at a real memory store.
_DATA_DIR = tempfile.mkdtemp(prefix="vision-tests-")
os.environ["VISION_DATA_DIR"] = _DATA_DIR

from core import paths  # noqa: E402

paths.ensure_seeded()


def pytest_unconfigure(config):
    shutil.rmtree(_DATA_DIR, ignore_errors=True)


@pytest.fixture
def event_loop():
    """Provides a fresh event loop per test."""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture
def mock_broker_config():
    """Provides test broker network configuration."""
    return {"host": "127.0.0.1", "port": 0}
