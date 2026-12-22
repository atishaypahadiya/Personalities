"""Saved chats: one JSON file each in runs/chats/."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import secrets
from datetime import datetime
from pathlib import Path

from ..paths import make_dir

FOLDER = "chats"
ID = re.compile(r"[A-Za-z0-9-]+")


class ChatGone(Exception):
    pass


def valid(chat_id: str) -> bool:
    return ID.fullmatch(chat_id) is not None


def lock_path(chat: Path) -> Path:
    return chat.with_name(f".{chat.stem}.lock")


@contextlib.contextmanager
def locked(chat: Path):
    """Held by append and by forget, so a chat deleted mid-append is not written back."""
    with open(lock_path(chat), "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


TITLE_CHARS = 60
# The kinds of review a Want can be; as a chat's title they'd name nothing (preflight.WANTS).
WANTS = ("critique", "deciding", "a stress test", "encouragement")


def _when(iso: str) -> float:
    """Seconds since the epoch, so times written with different offsets sort in the order they happened."""
    try:
        d = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return 0.0
    return (d if d.tzinfo else d.astimezone()).timestamp()


class Chats:
    def __init__(self, root: Path):
        self.dir = Path(root) / FOLDER

    def _path(self, chat_id: str) -> Path:
        if not valid(chat_id):
            raise ValueError(f"bad chat id {chat_id!r}")
        return self.dir / f"{chat_id}.json"

    def _write(self, chat_id: str, data: dict) -> None:
        # The server appends while the owner may forget, so a reader never sees half a file.
        tmp = self.dir / f".{chat_id}.{secrets.token_hex(3)}.tmp"
        try:
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
            os.replace(tmp, self._path(chat_id))
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    def new(self) -> str:
        make_dir(self.dir)
        now = datetime.now().astimezone()
        chat_id = f"{now:%Y-%m-%d-%H%M%S}-{secrets.token_hex(2)}"
        self._write(chat_id, {"id": chat_id, "created": now.isoformat(timespec="seconds"), "entries": []})
        return chat_id

    def _read(self, chat_id: str) -> dict:
        return json.loads(self._path(chat_id).read_text())

    def load(self, chat_id: str) -> list[dict]:
        return self._read(chat_id)["entries"]

    def append(self, chat_id: str, entry: dict) -> int:
        """Adds the entry and returns its index."""
        p = self._path(chat_id)
        if not p.exists():
            raise ChatGone(chat_id)
        with locked(p):
            if not p.exists():
                lock_path(p).unlink(missing_ok=True)
                raise ChatGone(chat_id)
            data = self._read(chat_id)
            data["entries"].append(entry)
            self._write(chat_id, data)
            return len(data["entries"]) - 1

    def summaries(self) -> list[dict]:
        """Every chat with something in it, most recently active first, for the page's list."""
        out = []
        for p in self.dir.glob("*.json"):
            if not valid(p.stem):
                continue
            try:
                data = json.loads(p.read_text())
                entries = [e for e in data["entries"] if isinstance(e, dict)]
            except (OSError, ValueError, KeyError, TypeError):
                continue
            first = next((e for e in entries if e.get("role") == "owner" and isinstance(e.get("text"), str)
                          and e["text"].strip() and not e["text"].lstrip().startswith("@")), None)
            if first is None:
                continue
            title = first["text"].strip().splitlines()[0]
            # Once a line is settled, its question names the chat better than whatever was said first.
            want = next((e["slots"]["want"].get("value") for e in reversed(entries) if e.get("type") == "context"
                         and isinstance(e.get("slots"), dict) and isinstance(e["slots"].get("want"), dict)), None)
            if isinstance(want, str) and want.strip() and want.strip().lower() not in WANTS:
                title = want.strip()
            at = max((e["at"] for e in entries if isinstance(e.get("at"), str)), default=data.get("created", ""))
            out.append({"id": p.stem, "title": title if len(title) <= TITLE_CHARS else title[:TITLE_CHARS - 1] + "…",
                        "at": at, "panels": sum(1 for e in entries if e.get("type") == "panel")})
        return sorted(out, key=lambda c: (_when(c["at"]), c["id"]), reverse=True)

    def latest(self) -> str | None:
        return max((p.stem for p in self.dir.glob("*.json")), default=None)

    def referencing(self, run_id: str) -> list[Path]:
        found = []
        for p in sorted(self.dir.glob("*.json")):
            try:
                entries = json.loads(p.read_text())["entries"]
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if any(isinstance(e, dict) and e.get("type") == "panel" and e.get("run") == run_id for e in entries):
                found.append(p)
        return found
