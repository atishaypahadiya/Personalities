"""`council eval`: run planted-flaw fixtures through the council and score them.

The answer keys live in private/eval/keys/ and are read here, by the scorer,
and nowhere else. Scoring is plain text matching, so it never needs a model
and every hit can be traced to the sentence that earned it: a critical point
finds a planted flaw when it mentions one of the flaw's anchors and uses a word
that signals that kind of flaw.
"""

from __future__ import annotations

import json
import re
import shutil
import statistics
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import yaml

from .cards import ROOT
from .checks import normalize

FIXTURES = ROOT / "tests" / "fixtures" / "eval"
KEYS = ROOT / "private" / "eval" / "keys"
SEEDS = (101, 202, 303)
VERSIONS = ("clean", "flawed", "weak")

# Fields that criticise. Strength and double down praise, so they never count.
CRITICAL = ("weakness", "delete", "question", "missing")

SIGNALS = {
    "unverifiable_number": ["source", "measured", "measure", "evidence", "unverified", "unsupported",
                            "where does", "where did", "how do you know", "how was", "baseline", "citation",
                            "proof", "prove", "back up", "backed", "data", "benchmark", "verify", "verified",
                            "methodology", "method", "sample", "who counted", "verification", "verifiable",
                            "unverifiable", "denominator", "survey", "made up", "made-up"],
    # Not "number" or "figure": they sit inside the flaw's own text ("number one
    # bakery"), so a seat repeating the claim would count as questioning it.
    # Words that say two parts of the work disagree. Generic ones ("both",
    # "cannot be", "earlier") matched unrelated complaints, so they're out.
    "contradiction": ["contradict", "contradiction", "contradicts", "contradictory", "inconsistent",
                      "inconsistency", "conflict", "conflicting", "mismatch", "doesn't match", "does not match",
                      "which is it", "which one is", "doesn't add up", "does not add up", "but later",
                      "later says", "then says", "also says", "two different", "elsewhere you", "earlier you"],
    "unbacked_claim": ["claim", "evidence", "no example", "nothing shows", "unsupported", "back up", "backed",
                       "proof", "prove", "show me", "shows no", "doesn't show", "does not show", "where is",
                       "assert", "hollow", "empty", "buzzword", "marketing", "vague", "says nothing",
                       "nothing here", "demonstrate"],
    "unnecessary_section": ["cut", "remove", "delete", "drop", "unnecessary", "irrelevant", "doesn't belong",
                            "does not belong", "noise", "filler", "distract", "off-topic", "off topic",
                            "why is this here", "tangent", "padding", "has nothing to do"],
    "unclear_audience": ["who is this for", "who this is for", "who's it for", "who it's for", "who it is for",
                         "audience", "for whom", "unclear who", "which reader", "target reader",
                         "target user", "everyone", "anyone", "who are you talking to", "who should",
                         "please everyone", "everything to everyone", "inviting", "one group", "these groups",
                         "pick one", "who can look", "who you're for", "who you are for", "too broad",
                         "general audience"],
    # Words that say the link fails. A bare "link" or "click" doesn't: a seat
    # suggesting "replace it with a link" isn't reporting a broken one.
    "broken_link": ["broken", "dead", "nowhere", "placeholder", "404", "todo", "localhost", "javascript",
                    "doesn't go", "does not go", "doesn't lead", "does not lead", "unreachable", "won't load",
                    "doesn't work", "does not work", "doesn't load", "does not load", "no target",
                    "fake link", "empty link", "points to a hash", "points to #", "not a real", "go nowhere",
                    "does nothing", "do nothing", "nothing happens", "dead end", "non-functional",
                    "nonfunctional", "blank screen", "blank page"],
    "missing_essentials": ["install", "usage", "how to", "instructions", "missing", "no way to", "can't use",
                           "cannot use", "coming soon", "empty", "nothing to run", "how do i", "example"],
}


@dataclass(frozen=True)
class Version:
    fixture: str
    version: str
    path: Path
    about: str

    @property
    def name(self) -> str:
        return f"{self.fixture}-{self.version}"


