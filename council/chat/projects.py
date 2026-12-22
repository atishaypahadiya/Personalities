"""The owner's answers per project, so the next panel on the same work doesn't ask again."""
from __future__ import annotations

import json
import re
import secrets
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from ..paths import make_dir

FOLDER = "projects"
# Hosts that hold many people's projects: the project is the first path segments, not the whole site.
SHARED_HOSTS = {"github.com": 2, "gitlab.com": 2, "bitbucket.org": 2, "huggingface.co": 2, "codeberg.org": 2,
                "docs.google.com": 3, "drive.google.com": 3, "notion.so": 2, "medium.com": 1,
                "x.com": 1, "twitter.com": 1, "youtube.com": 1, "linkedin.com": 2, "dropbox.com": 3}


def key_for(piece: str, typed: bool, chat_id: str) -> str:
    """A link's site, with its owner and repo or document on shared hosts; else this chat, since chats have no names yet."""
    if not typed and re.match(r"https?://", piece):
        url = urlparse(piece)
        host = (url.hostname or "").removeprefix("www.")
        if host:
            depth = next((n for h, n in SHARED_HOSTS.items() if host == h or host.endswith("." + h)), 0)
            segs = [s for s in url.path.split("/") if s][:depth]
            return "/".join([host, *segs])
    return f"chat-{chat_id}"


def _safe(key: str) -> str:
    return re.sub(r"[^a-z0-9.-]+", "-", key.lower()).strip(".-")[:100] or "project"


class Projects:
    def __init__(self, runs: Path):
        self.dir = Path(runs) / FOLDER

    def _path(self, key: str) -> Path:
        return self.dir / f"{_safe(key)}.json"

    def read(self, key: str) -> dict:
        try:
            data = json.loads(self._path(key).read_text())
        except (OSError, ValueError):
            return {}
        slots = data.get("slots") if isinstance(data, dict) else None
        return {k: v for k, v in (slots or {}).items() if isinstance(v, dict) and isinstance(v.get("value"), str)}

    def _write(self, key: str, slots: dict) -> None:
        make_dir(self.dir)
        tmp = self.dir / f".{_safe(key)}.{secrets.token_hex(3)}.tmp"
        tmp.write_text(json.dumps({"key": key, "slots": slots}, indent=1))
        tmp.replace(self._path(key))

    def remember(self, key: str, slot: str, value: str, over: str = "") -> None:
        """over: what the work said when the owner chose otherwise, so the same disagreement isn't asked again."""
        slots = self.read(key)
        slots[slot] = {"value": value, "at": datetime.now().astimezone().isoformat(timespec="seconds"),
                       "source": "you", **({"over": over} if over else {})}
        self._write(key, slots)

    def forget(self, key: str, slot: str) -> None:
        slots = self.read(key)
        if slots.pop(slot, None) is not None:
            self._write(key, slots)
