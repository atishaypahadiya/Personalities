"""Where the council's own files are, and where an installed council keeps what it installs and makes."""

from __future__ import annotations

import os
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
# An installed wheel has no checkout around the package, so it carries the data folders inside it
# (force-include in pyproject.toml); a checkout never has council/data.
CHECKOUT = not (PACKAGE / "data").is_dir()
ROOT = PACKAGE.parent if CHECKOUT else PACKAGE / "data"


def default_home() -> Path:
    return Path.home() / ".personalities"


def home() -> Path:
    """Where `council setup` installs llama-server and the model: $PERSONALITIES_HOME or ~/.personalities."""
    return Path(os.environ.get("PERSONALITIES_HOME") or default_home()).expanduser()


# A checkout keeps its runs beside the code as before; an installed tool can't write inside itself.
RUNS = ROOT / "runs" if CHECKOUT else home() / "runs"


def make_dir(path: Path, top: Path | None = None) -> Path:
    """mkdir -p, with every folder it makes from the install home (or top) down kept to its owner alone:
    runs and chats there hold the work under review. Elsewhere, a plain mkdir."""
    path = Path(os.path.abspath(path))
    top = Path(os.path.abspath(top or home()))
    if path != top and top not in path.parents:
        path.mkdir(parents=True, exist_ok=True)
        return path
    owned = Path(os.path.abspath(default_home()))
    for d in [*reversed(path.relative_to(top).parents), path.relative_to(top)]:
        d = top / d
        if not d.exists():
            d.mkdir(mode=0o700, parents=True, exist_ok=True)
        # An existing folder is tightened only inside ~/.personalities, which is the council's own; one the
        # owner chose with PERSONALITIES_HOME keeps the modes they gave it.
        elif (d == owned or owned in d.parents) and d.stat().st_mode & 0o077:
            d.chmod(0o700)
    return path
