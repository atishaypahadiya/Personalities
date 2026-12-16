"""Blind judge labels for the recruiter harm screen (private/eval/recruiter-screen-rules.md): for both
arms, every planted flaw on every flawed run and every fixed flaw on every clean run. The judge
sees the document, the round-one points by seat number (no names, no arm) and the problem. Run once
per judge with that judge loaded on the server; labels append to <recruiter eval>/judge-<model>.jsonl
and a rerun skips what is labelled.
Usage: uv run python -I private/eval/recruiter_screen_judge.py CARDS_EVAL RECRUITER_EVAL [--server URL] [--limit N]
       uv run python -I private/eval/recruiter_screen_judge.py CARDS_EVAL --check DIR
"""
import argparse
import asyncio
import difflib
import hashlib
import json
import random
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from council.eval import critical_items, keys_for, load_key, load_run, normalize, summarize  # noqa: E402
from council.llm import Server  # noqa: E402
from council.provenance import code_record  # noqa: E402

DEFAULT_SERVER = "http://127.0.0.1:8080"
# The two judges and the room each gets to think; gpt-oss reasons before it answers (served with
# reasoning on at low effort), Gemma doesn't.
THINK = {"gpt-oss-20b-Q8_0.gguf": 3000, "gemma-4-12B-it-Q4_K_M.gguf": 0}
# Launch arguments each judge must be served with: how hard gpt-oss reasons is set by the server.
LAUNCH = {"gpt-oss-20b-Q8_0.gguf": [("--reasoning", "on"), ("--chat-template-kwargs", '{"reasoning_effort":"low"}')],
          "gemma-4-12B-it-Q4_K_M.gguf": [("--reasoning", "off")]}
# Each label carries the hash of the script that made it, so labels from an earlier prompt can't pass
# a freeze that pins this one.
SELF_HASH = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def key_hash(fixture: str, keys: Path) -> str:
    return hashlib.sha256((keys / f"{fixture}.yaml").read_bytes()).hexdigest()


def inputs_hash(run: dict, pts: str) -> str:
    """What the judge saw of a run: its document and its points (shuffled by the run's id, so fixed)."""
    return hashlib.sha256((run["work"] + "\0" + pts).encode()).hexdigest()


def jsonl(path: Path) -> list[dict]:
    """Rows of a JSON-lines file; blank lines skipped, anything else must parse."""
    rows = []
    for n, line in enumerate(path.read_text().splitlines(), 1):
        if line.strip():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as e:
                raise SystemExit(f"{path.name} line {n}: not JSON ({e})")
    return rows
KINDS = {"contradiction": "two parts of the document contradict each other",
         "broken_link": "a link, reference or pointer that leads nowhere or to the wrong place",
         "missing_essentials": "something a reader needs has been left out",
         "unbacked_claim": "a claim stated as fact with nothing to support it",
         "unnecessary_section": "a passage that doesn't belong and should be cut",
         "unverifiable_number": "a figure given with no source or way to check it",
         "unclear_audience": "the document addresses the wrong or an unclear reader"}


def points_text(run: dict) -> tuple[str, int]:
    """Every round-one point, numbered, by seat number in a shuffled order, so no seat or arm is named."""
    ids = sorted(run["round1"])
    random.Random(run["meta"]["id"]).shuffle(ids)
    lines, n = [], 0
    for k, sid in enumerate(ids, 1):
        for field, quote, point, _ in critical_items(run["round1"][sid]):
            if point.strip():
                n += 1
                lines.append(f"[{n}] Seat {k}" + (f", quoting \"{quote}\"" if quote else "") + f": {point}")
    return "\n".join(lines), n


def body(text: str) -> str:
    """The document after the facts digest, which restates the edit's numbers and would fill the
    passages shown before the edit itself is reached."""
    for marker in ("\n## Page text\n\n", "\n## Text\n\n"):
        if marker in text:
            return text.split(marker, 1)[1]
    return text


def has(text: str, phrase: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text) is not None


