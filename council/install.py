"""`council setup`: checks the Mac, then downloads llama-server and the model, each verified against a pinned
sha256 before anything is put in place, and finds them again for each launch."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import httpx

from . import llm, paths

LLAMA_TAG = "b12359"
LLAMA_ASSET = f"llama-{LLAMA_TAG}-bin-macos-arm64.tar.gz"
MODEL_REPO = "unsloth/Qwen3.5-9B-GGUF"
MODEL_REVISION = "3885219b6810b007914f3a7950a8d1b469d598a5"
MODEL_FILE = "Qwen3.5-9B-Q6_K.gguf"


@dataclass(frozen=True)
class Piece:
    key: str
    label: str
    url: str
    size: int
    sha256: str


# Hashes from the sources' own metadata: GitHub's release asset digest and Hugging Face's LFS sha256 at the
# pinned revision; the model's also matches the file the council was tuned with.
SERVER = Piece("server", f"llama-server {LLAMA_TAG}",
               f"https://github.com/ggml-org/llama.cpp/releases/download/{LLAMA_TAG}/{LLAMA_ASSET}",
               16_907_811, "82b00abc740160e1b9980e6cc79c117345fa34af058c80e6c0a69aa8ddccde75")
MODEL = Piece("model", MODEL_FILE.removesuffix(".gguf"),
              f"https://huggingface.co/{MODEL_REPO}/resolve/{MODEL_REVISION}/{MODEL_FILE}",
              7_458_301_152, "91898433cf5ce0a8f45516a4cc3e9343b6e01d052d01f684309098c66a326c59")
PIECES = (SERVER, MODEL)

MANIFEST = "install.json"
INSTALLER = "council setup"
# The model needs about 16 GB free when it loads (chat/memory.py), which a 16 GB Mac almost never has.
MIN_RAM = 24 << 30
MIN_FREE = 16 * 10**9
# The archive and its unpacked copy sit side by side until the install is put in place.
UNPACK_LIMIT = 1 << 30
MARGIN = 10**9
USER_AGENT = "personalities-setup"


class SetupError(Exception):
    pass


class NotInstalled(Exception):
    pass


@dataclass
class Mac:
    system: str
    arm64: bool
    memory: int
    free: int


def _sysctl(name: str) -> str:
    # By path: /usr/sbin isn't on every PATH a tool is started from.
    return subprocess.run(["/usr/sbin/sysctl", "-n", name], capture_output=True, text=True, timeout=10).stdout.strip()


def _existing(path: Path) -> Path:
    while not path.exists():
        path = path.parent
    return path


def read_mac(home: Path) -> Mac:
    system = platform.system()
    if system != "Darwin":
        return Mac(system, platform.machine() in ("arm64", "aarch64"), 0, shutil.disk_usage(_existing(home)).free)
    # A Python running under Rosetta reports x86_64 on an Apple Silicon Mac, which runs the arm64 server fine.
    arm64 = platform.machine() == "arm64" or _sysctl("hw.optional.arm64") == "1"
    return Mac("Darwin", arm64, int(_sysctl("hw.memsize") or 0), shutil.disk_usage(_existing(home)).free)


def gb(n: int, unit: int = 10**9) -> str:
    return f"{n / unit:.1f} GB" if n % unit else f"{n // unit} GB"


def size(n: int) -> str:
    return gb(n) if n >= 10**9 else f"{n / 10**6:.1f} MB"


def refusals(mac: Mac) -> list[str]:
    if mac.system != "Darwin":
        return [f"council setup installs on a Mac with Apple Silicon; this is {mac.system}."]
    out = []
    if not mac.arm64:
        out.append("council setup needs a Mac with Apple Silicon (M1 or later); this Mac has an Intel processor.")
    if mac.memory < MIN_RAM:
        out.append(f"The model needs about 16 GB free when it loads, so it needs a Mac with at least "
                   f"{gb(MIN_RAM, 1 << 30)} of memory; this one has {gb(mac.memory, 1 << 30)}.")
    return out


def disk_needed(wanted: list[Piece]) -> int:
    return max(MIN_FREE, sum(p.size for p in wanted) + (UNPACK_LIMIT if SERVER in wanted else 0) + MARGIN)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def read_manifest(home: Path) -> dict | None:
    """The install.json setup wrote, or None: missing, unreadable, or another program's file of that name."""
    try:
        m = json.loads((home / MANIFEST).read_text())
    except (FileNotFoundError, ValueError):
        return None
    if not isinstance(m, dict):
        return None
    # Manifests written before the installer key named the model's repo.
    model = m.get("model")
    return m if m.get("installer") == INSTALLER or isinstance(model, dict) and model.get("repo") == MODEL_REPO \
        else None


