"""The user's decision about each peripheral sense, shared by the gateway (which writes it) and the senses.

The senses may run in another process, so the decision lives in a file and they read it right before capturing.
Anything other than a stored "accepted" (missing file, unreadable content, unknown sense) means no consent.
Consent lasts one run: whoever launches the services calls reset_consent() before starting them.
"""

import json
from collections.abc import Iterable
from pathlib import Path

from core import paths

PENDING = "pending"
ACCEPTED = "accepted"
DENIED = "denied"


def consent_file() -> Path:
    """Outside config/ on purpose: defaults from there are bundled and seeded, and consent must never be."""
    return paths.data_path(".sensory_consent.json")


def read_consent() -> dict[str, str]:
    """Stored decision per sense. Empty when nothing was decided or the file cannot be read."""
    try:
        stored = json.loads(consent_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return stored if isinstance(stored, dict) else {}


def has_consent(sense: str) -> bool:
    return read_consent().get(sense) == ACCEPTED


def write_consent(senses: Iterable[str], status: str) -> None:
    """Store the same decision for several senses, keeping the others."""
    path = consent_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({**read_consent(), **dict.fromkeys(senses, status)}), encoding="utf-8")


def reset_consent() -> None:
    """Forget every decision. Errors propagate: starting with an old consent would be worse than not starting."""
    consent_file().unlink(missing_ok=True)
