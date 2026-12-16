"""Shared by both panel runners and the converter: stdlib only, so each runs in its own venv."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_PYTHON = HERE.parents[2] / ".venv" / "bin" / "python"
SEEDS = (101, 202, 303)
VERSIONS = ("clean", "flawed")
VALID_TRIES = 2       # frozen llm.py: at most two attempts
OUTSIDE_RETRIES = 2   # the rules: a call that fails outside the arm is retried at most twice


def require_manifest(model: str | Path | None = None) -> None:
    """Run manifest.py --check in its own process (it imports the frozen council, which can't share a
    process with the scorer's or the live repo's) and stop on any difference from the pins."""
    cmd = [str(REPO_PYTHON), "-I", "-B", str(HERE / "manifest.py"), "--check"]
    if model is not None:
        cmd += ["--model", str(model)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit((r.stderr or r.stdout).strip() or "manifest check failed")


def canon(obj) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def sha(obj) -> str:
    data = obj.encode() if isinstance(obj, str) else canon(obj).encode()
    return hashlib.sha256(data).hexdigest()


def file_sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False))
    tmp.replace(path)


def append_jsonl(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        fh.flush()


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def load_prompt(path: Path) -> dict:
    """A built prompt file, refusing one whose text or schema no longer matches its recorded hash."""
    p = json.loads(Path(path).read_text())
    if sha(p["system"] + "\0" + p["user"]) != p["prompt_sha"] or sha(p["schema"]) != p["schema_sha"]:
        raise SystemExit(f"{path.name}: prompt or schema differs from its recorded hash")
    return p


def prompt_files(prompts_dir: Path, only: list[str] | None = None) -> list[Path]:
    files = sorted(Path(prompts_dir).glob("*.json"))
    return [f for f in files if not only or f.stem in only or f.stem.rsplit("-", 2)[0] in only]


def spent(out: Path) -> float:
    """Spend so far from the call log: each finished call's cost from its usage, its worst case when no
    usage came back (nothing for a rejected request, which isn't billed), and the worst case of every
    call started and not finished, whether in flight or lost to a crash."""
    rows = read_jsonl(out / "calls.jsonl")
    ends = {(r["job"], r["attempt"], r["try"]): r for r in rows if r.get("event") == "end"}
    total = 0.0
    for r in rows:
        if r.get("event") != "start":
            continue
        e = ends.get((r["job"], r["attempt"], r["try"]))
        if e is None:
            total += r["worst_usd"]
        elif e.get("billed") is False:
            continue
        else:
            total += e["cost"] if e.get("usage") else r["worst_usd"]
    return total


# --- validation ---------------------------------------------------------------

def validate(content, schema: dict) -> list[str]:
    """Problems with an answer against the panel schema: exactly the seats, each with exactly its
    parts, every part with its strings and a stakes value from its list. Lengths are not checked
    here: long quotes and points are cut later, as the rules say."""
    errs: list[str] = []
    defs = schema.get("$defs", {})

    def check(value, sch: dict, where: str) -> None:
        if "$ref" in sch:
            sch = defs[sch["$ref"].rsplit("/", 1)[1]]
        t = sch.get("type")
        if t == "object":
            if not isinstance(value, dict):
                errs.append(f"{where}: not an object")
                return
            want = set(sch.get("required", []))
            have = set(value)
            if have != want:
                missing, extra = sorted(want - have), sorted(have - want)
                errs.append(f"{where}: missing {missing}" if missing else f"{where}: unexpected {extra}")
                if missing:
                    return
            for k, sub in sch.get("properties", {}).items():
                if k in value:
                    check(value[k], sub, f"{where}/{k}")
        elif t == "string":
            if not isinstance(value, str):
                errs.append(f"{where}: not a string")
            elif "enum" in sch and value not in sch["enum"]:
                errs.append(f"{where}: {value!r} not in {sch['enum']}")
        else:
            errs.append(f"{where}: schema type {t} not handled")

    check(content, schema, "")
    return errs


def cut(content: dict, quote_max: int, point_max: int) -> tuple[dict, int]:
    """The answer with every quote and point cut to the council's limits, and how many were cut."""
    n = 0
    out = {}
    for seat, parts in content.items():
        out[seat] = {}
        for field, part in parts.items():
            p = dict(part)
            for k, lim in (("quote", quote_max), ("point", point_max)):
                if len(p[k]) > lim:
                    p[k] = p[k][:lim]
                    n += 1
            out[seat][field] = p
    return out, n


# --- the retry policy -----------------------------------------------------------

# Outcomes that fail the replicate at once, never sent again: a refusal, a request the API rejected
# (a 4xx), and an answer from any model but the one named.
TERMINAL = ("refusal", "request_rejected", "wrong_model")


def next_step(events: list[dict], base_max: int) -> dict:
    """Where a job stands, from its attempt log. A 'start' with no matching 'end' is a call lost to a
    crash, which counts as a failure outside the arm. Outcomes: valid; TERMINAL (fails, no retry); cut
    (next attempt, output limit doubled); invalid (next attempt, same limit); error (the same attempt
    again, at most OUTSIDE_RETRIES times)."""
    ends = {(e["attempt"], e["try"]): e for e in events if e["event"] == "end"}
    seq = []
    for e in events:
        if e["event"] == "start":
            seq.append(ends.get((e["attempt"], e["try"]), {"outcome": "lost", **e}))
    attempt, tries, max_tokens = 0, 0, base_max
    for e in seq:
        o = e["outcome"]
        if o == "valid":
            return {"done": True, "status": "valid", "final": e}
        if o in TERMINAL:
            return {"done": True, "status": "failed", "reason": o, "final": e}
        if o in ("cut", "invalid"):
            attempt, tries = attempt + 1, 0
            if o == "cut":
                max_tokens *= 2
        else:
            tries += 1
            if tries > OUTSIDE_RETRIES:
                return {"done": True, "status": "failed", "reason": f"outside failures: {o}", "final": e}
        if attempt >= VALID_TRIES:
            return {"done": True, "status": "failed", "reason": f"still {o} after {VALID_TRIES} attempts", "final": e}
    return {"done": False, "attempt": attempt, "try": tries, "max_tokens": max_tokens}


def finish(answers_dir: Path, job: str, events: list[dict], state: dict, extra: dict) -> dict:
    """The job's final record: the valid answer (as parsed, before any cut) or why it failed."""
    final = state["final"]
    rec = {"job": job, "status": state["status"], "reason": state.get("reason"),
           "content": final.get("content") if state["status"] == "valid" else None,
           "attempts": [e for e in events if e["event"] == "end"],
           "lost_calls": sum(1 for e in events if e["event"] == "start")
                         - sum(1 for e in events if e["event"] == "end"),
           **extra}
    write_json(answers_dir / f"{job}.json", rec)
    return rec
