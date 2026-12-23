"""Thalamus: application service gating context into the homeostatic token budget."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence

from core.domain.context_budget import Estimator, estimate_tokens
from core.domain.homeostasis import Regulation
from core.domain.thalamus import ContextItem, PackResult, ThalamusConfig, context_budget, pack

logger = logging.getLogger("Thalamus")


class Thalamus:
    def __init__(
        self,
        regulate: Callable[[], Regulation],
        config: ThalamusConfig | None = None,
        estimator: Estimator = estimate_tokens,
    ):
        self.regulate = regulate
        self.config = config or ThalamusConfig()
        self.estimator = estimator
        self.last_pack: dict | None = None  # cheap to inspect: counts/tokens/budget of the last pack

    @property
    def active(self) -> bool:
        return self.config.enabled

    def available(self) -> bool:
        """Enabled and a regulation can be read now (callers widen retrieval only then)."""
        if not self.active:
            return False
        try:
            self.regulate()
        except Exception:
            return False
        return True

    def gate(self, items: Sequence[ContextItem], fixed_tokens: int = 0) -> PackResult | None:
        """Pack ``items`` into the regulated budget; ``None`` (caller keeps legacy behavior) without regulation."""
        if not self.active:
            return None
        try:
            regulation = self.regulate()
        except Exception as e:
            logger.debug(f"No regulation available, context left ungated: {e}")
            return None
        cfg = self.config
        budget = context_budget(regulation.context_tokens, cfg.context_share, fixed_tokens)
        result = pack(items, budget, self.estimator, cfg.weights, cfg.allow_truncate, cfg.min_truncated_tokens)
        summary = result.summary()
        self.last_pack = {**summary, "state": regulation.state.value, "context_tokens": regulation.context_tokens}
        logger.info(
            f"Thalamus [{regulation.state.value}]: kept {summary['kept']}/{len(items)} items "
            f"({summary['used_tokens']}/{budget} tokens), dropped {summary['dropped']}, "
            f"truncated {summary['truncated']}"
        )
        return result