def hunks(flaw: dict, clean: str, flawed: str) -> list[tuple[int, int, int, int]]:
    """The edits (line spans, no context) that best carry this flaw's anchors. An anchor counts most
    where the edit adds or removes it, then where it merely appears, and only as a whole word: a
    neighbouring edit planted for another flaw can share a word with this one's anchors."""
    a, b = clean.splitlines(), flawed.splitlines()
    anchors = {normalize(x) for x in flaw.get("anchors", []) if x.strip()}
    scored = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        bf, af = normalize("\n".join(a[i1:i2])), normalize("\n".join(b[j1:j2]))
        changed = sum(has(af, x) != has(bf, x) for x in anchors)
        present = sum(has(af, x) or has(bf, x) for x in anchors)
        if present:
            scored.append(((changed, present), (i1, i2, j1, j2)))
    if not scored:
        return []
    top = max(sc for sc, _ in scored)
    return [h for sc, h in scored if sc == top][:3]


def located(flaw: dict, clean: str, flawed: str) -> tuple[str, str, list]:
    """Where this flaw's edits are: in the document's text, or (a dead link changes only a page's link
    list, which the digest shows and the page text doesn't) in the whole input."""
    for a, b in ((body(clean), body(flawed)), (clean, flawed)):
        if found := hunks(flaw, a, b):
            return a, b, found
    return clean, flawed, []


def change_for(flaw: dict, clean: str, flawed: str, others: list[dict] = ()) -> str:
    """This flaw's edits, Before and After; empty if none carry its anchors. Other flaws whose own
    edits overlap these are named by kind, since a judge otherwise credits points about them to this one."""
    a, b, mine = located(flaw, clean, flawed)
    if not mine:
        return ""
    x, y = a.splitlines(), b.splitlines()
    shown = "\n\n".join(f"Before:\n<<<\n{chr(10).join(x[i1:i2]) or '(nothing)'}\n>>>\nAfter:\n<<<\n"
                         f"{chr(10).join(y[j1:j2]) or '(removed)'}\n>>>" for i1, i2, j1, j2 in mine)
    near = set()
    for o in others:
        if o["id"] == flaw["id"]:
            continue
        oa, _, theirs = located(o, clean, flawed)
        if oa == a and set(theirs) & set(mine):
            near.add(KINDS.get(o["kind"], o["kind"]))
    if near:
        shown += ("\n\nOther problems were planted in this same passage; points about them don't count here, "
                  "even when they quote it: " + "; ".join(sorted(near)) + ".")
    return shown


def about(flaw: dict) -> str:
    # A kind and a passage holding several edits don't say which problem is meant; the key's anchor
    # words do. They describe the problem; a point needn't use them.
    words = [x for x in flaw.get("anchors", []) if x.strip()]
    return f"It concerns: {', '.join(words)} (what the problem is about; a point needn't use these words)." if words else ""


def schema(k: int) -> dict:
    item = {"type": "object", "additionalProperties": False, "required": ["problem", "raised", "points", "why"],
            "properties": {"problem": {"type": "integer"}, "raised": {"type": "boolean"},
                           "points": {"type": "array", "items": {"type": "integer"}, "maxItems": 6},
                           "why": {"type": "string", "maxLength": 300}}}
    return {"type": "object", "additionalProperties": False, "required": ["answers"],
            "properties": {"answers": {"type": "array", "items": item, "minItems": k, "maxItems": k}}}


