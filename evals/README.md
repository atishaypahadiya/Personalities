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
  it doesn't settle which seats catch more. A larger held-out set (eight pieces
  of work, three seeds, persona, generic and a mixed set) is next. What
  its results will decide was fixed before any of them were read:
  [decision rules](heldout-2-rules.md).

Full summaries: [persona seats](heldout-1-personas.md), [generic seats](heldout-1-generic.md).

Run it yourself: `uv run council eval --heldout --seats personas --seeds 101`
(the answer keys stay private, so scoring needs them).
