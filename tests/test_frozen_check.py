import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import frozen_check as fc  # noqa: E402


def test_frozen_surface_and_checklist_files():
    assert fc.frozen("council/review.py") and fc.frozen("personas/seats/skeptic.md") and fc.frozen("scripts/serve.sh")
    assert fc.frozen("council/eval.py") and fc.frozen("leads/facts.md") and fc.frozen("council.toml")
    assert not fc.frozen("council/checklist.py") and not fc.frozen("checklist/items.md")
    assert not fc.frozen("scripts/office_files.py") and not fc.frozen("kaggle/driver.py")
    assert not fc.frozen("tests/test_review.py") and not fc.frozen("uv.lock")
    assert not fc.frozen("tests/fixtures/eval/heldout4/faq/clean.html")


def test_plan_lists_checklist_commits():
    text = "notes\nChecklist commits: abc1234, 0123456789abcdef (flag), none else\nmore"
    assert fc.listed_commits(text) == {"abc1234", "0123456789abcdef"}
    assert fc.listed_commits("no such line") == set()


def test_a_change_to_the_frozen_surface_is_reported(tmp_path, monkeypatch):
    repo = tmp_path / "r"
    repo.mkdir()
    def g(*a):
        subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True)
    g("init", "-q")
    g("config", "user.email", "t@example.com")
    g("config", "user.name", "t")
    (repo / "evals").mkdir()
    (repo / "council").mkdir()
    (repo / "evals/heldout-4-rules.md").write_text("rules")
    (repo / "council/review.py").write_text("a")
    g("add", ".")
    g("commit", "-q", "-m", "rules")
    (repo / "council/review.py").write_text("b")
    (repo / "council/checklist.py").write_text("c")
    g("add", ".")
    g("commit", "-q", "-m", "change")
    (repo / "evals/heldout-4-rules.md").write_text("rules, amended")
    g("add", ".")
    g("commit", "-q", "-m", "amendment after the change")
    head = subprocess.run(["git", "rev-parse", "HEAD~1"], cwd=repo, capture_output=True, text=True).stdout.strip()
    monkeypatch.setattr(fc, "ROOT", repo)
    found = fc.problems(allowed=set())
    assert len(found) == 1 and "council/review.py" in found[0]
    assert fc.problems(allowed={head[:7]}) == []
