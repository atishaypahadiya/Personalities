# Held-out set 2, phase 4 before and after: decision rules

Committed on 2026-12-01, after the after-run started and before any of its
results were read. They don't change after the results arrive.

This is the second use of held-out set 2. The phase 4 checks were designed
from its first run's misses, so this comparison supports no public claim.
Public claims wait for held-out set 3.

**Before** is the run of 2026-11-29. **After** is phase 4 as frozen (tag
`phase-4-frozen`, endorsements off): the same 8 fixtures, seeds 101, 202
and 303, for the persona, generic and mixed seat sets. Both are scored with
the frozen scorer. The provisional report after seed 101 decides nothing.

Terms:

- **Council recall with checks** counts a planted flaw as found if any seat
  found it or the factual checks reported it as certain.
- **Seats-only recall** counts only what seats found, in round one or in a
  cross-review "missed" note. Before phase 4 there were no checks, so
  before's council recall is its seats-only recall.
- **Interval** is the 95% bootstrap interval of the mean over fixtures, as
  in the held-out set 2 rules (10,000 resamples of fixtures).
- **A check-only catch** is a planted flaw in one run that the checks
  reported and no seat in that run found.
- **Seed noise** for a measure and a seat set is the before-run's range
  between seeds: the measure computed for each seed alone, highest minus
  lowest.

Each seat set is judged on its own, and the result says how many of the
three sets each rule holds for.

1. **Improvement.** Phase 4 counts as an improvement for a set if either:
   - its council recall with checks has an interval lying entirely above
     before's interval; or
   - its seats-only recall is no lower than before's, and there is at least
     one check-only catch.
2. **Regression guards.** For each set, none of these may get worse than
   before by more than that set's seed noise:
   - seats-only recall (lower is worse);
   - map retention: planted flaws found by seats that reach the map (lower is
     worse);
   - false alarms per clean run (higher is worse).
   Any guard failing for any set means phase 4 needs another look before
   anything from it goes public, whatever rule 1 says.
