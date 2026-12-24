"""PyInstaller entry point for the frozen ``vision-backend`` binary.

Kept outside ``core`` so ``core.main`` is imported as a regular module (not ``__main__``).
"""

import multiprocessing
import sys

from core.main import cli

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(cli())