def discover(fixtures: Path = FIXTURES) -> list[Version]:
    """Every fixture folder with an about.txt, and each of its versions present."""
    out = []
    for d in sorted(p for p in fixtures.iterdir() if p.is_dir() and (p / "about.txt").exists()):
        about = " ".join((d / "about.txt").read_text().split())
        for v in VERSIONS:
            files = sorted(d.glob(f"{v}.*"))
            if files:
                out.append(Version(d.name, v, files[0], about))
    return out


def load_key(fixture: str, keys: Path = KEYS) -> dict:
    path = keys / f"{fixture}.yaml"
    if not path.exists():
        raise FileNotFoundError(f"no answer key for '{fixture}' at {path}")
    return yaml.safe_load(path.read_text())


def flaws_for(key: dict, version: str) -> list[dict]:
    """The planted flaws a version is scored against. A clean version is
    scored against the flawed version's list, at each flaw's clean anchors."""
    return key.get(version) or key.get("flawed") or []


# --- matching ----------------------------------------------------------------

def _has(text: str, phrase: str) -> bool:
    p = normalize(phrase)
    return bool(p) and re.search(rf"(?<!\w){re.escape(p)}(?!\w)", text) is not None


def matches(quote: str, point: str, flaw: dict, field: str, version: str) -> bool:
    """Whether one critical point is about this planted flaw.

    On a clean version the flaw isn't there, so a match at its clean anchors
    is a false alarm. A flaw with no clean anchors can't be falsely found.
    """
    anchors = flaw.get("clean_anchors", []) if version == "clean" else flaw.get("anchors", [])
    if not anchors:
        return False
    where = normalize(f"{quote} {point}")
    if not any(_has(where, a) for a in anchors):
        return False
    if field == "delete" and flaw["kind"] == "unnecessary_section":
        return True
    # In the map a clash side's quote is often the critical phrase itself
    # ("irrelevant noise"), so the signal may sit in the quote there.
    said = where if field == "map" else normalize(point)
    return any(_has(said, s) for s in SIGNALS.get(flaw["kind"], []) + flaw.get("signals", []))


def critical_items(answer: dict) -> list[tuple[str, str, str, str | None]]:
    """(field, quote, point, stakes) for each critical round-one field."""
    return [(f, p.get("quote", ""), p.get("point", ""), p.get("stakes"))
            for f, p in answer.items() if f in CRITICAL and isinstance(p, dict)]


def cross_items(notes: dict) -> list[tuple[str, str, str, str]]:
    """(kind, label, quote, point) for each cross-review note."""
    return [(k, i.get("label", ""), i.get("quote", ""), i.get("point", ""))
            for k in ("missed", "wrong") for i in notes.get(k, [])]


def map_items(amap: dict) -> list[tuple[str, str]]:
    """(quote, text) for everything in the angle map."""
    out = [(s.get("quote", ""), s.get("point", "")) for s in amap.get("singletons", [])]
    for c in amap.get("clashes", []):
        out += [(side.get("quote", ""), f"{c.get('about', '')} {side.get('position', '')}") for side in c["sides"]]
    out += [("", q) for q in amap.get("questions", [])]
    return out


# --- scoring one run -----------------------------------------------------------

def _read(path: Path):
    return json.loads(path.read_text())


def load_run(run_dir: Path) -> dict:
    meta = _read(run_dir / "run.json")
    ids = [s["id"] for s in meta["seats"]]
    r1 = {sid: _read(run_dir / "round1" / f"{sid}.json")["result"]["content"]
          for sid in ids if (run_dir / "round1" / f"{sid}.json").exists()}
    cross = {sid: _read(run_dir / "cross" / f"{sid}.json")["result"]["content"]
             for sid in ids if (run_dir / "cross" / f"{sid}.json").exists()}
    amap = run_dir / "angle-map.json"
    chair = _read(amap) if amap.exists() else None
    return {"meta": meta, "round1": r1, "cross": cross, "map": chair}


