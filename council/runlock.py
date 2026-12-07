"""A lock held while a run or eval writes its folder, so `council forget` can tell the folder is in use."""

from __future__ import annotations

import contextlib
import fcntl
import functools
import inspect
import os
from collections.abc import Iterator
from pathlib import Path

LOCK = ".lock"


@contextlib.contextmanager
def writing(folder: Path) -> Iterator[None]:
    # Shared, because eval lanes write one eval folder from several processes; the OS drops it when a
    # process dies, so a crashed run reads as free.
    fd = os.open(folder / LOCK, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH)
        except OSError:
            # Some external and network drives can't lock; forget's recent-writes check still covers them.
            pass
        yield
    finally:
        os.close(fd)


def writes(param: str):
    """Holds `writing` on the folder named by that argument for the whole call."""
    def wrap(fn):
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        async def inner(*args, **kwargs):
            with writing(Path(sig.bind(*args, **kwargs).arguments[param])):
                return await fn(*args, **kwargs)
        return inner
    return wrap


def locks(folder: Path, root: Path) -> list[Path]:
    """The locks inside the folder, and those of the folders between it and root (an eval it sits in)."""
    above = [d / LOCK for d in folder.parents if root in d.parents]
    return sorted(set(folder.rglob(LOCK)) | {p for p in above if p.exists()})


def claim(folder: Path, root: Path, held: dict[Path, int]) -> bool:
    """Takes every lock that guards the folder exclusively, into held; False if a writer holds one. The
    caller closes held once the folder is gone, so a resume can't slip in between check and delete."""
    for lock in locks(folder, root):
        # flock conflicts across separate opens even in one process, so a lock two folders share is
        # opened once.
        lock = lock.resolve()
        if lock in held:
            continue
        try:
            fd = os.open(lock, os.O_RDONLY)
        except FileNotFoundError:
            continue
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return False
        except OSError:
            pass
        held[lock] = fd
    return True
