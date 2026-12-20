"""Token lengths of a fixture set's clean pieces, counted as a review counts them, beside another set's.

  uv run python evals/tuning-v3/lens.py [SET ...] [--model GGUF] [--hashes FILE]
Needs llama-tokenize, which reads only the model's vocabulary. Prints names and counts, never text.
"""
import argparse
import asyncio
import hashlib
import statistics
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from council.inputs import load  # noqa: E402

FIXTURES = ROOT / "tests/fixtures/eval"
LOW, HIGH = 1500, 2500


def check_hashes(path: Path) -> None:
    want = {name: digest for digest, name in (line.split(maxsplit=1) for line in path.read_text().splitlines())}
    sets = {(ROOT / name).parents[1] for name in want}
    have = {str(f.relative_to(ROOT)): hashlib.sha256(f.read_bytes()).hexdigest()
            for s in sets for pattern in ("*/clean.*", "*/about.txt") for f in s.glob(pattern)}
    if bad := sorted(n for n in want.keys() | have.keys() if want.get(n) != have.get(n)):
        raise SystemExit(f"{len(bad)} files are changed, missing or not in the list: {', '.join(bad)}")
    print(f"hashes: {len(want)} files match")


async def lengths(name: str, model: Path) -> dict[str, int]:
    async def count(text: str) -> int:
        out = subprocess.run(["llama-tokenize", "-m", str(model), "--stdin", "--no-bos", "--show-count", "--ids",
                              "--log-disable"], input=text, capture_output=True, text=True, check=True).stdout
        return int(next(x for x in out.splitlines() if "number of tokens" in x).split(":")[1])

    out = {}
    for d in sorted(p for p in (FIXTURES / name).iterdir() if p.is_dir()):
        clean, = d.glob("clean.*")
        # A budget no piece reaches, so nothing is cut before it is counted.
        out[d.name] = (await load(str(clean), 10**6, count, about=(d / "about.txt").read_text().strip())).original_tokens
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("sets", nargs="*", default=["tuning-v3", "heldout5"])
    ap.add_argument("--model", type=Path, default=Path.home() / "models/Qwen3.5-9B-Q6_K.gguf")
    ap.add_argument("--hashes", type=Path, help="check these files against their sha256 first")
    args = ap.parse_args()
    if args.hashes:
        check_hashes(args.hashes)
    for name in args.sets:
        got = asyncio.run(lengths(name, args.model))
        v = list(got.values())
        outside = sorted(k for k, n in got.items() if not LOW <= n <= HIGH)
        print(f"{name}: {len(v)} pieces, min {min(v)}, median {statistics.median(v):g}, mean {statistics.fmean(v):.0f}, "
              f"max {max(v)}; outside {LOW} to {HIGH}: {', '.join(outside) or 'none'}")


if __name__ == "__main__":
    main()
