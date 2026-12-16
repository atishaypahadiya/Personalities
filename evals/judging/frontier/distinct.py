"""Span-level distinctness, as the frontier-prompt rules define it. Pure functions, stdlib only."""
from __future__ import annotations

import random
import statistics
from itertools import combinations

QUOTE_WORDS = 15
# Straight, curly, low-9, reversed, prime and angle quotes, and the backtick and acute accent used as quotes.
QUOTE_MARKS = frozenset("'\"`´‘’‚‛“”„‟′″«»‹›")
REPS = 10_000


def fold(text: str) -> tuple[str, list[int]]:
    """Text with quote marks removed, whitespace runs made one space and case folded, and for each
    folded character the index of the original character it came from."""
    chars: list[str] = []
    where: list[int] = []
    space = False
    for i, ch in enumerate(text):
        if ch in QUOTE_MARKS:
            continue
        if ch.isspace():
            if not space:
                chars.append(" ")
                where.append(i)
            space = True
            continue
        space = False
        for c in ch.casefold():
            chars.append(c)
            where.append(i)
    return "".join(chars), where


def quote_key(quote: str) -> str:
    """The quote cut to its first fifteen words, folded, without the spaces at its ends."""
    return fold(" ".join(quote.split()[:QUOTE_WORDS]))[0].strip()


def span(quote: str, folded: str, where: list[int]) -> tuple[int, int] | None:
    """The input's character range [start, end) of the quote's first occurrence, or None."""
    q = quote_key(quote)
    if not q:
        return None
    at = folded.find(q)
    if at < 0:
        return None
    return where[at], where[at + len(q) - 1] + 1


def overlap(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def run_scores(points: dict[str, list[str]], text: str) -> dict:
    """One run: points maps each seat to the quotes of all its round-one parts.

    lone_share: of the run's span-naming points, the share whose span overlaps no other seat's span;
    None (and the run left out) when no point names a span.
    pairwise: for each pair of seats, the points of either seat whose span overlaps a span of the
    other, over both seats' span-naming points; then the mean over pairs, leaving out pairs where
    neither seat names a span; None when every pair is left out."""
    folded, where = fold(text)
    spans = {sid: [s for s in (span(q, folded, where) for q in qs) if s is not None] for sid, qs in points.items()}
    n_points = sum(len(qs) for qs in points.values())
    n_span = sum(len(v) for v in spans.values())
    lone = None
    if n_span:
        alone = sum(1 for sid, ss in spans.items() for s in ss
                    if not any(overlap(s, o) for other, os_ in spans.items() if other != sid for o in os_))
        lone = alone / n_span
    pair_vals = []
    for a, b in combinations(sorted(spans), 2):
        sa, sb = spans[a], spans[b]
        if not sa and not sb:
            continue
        hit = sum(1 for s in sa if any(overlap(s, o) for o in sb)) + sum(1 for s in sb if any(overlap(s, o) for o in sa))
        pair_vals.append(hit / (len(sa) + len(sb)))
    return {"points": n_points, "span_points": n_span, "unfound": n_points - n_span,
            "lone_share": lone, "pairwise": statistics.fmean(pair_vals) if pair_vals else None,
            "pairs": len(pair_vals)}


def piece_means(runs: list[dict], field: str) -> dict[str, float]:
    """Each piece's mean of a run value over its runs (both versions, every valid replicate), leaving
    out runs where the value is None."""
    by: dict[str, list[float]] = {}
    for r in runs:
        if r[field] is not None:
            by.setdefault(r["piece"], []).append(r[field])
    return {p: statistics.fmean(v) for p, v in sorted(by.items())}


def boot(values: list[float], reps: int = REPS, seed: int = 1) -> tuple[float, float] | None:
    """95% percentile interval of the mean, resampling pieces (as set 3's report does)."""
    if not values:
        return None
    rng = random.Random(seed)
    n = len(values)
    means = sorted(statistics.fmean(rng.choices(values, k=n)) for _ in range(reps))
    return means[int(0.025 * reps)], means[int(0.975 * reps) - 1]


def summary(runs: list[dict], field: str) -> dict:
    per = piece_means(runs, field)
    vals = list(per.values())
    return {"mean": statistics.fmean(vals) if vals else None, "ci95": boot(vals), "pieces": len(vals),
            "runs_used": sum(r[field] is not None for r in runs),
            "runs_left_out": sum(r[field] is None for r in runs)}
