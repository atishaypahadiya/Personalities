"""Follow-up questions to one seat, answered from that seat's persona, the work and its own points."""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import AsyncIterator

from .. import prompts
from ..cards import load_cards
from ..llm import Server
from ..review import load_work, read_json
from .panel import seat_points
from .talk import stream_reply


def _norm(s: str) -> str:
    return " ".join(s.lower().replace("-", " ").split())


def parse_at(text: str, seats: dict[str, str]) -> tuple[str, str] | None:
    """The seat id and question of "@name question"; None when no known seat is addressed."""
    if not text.startswith("@"):
        return None
    best: tuple[int, str, str] | None = None
    for sid, name in seats.items():
        for alias in {sid, name, name.removeprefix("The ")}:
            # Hyphens and spaces are interchangeable, so the pattern spells the alias word by word.
            words = re.split(r"[-\s]+", alias.strip())
            pattern = r"@" + r"[-\s]+".join(re.escape(w) for w in words) + r"(?![\w-])[\s,:;]*(.*)"
            m = re.match(pattern, text, re.I | re.S)
            if m and m.group(1).strip() and (best is None or len(alias) > best[0]):
                best = (len(alias), sid, m.group(1).strip())
    return (best[1], best[2]) if best else None


def messages_for(run_dir: Path, seat_id: str, question: str) -> list[dict]:
    meta = read_json(run_dir / "run.json")
    if seat_id not in {s["id"] for s in meta["seats"]}:
        raise KeyError(seat_id)
    card = next(c for c in load_cards() if c.id == seat_id)
    work = load_work(run_dir, meta)
    label = next(lab for lab, sid in meta["labels"].items() if sid == seat_id)
    points = "\n".join(f"- {p['text']} (\"{p['quote']}\")" for p in seat_points(run_dir, seat_id, label))
    system = (f"{prompts.seat_block(card, look=prompts.seat_look(work, card))}\n\n{prompts.work_block(work)}\n\n"
              f"## Your points\n\nYou already gave these about the work:\n{points}\n\n"
              "The owner now asks you a follow-up. Answer as this seat, briefly, from what you said and the work. "
              "Give an angle, not a verdict or a score.")
    return [{"role": "system", "content": system}, {"role": "user", "content": question}]


async def ask_seat(server: Server, run_dir: Path, seat_id: str, question: str) -> AsyncIterator[str]:
    answer = ""
    async for chunk in stream_reply(server, messages_for(run_dir, seat_id, question)):
        answer += chunk
        yield chunk
    row = {"at": datetime.now().astimezone().isoformat(timespec="seconds"),
           "seat": seat_id, "question": question, "answer": answer}
    with (run_dir / "followups.jsonl").open("a") as f:
        f.write(json.dumps(row) + "\n")
