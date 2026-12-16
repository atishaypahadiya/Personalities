"""The local chat page for the council."""
from __future__ import annotations

import asyncio
from pathlib import Path

DEFAULT_SERVER = "http://localhost:8080"


def stand_in():
    """The chat on a stand-in backend with its runs in a temp folder, for clicking through without a model."""
    import sys
    import tempfile

    root = Path(__file__).resolve().parents[2]
    if not (root / "tests" / "fake_server.py").exists():
        raise SystemExit("--fake needs a repo checkout: tests/fake_server.py is not here.")
    sys.path.insert(0, str(root))
    from tests.fake_server import fake_app

    runs = Path(tempfile.mkdtemp(prefix="council-chat-fake-"))
    print(f"Stand-in backend, no model. Runs go to {runs}", flush=True)
    # Slow enough that a reload mid-panel finds the panel still running.
    return fake_app(runs, delay_s=2.5)


def main(port: int, open_browser: bool, server: str | None = None, fake: bool = False,
         runs: Path | None = None) -> int:
    from . import web

    try:
        return asyncio.run(web.serve(port, open_browser, server or DEFAULT_SERVER, runs=runs,
                                     app=stand_in() if fake else None))
    except KeyboardInterrupt:
        # asyncio.run has already cancelled serve, whose finally stops a model server the chat started.
        return 0
