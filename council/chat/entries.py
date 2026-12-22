"""What the server reads back: a chat's latest shared piece, its panel's mode and history, and a past panel's events."""
from __future__ import annotations

import re
import traceback
from datetime import datetime
from pathlib import Path

from ..review import read_json
from ..viewer import panel_mode, scrubber
from .panel import choose, cut_note, map_event, seat_points, sentence, short
from .view import shown_name

HISTORY = 20
# A slot holds 24k tokens; at three to four characters a token, 60k leaves room for a panel's prompt and the reply.
TEXT_CHARS = 12_000
HISTORY_CHARS = 60_000
CUT_NOTE = "[… the rest is in the chat; the panel reads it within its budget]"
PANEL_THIS = "panel this"
# A short line around one link ("thoughts on <link>?") is about the linked page, not the line.
LINK_LINE_WORDS = 25
URL = re.compile(r"https?://\S+")
URL_TAIL = ".,;:!?)]}'\"”’"
# Wants from the line's fixed list (preflight.WANTS); any other Want, in the owner's words, picks by the piece.
SWEEP_WANTS = ("critique", "a stress test")
PERSPECTIVES_WANTS = ("deciding", "encouragement")


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def piece_of(entry: dict) -> tuple[str, bool] | None:
    """What one owner message shares, with whether it was typed; None for "panel this", @-questions and blanks.

    A typed path is typed text: the panel reads only files dropped into the chat, never one a message names."""
    if entry.get("role") != "owner":
        return None
    if entry.get("file"):
        return entry["file"], False
    text = entry.get("text") or ""
    bare = text.strip()
    if not bare or bare.lower() == PANEL_THIS or bare.startswith("@"):
        return None
    if URL.fullmatch(bare):
        return bare, False
    links = URL.findall(bare)
    if len(bare.split()) < LINK_LINE_WORDS and len(links) == 1:
        return links[0].rstrip(URL_TAIL), False
    return text, True


def shared_at(entries: list[dict], about: int | None = None) -> int | None:
    """The index of the owner's latest message that shares something, of any length; with about, at or before it."""
    end = len(entries) if about is None else about + 1
    for k in range(end - 1, -1, -1):
        piece = piece_of(entries[k])
        if piece is None:
            continue
        if piece[1]:
            # A file dropped and a line typed after it, with no reply between, are one message about the file.
            for j in range(k - 1, -1, -1):
                if entries[j].get("role") != "owner":
                    break
                if entries[j].get("file"):
                    return j
        return k
    return None


def shared_piece(entries: list[dict], about: int | None = None) -> tuple[str, bool] | None:
    k = shared_at(entries, about)
    return None if k is None else piece_of(entries[k])


def perspectives_size(piece: tuple[str, bool]) -> str:
    text, typed = piece
    # Typed text under the word limit can't be cut by the token budget, so cut is known to be False.
    return choose("text" if typed else "page", len(text.split()), False)


def mode_of(piece: tuple[str, bool], want: str = "") -> tuple[str, str]:
    """The mode a panel on this piece runs in unless the owner picks another, and why: by the Want, else the piece."""
    w = " ".join(want.lower().split()).rstrip(".?!")
    size = perspectives_size(piece)
    named = "the quick panel" if size == "quick" else "Perspectives"
    if w in SWEEP_WANTS:
        return "sweep", f"{w[:1].upper()}{w[1:]} gets Sweep."
    if w in PERSPECTIVES_WANTS:
        return size, f"{w[:1].upper()}{w[1:]}{' on short typed text' if size == 'quick' else ''} gets {named}."
    if not piece[1]:
        return "sweep", "Links and files get Sweep."
    return size, f"{'Short' if size == 'quick' else 'Longer'} typed text gets {named}."


def _capped(text: str) -> str:
    return text if len(text) <= TEXT_CHARS else text[:TEXT_CHARS].rstrip() + "\n\n" + CUT_NOTE


def history(entries: list[dict]) -> list[dict]:
    """The chat's latest turns for the model: each long text cut to its start, the oldest dropped past the cap."""
    out = []
    for e in entries[-HISTORY:]:
        if e.get("role") == "owner":
            out.append({"role": "user", "content": f"(shared a file: {e['text']})" if e.get("file")
                        else _capped(e["text"])})
        elif e.get("role") == "model":
            out.append({"role": "assistant", "content": _capped(e["text"])})
        elif e.get("role") == "seat":
            said = "couldn't answer." if e.get("error") else f"answered: {e['text']}"
            out.append({"role": "assistant", "content": _capped(f"{e.get('name', e['seat'])} {said}")})
    total = sum(len(m["content"]) for m in out)
    while len(out) > 1 and total > HISTORY_CHARS:
        total -= len(out.pop(0)["content"])
    # Some chat templates refuse a conversation that opens with the assistant.
    while len(out) > 1 and out[0]["role"] != "user":
        out.pop(0)
    return out


def safe_name(name: str) -> str:
    base = re.sub(r"[^A-Za-z0-9._ -]", "_", Path(name.replace("\\", "/")).name).strip(" .")
    return base[-120:] or "file"


def replay(run_dir: Path) -> tuple[list[dict], bool]:
    """A panel's events rebuilt from its folder, and whether the chairman finished it."""
    events, finished = [], False
    try:
        meta = read_json(run_dir / "run.json")
        label_of = {sid: lab for lab, sid in meta["labels"].items()}
        scrub = scrubber(meta) if panel_mode(meta) == "sweep" else None
        inp = meta.get("input") or {}
        if note := cut_note(bool(inp.get("cut")), inp.get("cut_pct") or 0):
            events.append(note)
        for s in meta["seats"]:
            if s["id"] in label_of and (run_dir / "round1" / f"{s['id']}.json").exists():
                events.append({"type": "seat", "seat": s["id"], "name": shown_name(s["id"], s["name"]),
                               "mode": panel_mode(meta),
                               "points": seat_points(run_dir, s["id"], label_of[s["id"]], scrub)})
        if (run_dir / "angle-map.json").exists():
            events += [map_event(run_dir), {"type": "done", "run": str(run_dir)}]
            finished = True
    except Exception as e:  # noqa: BLE001 - a damaged folder gets one plain line, like any other failure
        traceback.print_exc()
        return [{"type": "error", "message": sentence("This panel's folder couldn't be read", short(e))}], False
    if not finished:
        landed = "calls" if panel_mode(meta) == "sweep" else "seats"
        events.append({"type": "error",
                       "message": f"This panel didn't finish, so only the {landed} that landed are here."})
    return events, finished