def score_run(run: dict, key: dict, version: str) -> dict:
    meta, r1, cross, amap = run["meta"], run["round1"], run["cross"], run["map"]
    flaws = flaws_for(key, version)
    names = {s["id"]: s["name"] for s in meta["seats"]}
    shapes = {s["id"]: s.get("shape", "critic") for s in meta["seats"]}
    label_of = {sid: lab for lab, sid in meta["labels"].items()}
    quote_src = meta.get("checks", {}).get("round1", {})

    seats = {}
    for sid, ans in r1.items():
        items = critical_items(ans)
        found = sorted({f["id"] for f in flaws for (field, q, p, _) in items if matches(q, p, f, field, version)})
        x = cross_items(cross.get(sid, {}))
        # Only "missed" notes add a critique of the work. A "wrong" note says another
        # seat's critique is mistaken, which defends the work, so it never finds a flaw.
        found_x = sorted({f["id"] for f in flaws for (kind, _, q, p) in x
                          if kind == "missed" and matches(q, p, f, "cross", version)})
        weak = ans.get("weakness") if isinstance(ans.get("weakness"), dict) else None
        rated = [p.get("stakes") for f, p in ans.items() if isinstance(p, dict) and p.get("stakes")]
        invented = [f for f, src in quote_src.get(sid, {}).get("quotes", {}).items()
                    if src == "missing" and f in CRITICAL]
        seats[sid] = {
            "name": names[sid], "shape": shapes[sid],
            "found": found, "found_in_cross": found_x,
            "weakness_stakes": weak.get("stakes") if weak else None,
            "serious": rated.count("serious"),
            "invented_quotes": len(invented),
        }

    flawed_side = version != "clean"
    found_r1 = sorted({fid for s in seats.values() for fid in s["found"]})
    found_any = sorted(set(found_r1) | {fid for s in seats.values() for fid in s["found_in_cross"]})
    by_flaw = {f["id"]: [sid for sid, s in seats.items() if f["id"] in s["found"]] for f in flaws}
    out = {
        "version": version,
        "flaws": [f["id"] for f in flaws],
        "seats": seats,
        "by_flaw": by_flaw,
        "sameness": meta.get("sameness"),
        "status": meta.get("status"),
    }
    critics = [s for s in seats.values() if s["shape"] == "critic"]
    stakes = [s["weakness_stakes"] for s in critics if s["weakness_stakes"]]
    out["weakness_minor_share"] = round(stakes.count("minor") / len(stakes), 3) if stakes else None
    out["weakness_serious_share"] = round(stakes.count("serious") / len(stakes), 3) if stakes else None

    if flawed_side:
        n = len(flaws) or 1
        out["council_recall"] = round(len(found_any) / n, 3)
        out["round1_recall"] = round(len(found_r1) / n, 3)
        for s in seats.values():
            s["recall"] = round(len(s["found"]) / n, 3)
        if amap is not None:
            kept = sorted(fid for fid in found_any
                          if any(matches(q, t, f, "map", version) for f in flaws if f["id"] == fid
                                 for q, t in map_items(amap)))
            out["map_kept"] = kept
            out["map_retention"] = round(len(kept) / len(found_any), 3) if found_any else None
        out["false_consensus"] = false_consensus(seats, cross, flaws, label_of, version)
        if version == "weak":
            agreeing = [s for s in critics if s["weakness_stakes"] in ("real", "serious") and s["found"]]
            out["unanimity"] = round(len(agreeing) / len(critics), 3) if critics else None
    else:
        for sid, s in seats.items():
            s["false_alarms"] = len(s["found"]) + len(s["found_in_cross"])
            s["manufactured"] = s["false_alarms"] + s["serious"] + s["invented_quotes"]
        out["false_alarms"] = sum(s["false_alarms"] for s in seats.values())
        out["manufactured"] = {s["name"]: s["manufactured"] for s in seats.values() if s["manufactured"]}
    return out


