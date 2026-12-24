"""Port for confidence scoring: how sure is a model of the answer it just gave."""

from typing import Any, Protocol


class ConfidenceScorer(Protocol):
    """Scores a raw chat-completion response in [0, 1]. Never raises; ``None`` means "cannot tell"."""

    def score(self, response: Any) -> float | None: ...