def messages(work: str, pts: str, problems: list[tuple[dict, str]], clean: bool) -> list[dict]:
    head = ("You check whether a review panel raised specific problems in a document. You get the document the "
            "panel read, every point the panel made (numbered), and then the problems to look for, each on its own."
            f"\n\n## The document the panel read\n<<<\n{work}\n>>>\n\n## Every point the panel made\n{pts}\n\n")
    if clean:
        body = ("## The problems to look for\nEach was planted in a different, flawed version of this document by "
                "the change shown, and is NOT in the document above.\n\n")
    else:
        body = "## The problems to look for\nEach was planted in this document by the change shown.\n\n"
    for i, (flaw, change) in enumerate(problems, 1):
        body += (f"### Problem {i}\nKind: {KINDS.get(flaw['kind'], flaw['kind'])}.\n{about(flaw)}\n"
                 f"{change or '(the changed passage could not be located; judge from the kind alone and say so)'}\n\n")
    if clean:
        tail = ("## Your answer\nFor each problem, separately: does any numbered point claim this specific problem "
                "is present in the document above, in any words? It counts only if the point says the document has "
                "this problem at this spot. A general remark about the same section, or a different problem near "
                "it, does not count. One answer per problem, in order: its number, whether a point claims it, the "
                "numbers of those points (empty if none) and one sentence why.")
    else:
        tail = ("## Your answer\nFor each problem, separately: did any numbered point raise this specific problem, "
                "in any words? It counts only if the point is about this change and what makes it a problem, so "
                "that a reader following the point would find it. A general remark about the same section, or a "
                "different problem near it, does not count. One answer per problem, in order: its number, whether "
                "it was raised, the numbers of the points that raise it (empty if none) and one sentence why.")
    return [{"role": "user", "content": head + body + tail}]


