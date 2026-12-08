# Held-out set 3: decision rules

Committed before any held-out set 3 run started. They don't change after the
results arrive. Held-out set 3 is the only set whose results can go on the
site or in the README.

## The set

Twelve pieces of ordinary work, each with a clean and a flawed version,
written after all tuning and never tuned on:

| Piece | Format |
|---|---|
| Minutes of a committee meeting | .docx (Word) |
| A letter to parents about a school trip | .pdf (Word, Save as PDF) |
| A club's annual review deck, with speaker notes | .pptx (PowerPoint) |
| An email to friends about a birthday weekend | .txt |
| A cover letter for a volunteer coordinator job | .docx (Word) |
| A house agreement for a shared flat | .docx (Word) |
| A group walking weekend's itinerary, with a table | .pdf (Word, Save as PDF) |
| A reading pilot's summary for a school trust's board | .pdf (Word, Save as PDF) |
| Induction slides for food bank volunteers, with speaker notes | .pptx (PowerPoint) |
| A running club's newsletter email | .txt |
| A note-taking app's changelog | .md |
| A small invoicing service's pricing page | .html |

59 planted flaws: five per piece, except the pricing page, which has four.
Every flaw was planted blind by
models: a generator proposed each one as a find-and-replace edit, code
checked it, and gpt-oss-20b (Q8_0) judged it real, unambiguous to a careful
expert, absent from the clean version and correctly tiered; any it rejected
was regenerated. The generator was gemma-4-26B-A4B-it (Q4_K_S) for the first
four pieces in the table and gemma-4-12B-it (Q4_K_M) for the other eight,
after the larger model ran the machine out of memory; recall is also
reported for the two groups apart. Nobody read the edits, the flawed files or the
keys before the runs. Each piece has at least one far-apart contradiction,
one tier 3 and one tier 4 flaw, except the pricing page: no tier 3 flaw for
it passed the judge in six rounds, so it was accepted with four flaws and no
tier 3, and its key says so.

Tiers, by what a reader has to do to see the flaw:

1. **Surface:** visible at the flawed spot alone.
2. **Cross-reference:** visible only by reading two places together.
3. **Inference:** needs a step of reasoning or ordinary outside knowledge.
4. **Judgment:** needs a careful expert's sense of this reader and purpose.

## The run

- Council code: tag `phase-5-frozen`. The runs use a worktree checked out at
  that tag with this set's fixtures added; nothing else differs.
- Scoring: the scorer at the commit that adds these rules. It differs from
  the tag only in reporting recall by tier.
- Qwen3.5 9B (Q6_K) loaded from the machine's internal disk, with the
  server settings in scripts/serve.sh.
- Three seat sets (personas, generic, mixed, as in held-out set 2), seeds
  101, 202 and 303: 12 pieces × 2 versions × 3 seeds × 3 sets = 216 runs.

## Used exactly once

- Each (seat set, seed, version) runs once. A run that stops for a reason
  outside the council (the server crashing, the machine sleeping or running
  out of memory) is finished with `--resume`, and the report lists every
  such run. No run is ever repeated because of its result.
- Nothing changes after the first run starts: no code, prompt, seat card,
  profile, key, anchor or rule. If a scoring bug turns up, its fix is applied
  to every run, the report shows the figures before and after it, and the
  site waits for a new held-out set before using the fixed figures.
- Nobody reads set 3's runs, reports, seat notes or misses until all 216
  runs are finished and scored; while it runs, only progress counts are
  seen. There is no provisional report.
- After this, set 3 is spent. It is never run again for a public claim and
  never used for tuning. A later change to the council is measured on a new
  held-out set.

## Terms

- **Council recall** counts a planted flaw as found if any seat found it, in
  round one or in a cross-review "missed" note, or the factual checks
  reported it as certain.
- **Seats-only recall** counts only what seats found.
- A **check-only catch** is a planted flaw in one run that the checks
  reported and no seat in that run found.
- Recall is each piece's mean over its 3 seeds, then the mean over the 12
  pieces.
- **Interval** is the 95% bootstrap interval of that mean, resampling pieces
  (10,000 resamples).
- **Seat false alarms** are planted problems a seat reports in the clean
  version, where they were never planted, counted per clean run. Their
  interval resamples pieces the same way.
- **Check false alarms** are certain findings of the factual checks that
  match a planted flaw's spot in its clean version, counted per clean run
  and reported apart from the seats'.
- **Tier recall** pools every planted flaw of a tier across the 12 pieces,
  per seed, then takes the mean over seeds.

## The rules