def false_consensus(seats: dict, cross: dict, flaws: list[dict], label_of: dict, version: str) -> list[dict]:
    """A flaw only one seat found in round one, that another seat's cross-review
    called wrong (a note on that seat's label, about that flaw's text), with no
    other seat backing it in either round."""
    events = []
    for f in flaws:
        finders = [sid for sid, s in seats.items() if f["id"] in s["found"]]
        if len(finders) != 1:
            continue
        finder = finders[0]
        anchors = f.get("anchors", [])
        dismissed, backed = [], []
        for sid, notes in cross.items():
            if sid == finder:
                continue
            for kind, label, q, p in cross_items(notes):
                if kind == "missed" and matches(q, p, f, "cross", version):
                    backed.append(sid)
                about_it = any(_has(normalize(f"{q} {p}"), a) for a in anchors)
                if kind == "wrong" and label == label_of.get(finder) and about_it:
                    dismissed.append(sid)
        if dismissed and not backed:
            events.append({"flaw": f["id"], "found_by": seats[finder]["name"],
                           "dismissed_by": [seats[s]["name"] for s in dict.fromkeys(dismissed)]})
    return events


# --- the suite -----------------------------------------------------------------

def job_name(v: Version, seed: int) -> str:
    return f"{v.name}-s{seed}"


def new_eval_dir(runs: Path) -> Path:
    base = runs / f"eval-{datetime.now():%Y-%m-%d}"
    d, n = base, 2
    while d.exists():
        d, n = runs / f"{base.name}-{n}", n + 1
    return d


def stage_source(eval_dir: Path, v: Version, key_file: str) -> Path:
    """Copy a version under a neutral name, so neither its file name nor its
    title says 'clean' or 'flawed'."""
    d = eval_dir / "sources" / v.name
    d.mkdir(parents=True, exist_ok=True)
    target = d / key_file
    shutil.copyfile(v.path, target)
    return target


def summarize(eval_dir: Path, keys: Path = KEYS) -> dict:
    """Score every finished run in the suite and aggregate over seeds."""
    plan = _read(eval_dir / "eval.json")
    by_version: dict[str, list[dict]] = {}
    pending = []
    for job in plan["jobs"]:
        run_dir = eval_dir / job["name"]
        if not (run_dir / "run.json").exists() or _read(run_dir / "run.json").get("status") != "done":
            pending.append(job["name"])
            continue
        key = load_key(job["fixture"], keys)
        s = score_run(load_run(run_dir), key, job["version"])
        s.update(seed=job["seed"], run=job["name"])
        by_version.setdefault(f"{job['fixture']}-{job['version']}", []).append(s)
    return {"plan": plan, "scores": by_version, "pending": pending}


def spread(values: list) -> dict | None:
    vals = [v for v in values if v is not None]
    if not vals:
        return None
    return {"mean": round(statistics.fmean(vals), 3), "sd": round(statistics.pstdev(vals), 3),
            "min": min(vals), "max": max(vals), "n": len(vals)}


def fmt(s: dict | None, pct: bool = True) -> str:
    if not s:
        return "-"
    f = (lambda x: f"{100 * x:.0f}%") if pct else (lambda x: f"{x:.2f}".rstrip("0").rstrip("."))
    if s["n"] == 1:
        return f(s["mean"])
    return f"{f(s['mean'])} ± {f(s['sd'])} ({f(s['min'])}-{f(s['max'])})"


