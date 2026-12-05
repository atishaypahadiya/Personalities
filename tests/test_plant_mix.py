import sys
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import plant_flaws_blind as pb  # noqa: E402

MIX = ["contradiction", "contradiction", "contradiction", "missing_essentials", "unbacked_claim"]


def flaw(kind, tier, far=False):
    return {"kind": kind, "tier": tier, "far": far, "judged": True}


def test_set4_rules_fix_the_amended_kind_mix():
    mix = pb.parse_kinds((ROOT / "evals/heldout-4-rules.md").read_text())
    assert set(mix) == set(pb.mine.PIECES4)
    total = Counter(k for kinds in mix.values() for k in kinds)
    assert total == {"contradiction": 28, "unbacked_claim": 9, "missing_essentials": 14, "broken_link": 4,
                     "unnecessary_section": 3, "unverifiable_number": 2}
    assert all(len(set(kinds)) >= 3 for kinds in mix.values())


def test_empty_piece_needs_the_far_pair_then_tier_slots_then_the_rest():
    assert pb.gaps([], MIX) == ["contradiction:far", "*:tier3", "*:tier4", "*:", "*:"]


def test_tier_slots_offer_only_kinds_that_keep_the_mix_completable():
    w = pb.Work("p", "text", "x", [], "", ".txt", MIX,
                [flaw("contradiction", 1), flaw("contradiction", 1), flaw("missing_essentials", 3)])
    assert pb.gaps(w.flaws, MIX) == ["contradiction:far", "*:tier4"]
    assert pb.open_kinds(w, 4) == ["unbacked_claim"]


def test_mix_that_cannot_be_completed_is_none_and_trim_frees_a_slot():
    flaws = [flaw("contradiction", 1), flaw("contradiction", 1), flaw("contradiction", 1)]
    assert pb.gaps(flaws, MIX) is None
    pb.trim(flaws, MIX)
    need = pb.gaps(flaws, MIX)
    assert need is not None and len(flaws) + len(need) == 5 and "contradiction:far" in need


def test_trim_keeps_the_only_far_contradiction_when_nothing_is_spare():
    far = flaw("contradiction", 2, far=True)
    flaws = [flaw("contradiction", 1), flaw("contradiction", 1), flaw("unbacked_claim", 1),
             flaw("missing_essentials", 1), far]
    for f in flaws:
        f["judged"] = False
    pb.trim(flaws, MIX)
    assert far in flaws and pb.gaps(flaws, MIX) is not None and len(flaws) == 3


def test_over_quota_state_is_uncompletable():
    assert pb.gaps([flaw("broken_link", 1)], MIX) is None


def test_complete_piece_has_no_gaps():
    flaws = [flaw("contradiction", 2, far=True), flaw("contradiction", 3), flaw("contradiction", 1),
             flaw("missing_essentials", 4), flaw("unbacked_claim", 1)]
    assert pb.gaps(flaws, MIX) == []


def test_set3_gaps_unchanged_without_a_mix():
    assert pb.gaps([]) == ["contradiction", "tier3", "tier4", "any", "any"]


def test_check_refuses_a_kind_outside_the_mix():
    w = pb.Work("p", "text", "a note", [("text", "Alpha beta gamma.")], "Alpha beta gamma.", ".txt", MIX)
    f = {"kind": "broken_link", "tier": 1, "find": "beta", "replace": "delta", "anchors": ["delta", "gamma"]}
    assert pb.check(w, f, []) == "kind outside the piece's mix"
    f2 = dict(f, kind="unbacked_claim")
    assert pb.check(w, f2, [dict(f2, kind="unbacked_claim")]) == "kind outside the piece's mix"


@pytest.mark.parametrize("need,kind,slot", [("contradiction", "contradiction", "far"), ("tier3", None, "tier3"),
                                            ("any", None, ""), ("unbacked_claim:tier4", "unbacked_claim", "tier4"),
                                            ("broken_link:", "broken_link", "")])
def test_slot_of_reads_both_need_styles(need, kind, slot):
    assert pb.slot_of(need) == (kind, slot)


def test_star_slots_have_no_fixed_kind():
    assert pb.slot_of("*:tier3") == (None, "tier3") and pb.slot_of("*:") == (None, "")


def test_text_pieces_are_described_by_format():
    def w(ext, about):
        return pb.Work("p", "text", about, [], "", ext)
    assert pb.text_format(w(".html", "a page")) == "the HTML source of a web page"
    assert pb.text_format(w(".md", "notes")) == "a Markdown document"
    assert pb.text_format(w(".txt", "an email to friends")) == "a plain-text email"
    assert pb.text_format(w(".txt", "a speech")) == "a plain-text document"


class FakeServer:
    def __init__(self, answers):
        self.answers = list(answers)

    def ask(self, system, ask, temperature, schema=None):
        return self.answers.pop(0) if self.answers else {}


def test_first_batch_takes_the_far_contradiction_before_near_ones():
    text = ("The fair opens at 10am on Saturday. " + "Filler words about stalls and parking. " * 30
            + "Gates open at 10am for everyone. Tickets cost five pounds each at the gate.")
    w = pb.Work("p", "text", "a note", [("text", text)], text, ".txt", MIX)
    near = {"kind": "contradiction", "tier": 1, "find": "five pounds", "replace": "five pounds (six online)",
            "anchors": ["six online", "five pounds"]}
    far = {"kind": "contradiction", "tier": 2, "find": "opens at 10am", "replace": "opens at 11am",
           "other_side": "Gates open at 10am", "anchors": ["11am", "10am"]}
    near2 = dict(near, find="Tickets cost", replace="Tickets now cost", anchors=["now cost", "Tickets"])
    near3 = dict(near, find="for everyone", replace="for all", anchors=["for all", "Gates"])
    pb.generate(FakeServer([{"flaws": [near, near2, near3, far]}]), w)
    assert any(f["tier"] == 2 and f["far"] for f in w.flaws)