1. **Default seat set.** The held-out set 2 rules, applied again to set 3's
   council recall and overlap: a tie unless the intervals separate; mixed
   becomes the default if its recall is at least generic's and its overlap
   is no more than 10 points above personas'; if generic's interval lies
   entirely above personas', the site says so plainly. Personas stay the
   default otherwise.
2. **The public recall line** is the default set's council recall with its
   interval, on this set only, and nothing else from any other set.
3. **Checks versus seats.** Seats-only recall, with its interval, and the
   number of check-only catches are reported beside it on the evals page.
   If the seats-only interval lies entirely below the council's, the site's
   recall line says that it includes the text checks.
4. **False alarms.** The site may state seat false alarms per clean run for
   the default set, with its interval. Check false alarms are reported on
   the evals page, apart from the seats'.
5. **Tiers.** Recall for each tier is reported for every seat set as it
   comes out, under the tier labels the keys gave before the run. No tier is
   relabelled, merged or dropped afterwards. If recall doesn't fall from
   tier 1 to tier 4, the report says so; that says something about the tiers
   as well as about the council.
6. **Formats.** Recall is reported per format for the default set. A format
   whose recall falls below the lower end of the overall interval gets a
   note that its loader needs another look, and the site doesn't claim that
   format until a later set shows it.
7. **The map.** If more than two of the default set's runs leave over 5% of
   seat points unplaced, the site waits: the result is reported, but no
   recall line goes public until that's fixed and measured on a new set.
8. **Provenance.** The site's recall line links to this page, which says
   that all 59 flaws were planted blind by models and judged by a second
   model, not written by a person.

## Amendment, 2026-12-04, after the results

The rules above are unchanged except for one exception, made after set 3's
results were known, by the project's owner. It narrows the sentence at the
top ("the only set whose results can go on the site or in the README") and
rule 2 ("nothing else from any other set"):

- A tuning-set figure may appear only directly beside set 3's figure,
  labeled "on documents it was tuned on", never on its own.
- It is computed as set 3's was: the default seats' council recall, each
  run scored by the scorer at a6641f4, averaged over seeds per piece, then
  over pieces.

Why: set 3's figure alone doesn't say that recall falls on kinds of document
the council wasn't tuned on; the two figures side by side do.

## Second amendment, 2026-12-06, after set 4's results

Made by the owner after both sets' results were known. It narrows the
sentence at the top and rule 2 once more:

- Held-out set 4's figure may appear beside set 3's, as a second set of
  document kinds the council had never seen. It is set 4's baseline council
  (no facts check) with its interval (seeds averaged per piece, then
  pieces). Set 4's rule 5 would show the arm its rules select; under set
  4's seventh amendment the facts check is on by default with no public
  claim, so the site shows the baseline's figure, and the facts check's
  19.7% stays on the evals page.
- Set 4's flaws were also planted blind by models and judged by a second
  model: [held-out set 4 rules](heldout-4-rules.md). Rule 7's map check
  holds for set 4's baseline: no run left more than 5% of seat points
  unplaced.

Why: one set of unseen kinds is a single sample. Set 4, built the same way
but on other hardware and with a different mix of flaws, came out at a third
of set 3's figure, so both are shown.

## Third amendment, 2026-12-08, the owner's choice

Made by the owner on 8 December 2026, after both sets' results were known.
Under rule 2, the site and the README show no recall number. "Does it work?"
says only: "It catches most planted flaws in the kinds of documents it was
tuned on, and misses most in kinds it has never seen." It links to every
held-out result, including the bad ones, on the [evals page](README.md),
where the figures and their intervals stay.

This replaces what the first two amendments allowed on the site and in the
README (the tuning figure beside set 3's, and set 4's baseline figure), and
set 4's eighth amendment, which put that figure there.

Why: one sentence a reader can act on, with the numbers one click away
beside the sets they came from.

## Fourth amendment, 2026-12-08, the frontier-prompt test

Made by the owner on 8 December 2026. It narrows "After this, set 3 is spent.
It is never run again for a public claim." Set 3 is used once more, for the
[frontier-prompt test](frontier-prompt-rules.md), which decides the site's
lead copy. The council is not rerun: its arm is set 3's existing persona-seat
runs, from the older council code at `phase-5-frozen`, before the facts check.
Only the two panel arms run on set 3's documents.

- Set 3's seat-overlap figures were computed and published before this test's
  rule was written. Nobody has computed the council's span-level scores for
  set 3 (lone share, pairwise overlap) before it.
- The test's thresholds come from research note 09's proposal (6 December
  2026): at least 10 points better on both distinctness scores, clean false
  alarms no higher, recall no more than 10 points lower. They were not chosen
  now.

Why: set 3 is the only held-out set whose documents the council was never
designed on and whose council runs already exist, so the comparison costs no
new council runs and reuses nothing that was tuned.
