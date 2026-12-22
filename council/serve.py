"""Starts llama-server for the council with scripts/serve.sh's settings, on the binary and model `council setup`
installed (or the older setup's), so the chat and `council review` need neither the script nor a checkout."""

from __future__ import annotations

import errno
import json
import os
import re
import secrets
import shlex
import socket
import sys
import tempfile
import time
from pathlib import Path

from . import install, llm, paths

# The same values as scripts/serve.sh's defaults; tests/test_launcher.py holds the two to one command.
SLOTS = 4
CTX_PER_SLOT = 24576
CHECKPOINT_STEP = 1024
REASONING = "off"
CACHE_RAM = 0
# ModelServer tells a missing install apart from other failures by this exit code, to show its sentence as is.
NOT_INSTALLED = 3
# Each could send the work under review off this machine or give the server a second key.
REFUSED = ("--host", "--connect", "--connect-code", "--rpc", "--api-key", "--api-key-file", "--reuse-port")


def alias(model: Path) -> str:
    return re.sub(r"[-.](q[0-9][a-z0-9_]*|iq[0-9][a-z0-9_]*|f16|bf16|f32|mxfp4[a-z0-9_]*)$", "",
                  model.name.removesuffix(".gguf").lower())


def command(binary: Path, model: Path, port: int, extra: list[str]) -> list[str]:
    return [str(binary), "-m", str(model), "--alias", alias(model), "--host", "127.0.0.1", "--port", str(port),
            "--jinja", "--reasoning", REASONING,
            "-np", str(SLOTS), "-kvu", "--kv-unified-per-slot", str(CTX_PER_SLOT),
            "--checkpoint-min-step", str(CHECKPOINT_STEP), "--cache-ram", str(CACHE_RAM), "--no-cache-idle-slots",
            "--slot-save-path", f"{llm.STATE_DIR / f'slots-{port}'}/", "--api-key-file", str(llm.api_key_file(port)),
            *extra]


def launcher(*extra: str) -> list[str]:
    """The command that runs main() in a fresh Python, for ModelServer."""
    # -I keeps a council folder in the current directory from being imported instead of this one; the path
    # makes the child run this very code, whether a checkout or an installed tool.
    code = (f"import sys; sys.path.insert(0, {str(paths.PACKAGE.parent)!r}); "
            "from council.serve import main; sys.exit(main(sys.argv[1:]))")
    return [sys.executable, "-I", "-c", code, *extra]


# Every loopback and wildcard address a request to localhost could reach.
PROBES = ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::1"), (socket.AF_INET6, "::"))


def occupied(port: int) -> str | None:
    """Why another program could be answering on this port, or None when it's free."""
    if llm.listening_pids(port):
        return "a program is already listening on it"
    # lsof can't see other users' sockets, so a bind settles it. SO_REUSEADDR lets a port in TIME_WAIT pass;
    # a listener on the same address still refuses it, and the wildcard probes catch one on all addresses.
    for family, host in PROBES:
        try:
            s = socket.socket(family, socket.SOCK_STREAM)
        except OSError:
            continue
        with s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if family == socket.AF_INET6:
                s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            try:
                s.bind((host, port))
            except OSError as e:
                if e.errno in (errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT):
                    continue
                return "another program holds it" if e.errno == errno.EADDRINUSE else (e.strerror or str(e))
    return None


def _private_write(path: Path, text: str) -> None:
    # A rename replaces whatever sits at the path, a symlink included, and never leaves it half-written.
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def main(argv: list[str]) -> int:
    at = argv.index("--") if "--" in argv else len(argv)
    own, extra = argv[:at], argv[at + 1:]
    port, dry = 8080, False
    i = 0
    while i < len(own):
        if own[i] == "--port" and i + 1 < len(own) and own[i + 1].isdigit():
            port, i = int(own[i + 1]), i + 2
        elif own[i] == "--dry-run":
            dry, i = True, i + 1
        else:
            print(f"unknown option: {own[i]}", file=sys.stderr)
            return 2
    bad = [a for a in extra if a.split("=", 1)[0] in REFUSED]
    if bad:
        print(f"{bad[0]} isn't allowed here: the council's server stays on this machine with its own key "
              "(scripts/serve.sh --allow-network is the way to widen it)", file=sys.stderr)
        return 2
    try:
        binary, model = install.locate()
    except install.NotInstalled as e:
        print(e, file=sys.stderr)
        return NOT_INSTALLED
    cmd = command(binary, model, port, extra)
    if dry:
        print(shlex.join(cmd))
        return 0

    # Checked before the key exists, so a program squatting the port never sees one; ModelServer checks
    # again that its own child is the one listening before it sends the key.
    why = occupied(port)
    if why:
        print(f"port {port} is in use ({why}); stop that program or use another port", file=sys.stderr)
        return 1
    state, slots = llm.STATE_DIR, llm.STATE_DIR / f"slots-{port}"
    # Saved slots are the work under review; llama-server inherits this umask through exec.
    os.umask(0o077)
    for d in (state, slots):
        d.mkdir(parents=True, exist_ok=True)
        d.chmod(0o700)
    # A file rather than --api-key keeps the key out of ps and the launch record; the council reads it.
    _private_write(llm.api_key_file(port), secrets.token_hex(32) + "\n")
    # exec keeps this PID, so readers can check the record belongs to the live server.
    _private_write(llm.launch_record_path(port), json.dumps(
        {"port": port, "pid": os.getpid(), "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "argv": cmd},
        indent=2))
    # The launch is this command line alone: a LLAMA_ARG_* in the environment could widen the host or add a
    # tunnel, and a stray LLAMA_API_KEY would be a second key.
    env = {k: v for k, v in os.environ.items() if not k.startswith("LLAMA_ARG_") and k != "LLAMA_API_KEY"}
    print(f"serving {alias(model)} on :{port} with {SLOTS} slots x {CTX_PER_SLOT} ctx", flush=True)
    os.execve(binary, cmd, env)
    return 1
