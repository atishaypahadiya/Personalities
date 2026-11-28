"""How alike the seats' round-one answers are. Written to every run, so a run on
mixed models (phase 4) can be compared with one model playing every seat.

Plain word overlap, not embeddings: cheap, deterministic, and easy to check by
reading the two answers it says are closest.
"""

from __future__ import annotations

from itertools import combinations

from .checks import normalize

STOP = set("""
a about above after again against all also am an and any are as at be because been before being below
between both but by can cannot could did do does doing down during each even every few for from further
had has have having he her here hers him his how i if in into is it its itself just like make makes may
me might more most much must my no nor not now of off on once one only or other our out over own really
same she should so some such than that the their them then there these they this those through to too
under until up very was way we were what when where which while who whom why will with without would
you your yours work author page plan point seat thing things it's don't doesn't isn't
""".split())

SAME_TARGET = 0.35  # word overlap at which two weaknesses are about the same thing
CLOSE_PAIR = 0.15  # measured maxima on real runs: 0.09-0.13


def words(text: str) -> set[str]:
    return {w for w in normalize(text).split() if len(w) >= 4 and w not in STOP}


def jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def same_target(a: dict, b: dict) -> bool:
    """Two weaknesses are about the same thing when one's quote contains the
    other's (at least three words), or their words overlap enough."""
    qa, qb = normalize(a.get("quote", "")), normalize(b.get("quote", ""))
    if min(len(qa.split()), len(qb.split())) >= 3 and (qa in qb or qb in qa):
        return True
    return jaccard(words(f"{a.get('quote', '')} {a.get('point', '')}"),
                   words(f"{b.get('quote', '')} {b.get('point', '')}")) >= SAME_TARGET


def clusters(items: dict[str, dict]) -> list[list[str]]:
    """Group seats whose items are about the same target (transitively)."""
    ids = list(items)
    parent = {i: i for i in ids}

    def find(i: str) -> str:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for a, b in combinations(ids, 2):
        if same_target(items[a], items[b]):
            parent[find(a)] = find(b)
    groups: dict[str, list[str]] = {}
    for i in ids:
        groups.setdefault(find(i), []).append(i)
    return sorted(groups.values(), key=lambda g: (-len(g), g))


def sameness(answers: dict[str, dict]) -> dict:
    """answers: seat id -> round-one answer ({field: {quote, point, ...}})."""
    weak = {sid: a["weakness"] for sid, a in answers.items() if isinstance(a.get("weakness"), dict)}
    groups = clusters(weak) if weak else []
    top = groups[0] if groups else []
    bags = {sid: words(" ".join(p.get("point", "") for p in a.values() if isinstance(p, dict)))
            for sid, a in answers.items()}
    pairs = [((a, b), jaccard(bags[a], bags[b])) for a, b in combinations(sorted(bags), 2)]
    closest = max(pairs, key=lambda p: p[1]) if pairs else ((None, None), 0.0)
    return {
        "weakness_seats": len(weak),
        "weakness_targets": len(groups),
        "top_weakness_seats": top,
        "top_weakness_share": round(len(top) / len(weak), 3) if weak else 0.0,
        "overlap_mean": round(sum(v for _, v in pairs) / len(pairs), 3) if pairs else 0.0,
        "overlap_max": {"pair": list(closest[0]), "value": round(closest[1], 3)},
        "close_pairs": sum(1 for _, v in pairs if v >= CLOSE_PAIR),
        "thresholds": {"same_target": SAME_TARGET, "close_pair": CLOSE_PAIR},
    }
