# Does it work?

Each eval plants known flaws in a piece of work (a contradiction, a number with
no source, a link that goes nowhere, a section that doesn't belong) and counts
how many the council finds. Every fixture also has a clean version, where a
"finding" at the same spot is a false alarm.

The control is eleven copies of one plain reviewer prompt on the same model.
If the personas find no more than that, the personas aren't doing the work.

## Held-out set 1

Two pieces of work (a bookkeeper's website and a proposal to drop a weekly
meeting), written after all tuning and never tuned on. Ten planted flaws. One
run each, seed 101, Qwen3.5 9B.

| | Persona seats | Generic seats |
|---|---|---|
| One seat alone (recall per seat) | 21% | 30% |
| The whole council | 70% (7 of 10) | 90% (9 of 10) |
| Same flaws, between two seats | 25% | 41% |
| False alarms on the clean versions | 7 | 7 |

- A single seat catches about a fifth to a third of the flaws; the council,
  together, most of them.
- Persona seats overlap less: two of them share a quarter of what they catch,
  two generic seats two fifths.
- On this set the generic seats caught more. It is one seed on two pieces of
  work, and seeds alone moved recall by up to 14 points on the tuning set, so
  it doesn't settle which seats catch more. Held-out set 2, below, is the
  larger test.

Full summaries: [persona seats](heldout-1-personas.md), [generic seats](heldout-1-generic.md).

## Held-out set 2

Eight pieces of work (a physio clinic's page, a CLI's README, a launch plan, a
grant application, a job post, an investor memo, a course page and a design
doc), written after all tuning and never tuned on. Five planted flaws in each,
40 in all, with at least one contradiction per piece. The flaws went in by
plain text substitution from a written list, so no model wrote them. Three
seeds each (101, 202, 303), Qwen3.5 9B, three seat sets:

- **Personas:** the eleven persona seats.
- **Generic:** eleven copies of one plain reviewer prompt.
- **Mixed:** nine personas (no Simplicity Maximalist, no Taste and Standards
  Enforcer) and two plain reviewers told to check every claim against every
  other claim.

Recall is averaged over seeds per piece of work, then over the eight pieces;
intervals are 95% bootstrap intervals over the pieces of work.

| | Personas | Generic | Mixed |
|---|---|---|---|
| The whole council | 71.7% (60.8 to 82.5) | 77.5% (69.2 to 86.7) | 75.8% (67.5 to 85.0) |
| Before cross-review (round one) | 65.0% | 66.7% | 64.2% |
| One seat alone | 18.8% | 26.9% | 20.0% |
| Same flaws, between two seats | 24.9% | 46.5% | 24.9% |
| False alarms on the clean versions | 34 in 24 runs | 56 in 24 runs | 47 in 24 runs |

By kind of flaw, caught by the council over all three seeds:

| | Personas | Generic | Mixed |
|---|---|---|---|
| Unbacked claim | 24 of 24 | 21 of 24 | 23 of 24 |
| Number with no source | 22 of 24 | 17 of 24 | 22 of 24 |
| Section that doesn't belong | 15 of 15 | 15 of 15 | 15 of 15 |
| Contradiction | 11 of 27 | 21 of 27 | 13 of 27 |
| Link that goes nowhere | 7 of 15 | 7 of 15 | 8 of 15 |
| Something essential missing | 3 of 9 | 6 of 9 | 4 of 9 |
| Unclear audience | 4 of 6 | 6 of 6 | 6 of 6 |

What the [decision rules](heldout-2-rules.md), fixed before any result was
read, say:

- **Tie.** All three intervals overlap, so recall is a tie: the council
  catches the same share whichever seats you use. Personas stay the default
  because they give the widest spread of views. The mixed rule doesn't apply
  after a tie.
- **Generic beats personas?** No: the intervals overlap.
- **Contradictions.** Not every set missed more than a third of them (generic
  missed 6 of 27), so the rule doesn't fire. Personas missed 16 of 27.

What the seats are good at differs even where the totals don't: persona seats
catch unbacked claims and numbers with no source more often; plain reviewers
catch contradictions more often. Persona seats share a quarter of what they
catch, plain reviewers almost half.

Not among the tests set before the run, so an observation only: persona seats
raised the fewest false alarms on the clean versions (34, against 56 for plain
reviewers and 47 for mixed).

Caveats:

- 32 of the 144 runs failed the map check (more than 5% of seat points left
  out of the chair's map): 10 persona, 12 generic, 10 mixed, 22 of them on
  clean versions. They are kept in the scores, as the rules require.
- Links that go nowhere were missed by every set more often than not.
  Whether the seats could even see the link targets is being checked.
- Eight pieces of work is still a small set. Any claim on the site that goes
  further than a tie will come from a third held-out set.

Full report: [held-out set 2](heldout-2.md).

Run it yourself: `uv run council eval --heldout heldout2 --seats personas`
(the answer keys stay private, so scoring needs them).