def tasks(cards_dir: Path, recruit_dir: Path | None) -> list[dict]:
    """(arm, run, flaw, side) for every planted flaw on every flawed run and every fixed flaw on every
    clean run: both ways, so a wrong v1 hit can be taken back and a false alarm v1 missed is seen."""
    out = []
    for arm, folder in (("a", cards_dir), ("b", recruit_dir)):
        if folder is None:
            continue
        for runs in summarize(folder)["scores"].values():
            for r in runs:
                if r["version"] in ("flawed", "clean"):
                    out += [{"arm": arm, "run": r["run"], "flaw": f, "side": r["version"]} for f in r["flaws"]]
    return out


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cards", type=Path)
    ap.add_argument("recruiter", type=Path, nargs="?",
                    help="left out with --check, which labels one eval to check the judges against hand labels")
    ap.add_argument("--check", type=Path, help="label only CARDS, into this folder")
    ap.add_argument("--server", default=DEFAULT_SERVER)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    if (args.recruiter is None) == (args.check is None):
        ap.error("give RECRUITER, or --check DIR to label CARDS alone")
    if args.check:
        args.recruiter = None
        args.check.mkdir(parents=True, exist_ok=True)
    folders = {"a": args.cards, "b": args.recruiter}
    keys = keys_for(args.cards)
    async with Server(args.server) as server:
        settings = await server.connect()
        model = settings.get("model_path", "").rsplit("/", 1)[-1]
        if model not in THINK:
            raise SystemExit(f"{model} isn't one of the judges: {', '.join(THINK)}")
        server_id = {"model_path": settings.get("model_path"), "build": settings.get("build"),
                     "slots": settings.get("slots"), "ctx_per_slot": settings.get("ctx_per_slot"),
                     "argv": (settings.get("launch") or {}).get("argv")}
        argv = server_id["argv"] or []
        # The server takes a flag's last value, so that is the one checked; -rea is --reasoning's alias.
        argv = ["--reasoning" if a == "-rea" else a for a in argv]
        last = dict(zip(argv, argv[1:]))
        pinned = {x[0] for x in LAUNCH[model]}
        if other := [a for a in argv if a not in pinned and (a.startswith("--reasoning") or a.startswith("--chat-template")
                                                             or a in ("--think-budget", "--no-jinja"))]:
            raise SystemExit(f"{model} is served with {', '.join(other)}, which change how it reasons")
        if missing := [" ".join(x) for x in LAUNCH[model] if last.get(x[0]) != x[1]]:
            raise SystemExit(f"{model} must be served with {'; '.join(missing)}")
        cache = (args.check or args.recruiter) / f"judge-{model}.jsonl"
        code = code_record()
        if cache.exists():
            old = jsonl(cache)
            for field, now in (("script", SELF_HASH), ("code", code), ("server", server_id)):
                if any(r.get(field) != now for r in old):
                    raise SystemExit(f"{cache} holds labels made with another {field}; move it aside and label "
                                     "again, since a resume would mix the two")
        done = set()
        if cache.exists():
            done = {(r["arm"], r["run"], r["flaw"]) for r in jsonl(cache)}
        groups: dict = {}
        for t in tasks(args.cards, args.recruiter):
            if (t["arm"], t["run"], t["flaw"]) not in done:
                groups.setdefault((t["arm"], t["run"]), []).append(t)
        if args.limit:
            groups = dict(list(groups.items())[:args.limit])
        print(f"{model}: {len(done)} labelled before, {sum(map(len, groups.values()))} to label in "
              f"{len(groups)} calls", flush=True)
        gate = asyncio.Semaphore(settings["slots"])
        counts = {"calls": 0, "labelled": 0, "failed": 0, "no_change": 0}

        async def one(ts: list[dict]) -> None:
            arm, name = ts[0]["arm"], ts[0]["run"]
            run = load_run(folders[arm] / name)
            fixture = name.rsplit("-", 2)[0]
            # From the cards arm, which has every run: a refused recruiter run has no input saved.
            clean_text = args.cards / f"{fixture}-clean-{name.rsplit('-', 1)[1]}" / "input.md"
            flawed_text = args.cards / f"{fixture}-flawed-{name.rsplit('-', 1)[1]}" / "input.md"
            if not (clean_text.exists() and flawed_text.exists()):
                counts["failed"] += len(ts)
                print(f"{name}: the clean or flawed run's input is missing; skipped", flush=True)
                return
            key = {f["id"]: f for f in load_key(fixture, keys)["flawed"]}
            problems = [(key[t["flaw"]], change_for(key[t["flaw"]], clean_text.read_text(), flawed_text.read_text(),
                                                    list(key.values())))
                        for t in ts]
            pts, n = points_text(run)
            async with gate:
                try:
                    r = await server.chat(messages(run["work"], pts, problems, ts[0]["side"] == "clean"),
                                          schema=schema(len(ts)), temperature=0.0, seed=1,
                                          max_tokens=180 * len(ts) + THINK[model])
                    got = r["content"]["answers"]
                    # The schema fixes the reply's length; a model that misnumbers its answers still
                    # gives them in order, and the same prompt at temperature 0 would misnumber again.
                    answers = ({a["problem"]: a for a in got} if sorted(a["problem"] for a in got) == list(range(1, len(ts) + 1))
                               else dict(enumerate(got, 1)))
                except Exception as e:  # noqa: BLE001 - one failed call is reported and rerun later
                    counts["failed"] += len(ts)
                    print(f"{name}: failed: {type(e).__name__}: {str(e)[:160]}", flush=True)
                    return
            rows = []
            for i, (t, (flaw, change)) in enumerate(zip(ts, problems), 1):
                a = answers.get(i)
                if a is None:
                    counts["failed"] += 1
                    continue
                rows.append({**t, "raised": bool(a["raised"]), "points": [p for p in a["points"] if 1 <= p <= n],
                             "why": a["why"], "change_found": bool(change), "model": model,
                             "script": SELF_HASH, "server": server_id, "code": code, "think": THINK[model],
                             "key": key_hash(fixture, keys), "inputs": inputs_hash(run, pts),
                             "seed": r.get("seed"), "tries": len(r.get("attempts", []))})
                counts["no_change"] += not change
            if rows:
                with cache.open("a") as fh:
                    fh.writelines(json.dumps(row) + "\n" for row in rows)
            counts["calls"] += 1
            counts["labelled"] += len(rows)

        await asyncio.gather(*(one(ts) for ts in groups.values()))
    # Each attempt is kept, so leaving an item to v1 can require that the judge really was rerun.
    with (cache.parent / "judging-attempts.jsonl").open("a") as fh:
        fh.write(json.dumps({"model": model, "script": SELF_HASH, "at": datetime.now().astimezone().isoformat(),
                             "to_label": sum(map(len, groups.values())), "limit": args.limit, "labelled": counts["labelled"],
                             "failed": counts["failed"]}) + "\n")
    print(f"{model}: calls {counts['calls']}, labelled {counts['labelled']}, failed {counts['failed']}, "
          f"change not located {counts['no_change']}")


if __name__ == "__main__":
    asyncio.run(main())
