"""`council forget`: delete the copies of reviewed work kept outside the run folders, and named runs."""

from __future__ import annotations

import functools
import json
import os
import shutil
import socket
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from .chat.projects import FOLDER as PROJECTS
from .chat.store import FOLDER as CHATS, Chats, lock_path, locked, valid
from .llm import listening_pids
from .runlock import claim, locks

# serve.sh writes the key just before the launch record and the server's bind, so a young file may
# belong to a server that is still starting.
STARTING_S = 60
# Folders from before run locks: crashed runs keep status "running" so they can resume, so recent
# writes are the only sign of a live one.
ACTIVE_S = 300


def server_live(state: Path, port: int) -> bool:
    """Errs towards live: a wrongly kept key costs nothing, a wrongly deleted one breaks every call."""
    try:
        os.kill(int(json.loads((state / f"server-{port}.json").read_text())["pid"]), 0)
        return True
    except PermissionError:
        return True
    except (OSError, OverflowError, ValueError, KeyError, TypeError):
        pass
    if listening_pids(port):
        return True
    try:
        with socket.create_connection(("localhost", port), timeout=0.5):
            return True
    except OSError:
        return False


def _young(p: Path) -> bool:
    return time.time() - p.lstat().st_mtime < STARTING_S


def leftovers(state: Path, is_live: Callable[[int], bool] | None = None
              ) -> tuple[list[Path], dict[int, str], list[tuple[Path, OSError]]]:
    """Saved slots, and the keys, launch records and slot folders of servers that have stopped; plus
    the ports whose files were kept and why, and the folders that couldn't be read."""
    is_live = functools.cache(is_live or (lambda port: server_live(state, port)))
    found, kept, unread = [], {}, []
    for d in sorted(state.glob("slots-*")):
        port = d.name.removeprefix("slots-")
        # A linked or non-port folder isn't one serve.sh made, so what's in it isn't ours to delete.
        if not port.isdigit() or d.is_symlink() or not d.is_dir():
            continue
        # Every file in a slot folder is a saved prompt, so it holds the work; nothing reads one after its run.
        try:
            entries = set(d.iterdir())
        except OSError as e:
            unread.append((d, e))
            continue
        files = sorted(f for f in entries if f.is_file() or f.is_symlink())
        found += files
        if entries == set(files):
            if is_live(int(port)):
                kept[int(port)] = "still running"
            else:
                found.append(d)
    found += sorted(p for p in state.glob(".key.*") if (p.is_file() or p.is_symlink()) and not _young(p))
    for p in sorted(state.glob("server-*.key")) + sorted(state.glob("server-*.json")):
        port = p.stem.removeprefix("server-")
        if not port.isdigit() or not (p.is_file() or p.is_symlink()):
            continue
        if _young(p):
            kept.setdefault(int(port), "starting or running (written under a minute ago)")
        elif is_live(int(port)):
            kept[int(port)] = "still running"
        else:
            found.append(p)
    return found, dict(sorted(kept.items())), unread


def run_folders(refs: list[str], runs: Path) -> tuple[list[Path], list[int]]:
    """Folders strictly inside runs/, by path or by exact name, none still being written; plus the lock
    fds that keep it so until the caller closes them after the delete."""
    root, chosen, held = runs.resolve(), [], {}
    try:
        for ref in refs:
            _check(ref, runs, root, chosen, held)
    except ValueError:
        for fd in held.values():
            os.close(fd)
        raise
    chosen = sorted(set(chosen))
    return [p for p in chosen if not any(q in p.parents for q in chosen)], list(held.values())


def _check(ref: str, runs: Path, root: Path, chosen: list[Path], held: dict[Path, int]) -> None:
    given = Path(ref).expanduser()
    if not given.exists() and (runs / ref).exists():
        given = runs / ref
    # A link would delete its target and leave the link behind.
    if given.is_symlink():
        raise ValueError(f"{ref} is a link; name the run folder itself")
    p = given.resolve()
    if p == root or root not in p.parents or not p.is_dir() or p.name in (CHATS, PROJECTS):
        raise ValueError(f"{ref} is not a run folder inside {runs}")
    if not claim(p, root, held):
        raise ValueError(f"{ref} is still running; stop it first")
    if not locks(p, root):
        try:
            newest = max((f.lstat().st_mtime for f in p.rglob("*")), default=p.lstat().st_mtime)
        except OSError:
            newest = time.time()
        if time.time() - newest < ACTIVE_S:
            raise ValueError(f"{ref} changed in the last {ACTIVE_S // 60} minutes and may still be running; "
                             "stop it first, or try again later")
    chosen.append(p)


def dropped(chat: Path) -> Path:
    """The folder of files dropped into a chat."""
    return chat.with_name(f"{chat.stem}.files")


def size(p: Path) -> int:
    if p.is_dir() and not p.is_symlink():
        return sum(f.lstat().st_size for f in p.rglob("*") if f.is_file() and not f.is_symlink())
    return p.lstat().st_size


def forget(leftover: list[Path], runs: list[Path], dry_run: bool) -> Iterator[tuple[Path, int, OSError | None]]:
    """Deletes one item at a time, so a failure partway still reports what went before it."""
    for p in leftover + runs:
        try:
            n = size(p)
            files = dropped(p)
            if p.parent.name == CHATS and p.suffix == ".json" and files.is_dir() and not files.is_symlink():
                n += size(files)
            # A chat's answers are kept under its name, so forgetting the chat forgets them too.
            memory = p.parent.parent / PROJECTS / f"chat-{p.stem}.json"
            if p.parent.name == CHATS and p.suffix == ".json" and memory.is_file() and not memory.is_symlink():
                n += size(memory)
            if not dry_run:
                if p in runs:
                    shutil.rmtree(p)
                elif p.parent.name == CHATS and p.suffix == ".json":
                    with locked(p):
                        p.unlink(missing_ok=True)
                        if files.is_dir() and not files.is_symlink():
                            shutil.rmtree(files)
                        if memory.is_file() and not memory.is_symlink():
                            memory.unlink()
                    lock_path(p).unlink(missing_ok=True)
                elif p.parent.name == CHATS and p.name.endswith(".files") and p.is_dir() and not p.is_symlink():
                    shutil.rmtree(p)
                elif p.is_dir() and not p.is_symlink():
                    # Only ever an emptied slot folder; anything left in it should stop the delete.
                    p.rmdir()
                else:
                    p.unlink(missing_ok=True)
            yield p, n, None
        except OSError as e:
            yield p, 0, e


def chat_files(runs: Path, ids: list[str], every: bool, run_ids: list[str]) -> tuple[list[Path], list[str]]:
    """Chat files to delete: those named, all of them, and those with a panel for any of the runs; plus ids not found."""
    chats, found, missing = Chats(runs), set(), []
    if every:
        found.update((runs / CHATS).glob("*.json"))
    for i in ids:
        p = runs / CHATS / f"{i}.json"
        if valid(i) and p.is_file():
            found.add(p)
        else:
            missing.append(i)
    for r in run_ids:
        found.update(chats.referencing(r))
    if found or every:
        d = runs / CHATS
        found.update(d.glob(".*.tmp"))
        found.update(f for f in d.glob(".*.lock") if not (d / f"{f.name[1:-5]}.json").exists())
        found.update(f for f in d.glob("*.files") if f.is_dir() and not f.is_symlink()
                     and not (d / f"{f.name[:-6]}.json").exists())
        found.update(f for f in (runs / PROJECTS).glob("chat-*.json") if f.is_file() and not f.is_symlink()
                     and not (d / f"{f.stem[5:]}.json").exists())
    return sorted(found), missing