def intact(home: Path, manifest: dict | None, piece: Piece) -> bool:
    """Whether this piece is installed from the current pin and its files still have the hashes recorded."""
    entry = (manifest or {}).get(piece.key) or {}
    if entry.get("sha256") != piece.sha256 or not entry.get("files"):
        return False
    for rel, digest in entry["files"].items():
        f = home / rel
        if not f.is_file() or f.is_symlink() or sha256(f) != digest:
            return False
    return True


def locate(home: Path | None = None) -> tuple[Path, Path]:
    """The llama-server binary and model to launch: `council setup`'s, else the setup from before it."""
    home = home or paths.home()
    m = read_manifest(home)
    if m is None and (home / MANIFEST).exists():
        raise NotInstalled(f"{home} has an install.json council setup didn't write. Set PERSONALITIES_HOME to an "
                           "empty folder and run council setup.")
    if m is not None and m.get("placing"):
        raise NotInstalled(f"The install in {home} didn't finish. Run council setup again.")
    if m is not None:
        try:
            binary, model = home / m["server"]["binary"], home / m["model"]["path"]
        except (KeyError, TypeError):
            raise NotInstalled(f"The install in {home} isn't readable. Run council setup again.") from None
        if binary.is_file() and model.is_file():
            return binary, model
        raise NotInstalled(f"The install in {home} is missing files. Run council setup again.")
    # Setups from before `council setup` keep working: llama-server on PATH and the model in ~/models.
    found, model = shutil.which("llama-server"), Path.home() / "models" / MODEL_FILE
    if found and model.is_file():
        return Path(found), model
    raise NotInstalled("The model isn't installed yet: run council setup, then try again.")


class Meter:
    """One progress line on a terminal, redrawn at most a few times a second; nothing when piped."""

    def __init__(self, total: int, out):
        self.size, self.out = total, out
        self.live = hasattr(out, "isatty") and out.isatty()
        self.last = 0.0

    def __call__(self, got: int) -> None:
        now = time.monotonic()
        if self.live and (now - self.last > 0.25 or got == self.size):
            self.last = now
            self.out.write(f"\r  {size(got)} of {size(self.size)}  ")
            self.out.flush()

    def done(self) -> None:
        if self.live:
            self.out.write("\n")


def fetch(client: httpx.Client, piece: Piece, dest: Path, out) -> None:
    """Streams the piece to dest and checks its size and sha256; dest is left for the caller to clean up."""
    h, got, meter = hashlib.sha256(), 0, Meter(piece.size, out)
    try:
        with client.stream("GET", piece.url) as r:
            if r.status_code != 200:
                raise SetupError(f"Downloading {piece.label} failed: {piece.url} answered HTTP {r.status_code}.")
            with dest.open("xb") as f:
                for chunk in r.iter_bytes(1 << 20):
                    got += len(chunk)
                    if got > piece.size:
                        raise SetupError(f"{piece.label} is larger than its pinned size.")
                    h.update(chunk)
                    f.write(chunk)
                    meter(got)
                f.flush()
                os.fsync(f.fileno())
    except httpx.HTTPError as e:
        raise SetupError(f"Downloading {piece.label} failed: {llm.describe(e)}.") from None
    finally:
        meter.done()
    if got != piece.size:
        raise SetupError(f"Downloading {piece.label} stopped at {gb(got)} of {gb(piece.size)}.")
    if h.hexdigest() != piece.sha256:
        raise SetupError(f"{piece.label} doesn't match its pinned sha256.")


def unpack(archive: Path, into: Path) -> Path:
    """Unpacks the server archive into a new folder and returns the folder to install as bin/."""
    into.mkdir()
    with tarfile.open(archive, "r:gz") as t:
        members = t.getmembers()
        # Every entry is checked before any is written, so a bad archive leaves nothing half-unpacked.
        for m in members:
            # The data filter would quietly make an absolute name relative; a release never has one.
            why = "an absolute path" if m.name.startswith("/") else None
            try:
                tarfile.data_filter(m, str(into))
            except tarfile.FilterError as e:
                why = str(e)
            if why:
                raise SetupError(f"The llama-server archive has an unsafe entry ({m.name}: {why}).")
        if sum(m.size for m in members) > UNPACK_LIMIT:
            raise SetupError("The llama-server archive unpacks to more than 1 GB.")
        t.extractall(into, members=members, filter="data")
    top = list(into.iterdir())
    return top[0] if len(top) == 1 and top[0].is_dir() and not top[0].is_symlink() else into


