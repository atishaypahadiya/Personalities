# Held-out set 2: decision rules

Committed before any held-out set 2 result was read.

Fixed on 2026-11-29 at 18:50, after the runs started and before any result
was read. They don't change after the results arrive.

They apply to the full results only: 8 fixtures, 3 seeds (101, 202, 303),
for the persona, generic and mixed seat sets. The provisional report after
seed 101 decides nothing.

Terms:

- **Recall** is council recall: the share of planted flaws found anywhere in
  the review. Each fixture's mean over its 3 seeds, then the mean over the 8
  fixtures.
- **Interval** is the 95% bootstrap interval of that mean, resampling
  fixtures (10,000 resamples).
- **Overlap** is same-flaws overlap: how much of what two seats find is the
  same, averaged over seat pairs and runs.
- **The intervals overlap** when every pair of the three sets' recall
  intervals shares at least one value.

The rules, applied in this order:

1. **Tie.** If all three sets' recall intervals overlap, recall is a tie.
   Personas stay the default, because they give the widest spread of views,
   and the site says recall is the same whichever seats you use. When this
   rule fires, rule 2 doesn't apply.
2. **Mixed.** If it isn't a tie, mixed becomes the default when its recall
   is at least generic's and its overlap is no more than 10 points above
   personas'.
3. **Generic beats personas.** If generic's interval lies entirely above
   personas' interval, the site says so plainly, and personas are described
   as a variety-of-views feature, not an accuracy one. This rule sets what
   the site says and leaves the default to rules 1 and 2. If neither of
   those changes the default, it stays personas.
4. **Contradictions** are reported separately for each set: 9 contradictions
   × 3 seeds = 27 chances. If every set misses more than a third of them
   (more than 9 of 27), contradictions are the next thing to fix, whatever
   else happens.
