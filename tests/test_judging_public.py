import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JUDGING = ROOT / "evals" / "judging"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_the_public_judging_copies_are_the_pinned_files():
    frontier = json.loads((ROOT / "evals/frontier-prompt-manifest.json").read_text())
    cm = json.loads((ROOT / "evals/compute-matched-manifest.json").read_text())
    pins = {"recruiter_screen_judge.py": frontier["live"]["private/eval/recruiter_screen_judge.py"],
            "compute-matched/choose_n.py": cm["private_files_hashed"]["token counter"],
            **{f"frontier/{n}": frontier["scripts"][n] for n in ("panel_common.py", "distinct.py", "judge.py", "audit.py")}}
    assert {str(p.relative_to(JUDGING)) for p in JUDGING.rglob("*.py")} == set(pins)
    for name, want in pins.items():
        assert sha(JUDGING / name) == want, name
