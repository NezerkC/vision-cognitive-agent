"""Port for basal-ganglia persistence: where learned posteriors survive restarts."""

from typing import Protocol

from core.domain.basal_ganglia import Table


class PosteriorStorePort(Protocol):
    """Loads and saves ``{task_type: {arm: Posterior}}``. Never raises; a bad store loads as ``{}``."""

    def load(self) -> Table: ...

    def save(self, table: Table) -> None: ...
