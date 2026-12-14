"""Council and plain generated tokens per run against piece length, as an SVG scatter, from
analysis.py's tokens-vs-length.csv (which is also the chart's table view). Stdlib only.

  python -I plot.py tokens-vs-length.csv OUT.svg
"""
from __future__ import annotations

import csv
import math
import sys
from pathlib import Path
from xml.sax.saxutils import escape

W, H = 400, 300
LEFT, RIGHT, TOP, BOTTOM = 52, 16, 58, 42
SERIES = (("council", "Council", "--s1"), ("plain", "Plain", "--s2"))
# The reference palette's first two categorical slots, which pass every pair check in both modes.
STYLE = """
svg { --surface: #ffffff; --ink: #191919; --ink2: #666666; --grid: #e7e7e7; --axis: #c2c2c2;
      --s1: #257de0; --s2: #f47230; font-family: system-ui, -apple-system, "Segoe UI", sans-serif; }
@media (prefers-color-scheme: dark) {
  svg { --surface: #191919; --ink: #efefef; --ink2: #9c9c9c; --grid: #303030; --axis: #474747;
        --s1: #338ced; --s2: #e76624; }
}
.bg { fill: var(--surface); }
.title { fill: var(--ink); font-size: 13px; font-weight: 600; }
.tick, .key, .axis-title { fill: var(--ink2); font-size: 10px; font-variant-numeric: tabular-nums; }
.grid { stroke: var(--grid); stroke-width: 1; }
.axis { stroke: var(--axis); stroke-width: 1; }
.dot { stroke: var(--surface); stroke-width: 2; }
"""


def read(path: Path) -> dict[str, list[tuple[float, float]]]:
    out: dict[str, list[tuple[float, float]]] = {k: [] for k, _, _ in SERIES}
    with Path(path).open() as fh:
        for r in csv.DictReader(fh):
            if r["arm"] in out and r["original_tokens"] and r["tokens"]:
                out[r["arm"]].append((float(r["original_tokens"]), float(r["tokens"])))
    return out


def ticks(hi: float, n: int = 5) -> list[float]:
    """Clean ticks from 0 past hi: steps of 1, 2 or 5 times a power of ten."""
    if hi <= 0:
        return [0.0, 1.0]
    raw = hi / n
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 5, 10) if m * mag >= raw)
    return [i * step for i in range(int(math.ceil(hi / step)) + 1)]


def fmt(v: float, top: float) -> str:
    """In full under 10,000; compact on an axis that reaches it."""
    if top >= 10_000 and v:
        return f"{v / 1000:g}K"
    return f"{v:,.0f}"


def svg(data: dict[str, list[tuple[float, float]]]) -> str:
    pts = [p for s in data.values() for p in s]
    xt = ticks(max((x for x, _ in pts), default=1))
    yt = ticks(max((y for _, y in pts), default=1))
    pw, ph = W - LEFT - RIGHT, H - TOP - BOTTOM

    def sx(x: float) -> float:
        return LEFT + pw * x / xt[-1]

    def sy(y: float) -> float:
        return TOP + ph * (1 - y / yt[-1])

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" '
           'aria-labelledby="t">', f"<style>{STYLE}</style>", f'<rect class="bg" width="{W}" height="{H}"/>',
           '<text id="t" class="title" x="16" y="22">Generated tokens per run against piece length</text>']
    kx = 16
    for i, (arm, name, var) in enumerate(SERIES):
        out.append(f'<circle class="dot" cx="{kx + 4}" cy="38" r="4" style="fill: var({var})"/>'
                   f'<text class="key" x="{kx + 12}" y="41.5">{name} ({len(data[arm])} runs)</text>')
        kx += 112
    for y in yt:
        out.append(f'<line class="grid" x1="{LEFT}" x2="{W - RIGHT}" y1="{sy(y):.1f}" y2="{sy(y):.1f}"/>'
                   f'<text class="tick" x="{LEFT - 6}" y="{sy(y) + 3.5:.1f}" text-anchor="end">{fmt(y, yt[-1])}</text>')
    out.append(f'<line class="axis" x1="{LEFT}" x2="{W - RIGHT}" y1="{sy(0):.1f}" y2="{sy(0):.1f}"/>')
    for x in xt:
        out.append(f'<text class="tick" x="{sx(x):.1f}" y="{sy(0) + 14:.1f}" text-anchor="middle">{fmt(x, xt[-1])}</text>')
    out.append(f'<text class="axis-title" x="{LEFT + pw / 2:.1f}" y="{H - 8}" text-anchor="middle">'
               'Piece length as loaded (tokens)</text>')
    out.append(f'<text class="axis-title" transform="translate(13 {TOP + ph / 2:.1f}) rotate(-90)" '
               'text-anchor="middle">Generated tokens per run</text>')
    for arm, name, var in SERIES:
        for x, y in data[arm]:
            # The 2px surface ring (.dot) keeps the two arms' dots apart where a piece's runs overlap.
            out.append(f'<circle class="dot" cx="{sx(x):.1f}" cy="{sy(y):.1f}" r="4" style="fill: var({var})">'
                       f"<title>{escape(name)}: {y:,.0f} tokens, piece {x:,.0f} tokens</title></circle>")
    out.append("</svg>")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> None:
    src, dst = (argv if argv is not None else sys.argv[1:])
    Path(dst).write_text(svg(read(Path(src))))


if __name__ == "__main__":
    main()