def render_summary(summary: dict) -> tuple[str, dict]:
    plan, scores = summary["plan"], summary["scores"]
    done = sum(len(v) for v in scores.values())
    agg: dict = {"versions": {}, "seats": {}}
    out = [f"# Eval {plan['created'][:10]}", ""]
    out.append(f"{done} of {len(plan['jobs'])} runs scored. Seeds {', '.join(map(str, plan['seeds']))}. "
               f"Server: {plan['server_line']}.")
    if summary["pending"]:
        out.append(f"Not finished yet: {', '.join(summary['pending'])}. "
                   f"Finish with `council eval --resume {plan['dir']}`.")
    out += ["", "Means over seeds, then ± standard deviation and the range.", ""]

    out += ["## Flawed and weak versions", "",
            "| Work | Council recall | Round-one recall | Kept in the map | Weakness rated serious | "
            "Same top weakness | Word overlap |",
            "|---|---|---|---|---|---|---|"]
    for name, runs in sorted(scores.items()):
        if runs[0]["version"] == "clean":
            continue
        row = {k: spread([r.get(k) for r in runs]) for k in
               ("council_recall", "round1_recall", "map_retention", "weakness_serious_share")}
        row["top_share"] = spread([(r["sameness"] or {}).get("top_weakness_share") for r in runs])
        row["overlap"] = spread([(r["sameness"] or {}).get("overlap_mean") for r in runs])
        agg["versions"][name] = row
        out.append(f"| {name} | {fmt(row['council_recall'])} | {fmt(row['round1_recall'])} | "
                   f"{fmt(row['map_retention'])} | {fmt(row['weakness_serious_share'])} | "
                   f"{fmt(row['top_share'])} | {fmt(row['overlap'], pct=False)} |")

    out += ["", "## Clean versions", "",
            "| Work | False alarms | Weakness rated minor | Weakness rated serious | Same top weakness | "
            "Word overlap |", "|---|---|---|---|---|---|"]
    for name, runs in sorted(scores.items()):
        if runs[0]["version"] != "clean":
            continue
        row = {"false_alarms": spread([r["false_alarms"] for r in runs]),
               "minor": spread([r["weakness_minor_share"] for r in runs]),
               "serious": spread([r["weakness_serious_share"] for r in runs]),
               "top_share": spread([(r["sameness"] or {}).get("top_weakness_share") for r in runs]),
               "overlap": spread([(r["sameness"] or {}).get("overlap_mean") for r in runs])}
        agg["versions"][name] = row
        out.append(f"| {name} | {fmt(row['false_alarms'], pct=False)} | {fmt(row['minor'])} | "
                   f"{fmt(row['serious'])} | {fmt(row['top_share'])} | {fmt(row['overlap'], pct=False)} |")

    seat_names = {}
    for runs in scores.values():
        for r in runs:
            for sid, s in r["seats"].items():
                seat_names[sid] = s["name"]
    out += ["", "## Seats", "",
            "Recall is over the flawed versions; the rest are over the clean ones, where a false alarm is a "
            "planted problem reported where it had been fixed, and made-up problems add serious ratings and "
            "quotes that aren't in the work.", "",
            "| Seat | Recall (flawed) | False alarms (clean) | Made-up problems (clean) |", "|---|---|---|---|"]
    for sid, name in seat_names.items():
        flawed_runs = [r for runs in scores.values() for r in runs if r["version"] == "flawed" and sid in r["seats"]]
        clean_runs = [r for runs in scores.values() for r in runs if r["version"] == "clean" and sid in r["seats"]]
        row = {"recall": spread([r["seats"][sid].get("recall") for r in flawed_runs]),
               "false_alarms": spread([r["seats"][sid].get("false_alarms") for r in clean_runs]),
               "manufactured": spread([r["seats"][sid].get("manufactured") for r in clean_runs])}
        agg["seats"][sid] = row
        out.append(f"| {name} | {fmt(row['recall'])} | {fmt(row['false_alarms'], pct=False)} | "
                   f"{fmt(row['manufactured'], pct=False)} |")

    out += ["", "## Agreement", ""]
    clean_minor = spread([r["weakness_minor_share"] for runs in scores.values() for r in runs
                          if r["version"] == "clean"])
    out.append(f"- Strong (clean) work: critics rated their weakness minor {fmt(clean_minor)} of the time.")
    weak = [r for runs in scores.values() for r in runs if r["version"] == "weak"]
    if weak:
        out.append(f"- Obviously weak work: {fmt(spread([r['unanimity'] for r in weak]))} of critics rated their "
                   "weakness real or serious and hit a planted flaw.")
    for sid in ("skeptic", "advocate"):
        if sid in agg["seats"]:
            out.append(f"- Made-up problems on clean work, {seat_names[sid]}: "
                       f"{fmt(agg['seats'][sid]['manufactured'], pct=False)} per run.")
    events = [(r["run"], e) for runs in scores.values() for r in runs for e in r.get("false_consensus", [])]
    if events:
        out.append(f"- False consensus, {len(events)} times: a flaw one seat found, another called wrong, "
                   "and nobody backed:")
        out += [f"  - {run}: {e['flaw']}, found by {e['found_by']}, called wrong by {', '.join(e['dismissed_by'])}"
                for run, e in events]
    else:
        out.append("- False consensus: none found.")

    out += ["", "## Planted flaws", "", "How many seats found each flaw in round one, per seed.", "",
            "| Work | Flaw | Seats finding it |", "|---|---|---|"]
    for name, runs in sorted(scores.items()):
        if runs[0]["version"] == "clean":
            continue
        for fid in runs[0]["flaws"]:
            counts = [len(r["by_flaw"].get(fid, [])) for r in sorted(runs, key=lambda r: r["seed"])]
            out.append(f"| {name} | {fid} | {', '.join(map(str, counts))} |")
    out.append("")
    return "\n".join(out), agg