def server_files(root: Path) -> tuple[Path, dict[str, str]]:
    """The llama-server binary under root, and the sha256 of every regular file the archive shipped."""
    found = [p for p in root.rglob("llama-server") if p.is_file() and not p.is_symlink()]
    if len(found) != 1:
        raise SetupError(f"The llama-server archive holds {len(found)} llama-server programs, not one.")
    binary = found[0]
    if not binary.stat().st_mode & stat.S_IXUSR:
        binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    files = {str(p.relative_to(root)): sha256(p) for p in sorted(root.rglob("*"))
             if p.is_file() and not p.is_symlink()}
    return binary, files


def version(binary: Path) -> str:
    """The server's own version line; it fails here, not at the first review, if it can't run on this Mac."""
    try:
        r = subprocess.run([str(binary), "--version"], capture_output=True, text=True, timeout=60,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        raise SetupError(f"The downloaded llama-server doesn't run on this Mac ({e}).") from None
    lines = [x for x in (r.stdout + r.stderr).splitlines() if x.strip()]
    if r.returncode != 0:
        why = lines[-1] if lines else f"exit {r.returncode}"
        raise SetupError(f"The downloaded llama-server doesn't run on this Mac ({why}).")
    return next((x.strip() for x in lines if x.lower().startswith("version")), lines[0].strip() if lines else "")


def _write_json(path: Path, data: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


# What may sit in a home before setup has run: the chat's runs, and Finder's file. Staging folders are ours too.
OURS = {"runs", ".DS_Store"}


def strangers(home: Path) -> str | None:
    """Why setup mustn't install into this folder, or None: it only ever replaces what it made itself."""
    if not home.exists():
        return None
    if not home.is_dir():
        return "isn't a folder"
    # Setup writes its install.json before it places anything, so its own marks the folder as setup's even after
    # a setup killed midway; the pieces are then checked again by hash. Anyone else's, or one that can't be
    # read, leaves the folder someone else's.
    if (home / MANIFEST).exists():
        return None if read_manifest(home) else "already has files council setup didn't make"
    if any(e.name not in OURS and not e.name.startswith(".setup-") for e in home.iterdir()):
        return "already has files council setup didn't make"
    return None


def checked(home: Path, mac: Mac, need: int) -> str:
    return (f"This Mac passes the checks: Apple Silicon, {gb(mac.memory, 1 << 30)} of memory (needs "
            f"{gb(MIN_RAM, 1 << 30)}), {gb(mac.free)} free on the disk holding {home} (needs {gb(need)}).")


def open_client() -> httpx.Client:
    return httpx.Client(follow_redirects=True, headers={"User-Agent": USER_AGENT},
                        timeout=httpx.Timeout(60, connect=30))


def setup(home: Path, *, dry_run: bool = False, mac: Mac | None = None, client: httpx.Client | None = None,
          check_version: Callable[[Path], str] | None = None, out=sys.stdout) -> int:
    say = lambda line="": print(line, file=out, flush=True)  # noqa: E731
    mac = mac or read_mac(home)
    no = refusals(mac)
    if no:
        say("Not installing. " + " ".join(no))
        return 1
    manifest = read_manifest(home)
    foreign = strangers(home)
    if foreign:
        say(f"Not installing. {home} {foreign}; choose an empty folder or {paths.default_home()}.")
        return 1
    if manifest:
        say(f"Checking what's installed in {home}...")
    wanted = [p for p in PIECES if not intact(home, manifest, p)]
    if not wanted:
        say(f"Already installed in {home}: {SERVER.label} and {MODEL_FILE}, both matching their pinned "
            "sha256. Nothing to do.")
        return 0
    need = disk_needed(wanted)
    if mac.free < need:
        say(f"Not installing. Setup needs {gb(need)} free on the disk holding {home}; it has {gb(mac.free)}.")
        return 1
    say(checked(home, mac, need))
    if dry_run:
        say(f"Would download into {home}, then check each file's sha256 before putting it in place:")
        for p in wanted:
            say(f"  {p.label}, {size(p.size)}, from {p.url}")
            say(f"    sha256 {p.sha256}")
        say("Dry run: nothing was downloaded or written.")
        return 0
    return _install(home, wanted, manifest or {}, client, check_version or version, say, out)


def _install(home, wanted, manifest, client, check_version, say, out) -> int:
    made_home = not home.exists()
    paths.make_dir(home, top=home)
    # The lock is on the folder itself, so there is no lock file to leave behind or to unlink under another setup.
    lock = os.open(home, os.O_RDONLY)
    stage, undo = None, []

    def move(src: Path, dst: Path) -> None:
        os.rename(src, dst)
        undo.append(lambda: os.rename(dst, src))

    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SetupError(f"Another council setup is installing into {home}; wait for it to finish.") from None
        # A setup killed outright (not interrupted) leaves its staging folder; nothing else writes these.
        for old in home.glob(".setup-*"):
            shutil.rmtree(old, ignore_errors=True)
        stage = Path(tempfile.mkdtemp(prefix=".setup-", dir=home))
        own = client or open_client()
        try:
            for p in wanted:
                say(f"Downloading {p.label} ({size(p.size)})...")
                fetch(own, p, stage / p.key, out)
                say("  sha256 matches the pin.")
        finally:
            if client is None:
                own.close()
        record = {k: manifest[k] for k in ("server", "model") if k in manifest}
        if SERVER in wanted:
            root = unpack(stage / SERVER.key, stage / "unpacked")
            binary, files = server_files(root)
            line = check_version(binary)
            record["server"] = {"tag": LLAMA_TAG, "asset": LLAMA_ASSET, "url": SERVER.url, "sha256": SERVER.sha256,
                                "version": line, "binary": f"bin/{binary.relative_to(root)}",
                                "files": {f"bin/{k}": v for k, v in files.items()}}
        if MODEL in wanted:
            record["model"] = {"repo": MODEL_REPO, "revision": MODEL_REVISION, "file": MODEL_FILE,
                               "url": MODEL.url, "sha256": MODEL.sha256, "path": f"models/{MODEL_FILE}",
                               "files": {f"models/{MODEL_FILE}": MODEL.sha256}}
        # Everything is downloaded and verified before the first piece is put in place, and each move is undone
        # if a later step fails, so a failure leaves the folder as it was. A marker manifest goes first, keeping
        # the entries of pieces not being replaced, so a setup killed outright still owns the folder and a
        # rerun only fetches what doesn't match.
        if (home / MANIFEST).exists():
            move(home / MANIFEST, stage / "old-manifest")
        else:
            undo.append(lambda: (home / MANIFEST).unlink(missing_ok=True))
        kept = {p.key: manifest[p.key] for p in PIECES if p not in wanted and p.key in manifest}
        _write_json(home / MANIFEST, {**kept, "installer": INSTALLER, "placing": True})
        if SERVER in wanted:
            if (home / "bin").exists():
                move(home / "bin", stage / "old-bin")
            move(root, home / "bin")
        if MODEL in wanted:
            if not (home / "models").exists():
                paths.make_dir(home / "models", top=home)
                undo.append(lambda: (home / "models").rmdir())
            if (home / "models" / MODEL_FILE).exists():
                move(home / "models" / MODEL_FILE, stage / "old-model")
            move(stage / MODEL.key, home / "models" / MODEL_FILE)
        record["installer"] = INSTALLER
        record["installed_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        _write_json(home / MANIFEST, record)
    except BaseException:
        for step in reversed(undo):
            with contextlib.suppress(OSError):
                step()
        if stage is not None:
            shutil.rmtree(stage, ignore_errors=True)
        os.close(lock)
        if made_home:
            with contextlib.suppress(OSError):
                home.rmdir()
        raise
    shutil.rmtree(stage, ignore_errors=True)
    os.close(lock)
    server = record["server"]
    say(f"Installed in {home}:")
    say(f"  {server['binary']}  ({SERVER.label}{', ' + server['version'] if server.get('version') else ''})")
    say(f"  {record['model']['path']}  ({MODEL_REPO} at {MODEL_REVISION[:7]})")
    say(f"  {MANIFEST}  (what was installed, with each file's sha256)")
    say("Next: council chat")
    return 0
