"""The pinned launch of each model the judging session serves (judges.launch in
evals/compute-matched-manifest.json): serve.sh's arguments, the full llama-server command they must
produce, the GPU, the slots and the context per slot. Labels from any other launch are refused.

  python -I -B launch.py served NAME [--server URL]   # exit 0 if the server runs NAME's pinned launch
  python -I -B launch.py frozen                       # exit 0 if the judging code and the council match

NAME is gemma, gpt-oss or phi-4. Run with the .venv of the checkout holding private/.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import common  # noqa: E402

SERVE = common.MAIN / "scripts" / "serve.sh"


def pins() -> dict[str, dict]:
    return json.loads(common.CM_MANIFEST.read_text())["judges"]["launch"]


def url(name: str) -> str:
    argv = pins()[name]["argv"]
    return f"http://127.0.0.1:{argv[argv.index('--port') + 1]}"


def name_of(model_path: str | None) -> str:
    """The pin serving this model file, by its path on the judging machine, so it also works on the Mac."""
    for name, pin in pins().items():
        if pin["argv"][pin["argv"].index("-m") + 1] == model_path:
            return name
    raise SystemExit(f"{model_path} isn't a model file of the pinned launches")


def differences(server: dict) -> list[str]:
    """What a server's record (model_path, argv, slots, ctx_per_slot) has that its pin doesn't, by field."""
    pin = pins()[name_of(server.get("model_path"))]
    return [k for k in ("argv", "slots", "ctx_per_slot") if server.get(k) != pin[k]]


def require(settings: dict) -> str:
    """The pin's name, if the connected server runs exactly the pinned launch of its model."""
    name = name_of(settings.get("model_path"))
    # argv is only set when council.llm matched the launch record to the process on the port.
    if bad := differences({**settings, "argv": (settings.get("launch") or {}).get("argv")}):
        raise SystemExit(f"{name} isn't served with its pinned launch: {', '.join(bad)}")
    return name


def would_run(name: str) -> list[str]:
    """The llama-server command serve.sh makes of the pinned arguments, refused if it isn't the pinned one."""
    # llama-server also reads its flags from the environment, where no argv check would see them.
    if env := sorted(k for k in os.environ if k.startswith("LLAMA_ARG_")):
        raise SystemExit(f"unset {', '.join(env)}: the pinned flags are the only ones allowed")
    r = subprocess.run(["bash", str(SERVE), "--dry-run", *pins()[name]["serve"]], capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f"serve.sh --dry-run failed for {name}: {r.stderr.strip()[:200]}")
    argv = shlex.split(r.stdout)
    if argv != pins()[name]["argv"]:
        raise SystemExit(f"serve.sh would launch {name} with other flags than the pinned ones")
    return argv


async def served(name: str, server_url: str) -> None:
    from council.llm import Server
    async with Server(server_url) as server:
        if (got := require(await server.connect())) != name:
            raise SystemExit(f"the server holds {got}, not {name}")


def frozen() -> None:
    """Stop unless the judging code here, and the council it imports, match their hashes."""
    manifest = json.loads(common.CM_MANIFEST.read_text())
    want = manifest["judges"].get("code")
    if not want:
        raise SystemExit(f"{common.CM_MANIFEST.name} has no judging code hashes yet")
    here = {str(f.relative_to(common.REPO)) for f in (common.REPO / "evals" / "compute_matched").iterdir()
            if f.is_file() and not f.name.startswith(".")}
    if unlisted := sorted(here - set(want)):
        raise SystemExit("files without a hash: " + ", ".join(unlisted))
    bad = [p for root, files in ((common.REPO, want), (common.MAIN, manifest["code_and_prompts"]))
           for p, h in files.items() if not (root / p).is_file() or common.file_sha(root / p) != h]
    if bad:
        raise SystemExit("code differs from its hash: " + ", ".join(bad))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=("served", "frozen"))
    ap.add_argument("name", nargs="?")
    ap.add_argument("--server")
    args = ap.parse_args()
    if args.step == "frozen":
        return frozen()
    if args.name not in pins():
        ap.error(f"NAME is one of {', '.join(pins())}")
    asyncio.run(served(args.name, args.server or url(args.name)))
    print(f"{args.name} runs its pinned launch")


if __name__ == "__main__":
    common.require_council()
    main()