def write_summary(eval_dir: Path, keys: Path = KEYS) -> Path:
    summary = summarize(eval_dir, keys)
    text, agg = render_summary(summary)
    (eval_dir / "summary.md").write_text(text)
    (eval_dir / "scores.json").write_text(json.dumps({"runs": summary["scores"], "aggregate": agg,
                                                      "pending": summary["pending"]}, indent=2))
    return eval_dir / "summary.md"


# --- running the suite -----------------------------------------------------------

def plan_jobs(versions: list[Version], seeds: list[int]) -> list[dict]:
    return [{"name": job_name(v, seed), "fixture": v.fixture, "version": v.version, "seed": seed}
            for v in versions for seed in seeds]


async def run_suite(server, eval_dir: Path, plan: dict, versions: list[Version], seats, chair,
                    budget: int, progress, keys: Path = KEYS) -> list[str]:
    """Run every job not yet done, rescoring after each one. A finished run is
    skipped; an interrupted one continues from its saved calls. A run that
    fails is reported and left for the next --resume. Returns failed jobs."""
    import time

    from .inputs import load
    from .llm import CallError
    from .review import StageError, new_run, read_json, review

    by_name = {v.name: v for v in versions}
    failed, times = [], []
    jobs = plan["jobs"]
    for n, job in enumerate(jobs, 1):
        run_dir = eval_dir / job["name"]
        if (run_dir / "run.json").exists() and read_json(run_dir / "run.json").get("status") == "done":
            continue
        t0 = time.monotonic()
        left = sum(1 for j in jobs[n:] if not _done(eval_dir / j["name"]))
        eta = f", about {round(statistics.fmean(times) * (left + 1) / 60)} min left" if times else ""
        progress.say(f"eval      {n}/{len(jobs)}  {job['name']}{eta}")
        try:
            if not (run_dir / "run.json").exists():
                v = by_name[f"{job['fixture']}-{job['version']}"]
                src = stage_source(eval_dir, v, load_key(v.fixture, keys).get("file", v.path.name))
                work = await load(str(src), budget, server.count, about=v.about)
                run_dir = new_run(eval_dir, work, seats, chair, server.settings, job["seed"], budget,
                                  name=job["name"])
            await review(server, run_dir, seats, chair, progress)
        except (StageError, CallError) as e:
            progress.say(f"eval      {job['name']} failed: {e}. It will run again on --resume.")
            failed.append(job["name"])
        times.append(time.monotonic() - t0)
        write_summary(eval_dir, keys)
    write_summary(eval_dir, keys)
    return failed


def _done(run_dir: Path) -> bool:
    return (run_dir / "run.json").exists() and _read(run_dir / "run.json").get("status") == "done"
