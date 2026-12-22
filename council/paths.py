"""Where the council's own files are, and where an installed council keeps what it installs and makes."""

from __future__ import annotations

import os
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
# An installed wheel has no checkout around the package, so it carries the data folders inside it
# (force-include in pyproject.toml).
CHECKOUT = (PACKAGE.parent / "personas").is_dir()
ROOT = PACKAGE.parent if CHECKOUT else PACKAGE / "data"


def home() -> Path:
    """Where `council setup` installs llama-server and the model: $PERSONALITIES_HOME or ~/.personalities."""
    return Path(os.environ.get("PERSONALITIES_HOME") or Path.home() / ".personalities").expanduser()


# A checkout keeps its runs beside the code as before; an installed tool can't write inside itself.
RUNS = ROOT / "runs" if CHECKOUT else home() / "runs"
