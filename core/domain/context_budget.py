"""Context budget: fit a chat history into a token budget. Pure, no I/O.

The estimator is deliberately crude (chars / 4) and swappable; it only has to be monotonic.
System messages and the latest message are always kept; older turns are dropped oldest first.
"""

from __future__ import annotations

import math
from collections.abc import Callable

Estimator = Callable[[str], int]


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / 4)


def _text(message: dict) -> str:
    content = message.get("content") or ""
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return str(content)


def fit_messages(messages: list[dict], budget: int, estimate: Estimator = estimate_tokens) -> tuple[list[dict], int]:
    """Return ``(kept_messages, dropped_count)`` whose estimated size fits ``budget`` when possible."""
    sizes = [estimate(_text(m)) for m in messages]
    total = sum(sizes)
    droppable = [i for i, m in enumerate(messages[:-1]) if m.get("role") != "system"]
    dropped: set[int] = set()
    for index in droppable:
        if total <= budget:
            break
        dropped.add(index)
        total -= sizes[index]
    return [m for i, m in enumerate(messages) if i not in dropped], len(dropped)
