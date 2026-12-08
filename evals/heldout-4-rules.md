# Held-out set 4: decision rules

Committed before any flaw was planted in set 4 and before any run, and
amended five times before planting and once after it, still before any run,
once after the runs started but before any score, and once after the
results, for the public line (see the end). They don't change after the
results arrive. Set 4 decides
whether the facts check and the checklist pass become defaults, on documents
nothing was tuned on.

## The set

Twelve pieces of kinds the council has never seen in tuning or in sets 1
to 3, each with a clean and a flawed version:

| Piece | Format |
|---|---|
| A risk assessment for a community street party, with a hazards table | .docx (python-docx) |
| A safe-use procedure for a makerspace laser cutter | .docx (python-docx) |
| A primary school pupil's end-of-year report | .docx (python-docx) |
| A community garden's annual budget report, with tables | .pdf (LibreOffice, from a .docx) |
| A builder's written quote for a kitchen refit | .pdf (LibreOffice, from a .docx) |
| A secondary-school science lesson plan for cover | .pdf (LibreOffice, from a .docx) |
| A cleaning company's sales deck, with speaker notes | .pptx (python-pptx, with speaker notes) |
| Booking terms for a holiday cottage | .html |
| A dog-walking business's FAQ page | .html |
| A best man's wedding speech | .txt |
| A talk proposal for a local tech meetup | .txt |
| A press release for a museum exhibition | .md |

## The flaws

60 flaws, five per piece, planted blind by models as in set 3: a generator
(gemma-4-12B-it, Q4_K_M) proposes each one as a find-and-replace edit, code
checks it, and a judge (gpt-oss-20b, Q8_0) accepts it as real, unambiguous
to a careful expert, absent from the clean version and correctly tiered;
rejected ones are regenerated. Nobody reads the edits, the flawed files or
the keys before the runs. Tiers are set 3's.

The mix of kinds is fixed here: 28 contradictions, 14 missing
essentials, 9 unbacked claims, 4 broken links, 3 unnecessary sections and
2 unverifiable numbers. It is set 3's mix scaled to 60, except that 7
contradictions became missing essentials so the checklist gets a fair test
(see the amendment). Each piece's kinds are below; the models choose the
flaw within each kind, and its tier. Each piece also needs at least one
tier 2 contradiction with far-apart halves, one tier 3 and one tier 4 flaw.
A slot that no proposal fills in five rounds stays empty, and the piece is
reported short; no slot changes kind. (51 were planted; see the sixth
amendment.)

The planter reads this block:

```kinds
risk     contradiction contradiction missing_essentials missing_essentials unbacked_claim
laser    contradiction contradiction missing_essentials missing_essentials unbacked_claim
report   contradiction contradiction missing_essentials unbacked_claim unnecessary_section
garden   contradiction contradiction contradiction unverifiable_number missing_essentials
quote    contradiction contradiction contradiction missing_essentials broken_link
lesson   contradiction contradiction missing_essentials missing_essentials unbacked_claim
pitch    contradiction contradiction contradiction unbacked_claim unverifiable_number
cottage  contradiction contradiction contradiction missing_essentials broken_link
faq      contradiction contradiction broken_link unbacked_claim missing_essentials
speech   contradiction contradiction unnecessary_section unbacked_claim missing_essentials
talk     contradiction contradiction missing_essentials broken_link unbacked_claim
press    contradiction contradiction missing_essentials unbacked_claim unnecessary_section
```

## The arms

| Arm | Council |
|---|---|
| Baseline | as at this file's commit, facts check and checklist off |
| + facts check | the same with `--leads` |
| + checklist | the same with the checklist pass on |
| Both | facts check and checklist on |

- The checklist arms run only if the checklist pass is ready before the
  first run: committed with its tests, its prompt hashed into run.json, and
  measured on the tuning set. If it isn't, set 4 runs the first two arms and
  the checklist waits for a later held-out set; it is never run on set 4
  afterwards.
- Code: one commit for every arm, named in the plan before the first run.
  Everything that decides what the council says or how it is scored is
  frozen at this file's commit: council/ (the facts check and the eval
  and scoring code included), council.toml, the seat cards and chairman
  (personas/), the prompts (leads/, recruiter/), profiles/ and
  scripts/serve.sh. Only the checklist pass, its flag and its tests may
  change there, in commits the plan lists. Planting scripts,
  scripts/office_files.py, the Kaggle runner, tests, the lockfile and set
  4's fixtures may change. scripts/frozen_check.py enforces exactly this
  when the runs are bundled for Kaggle, and stops them otherwise.
- Seats: the default seat set (personas). Seeds 101, 202 and 303.
  12 pieces x 2 versions x 3 seeds = 72 runs per arm.
- Machine: every arm runs on Kaggle, on a "GPU T4 x2" session, each arm
  on one T4 with its own server: Qwen3.5 9B (Q6_K, the same file as on
  this Mac, checked by sha256) and llama.cpp built at b1b770d90 for the
  T4, with the server settings in scripts/serve.sh. Arms run on Kaggle
  T4s, two at a time. Each fix's seeds are interleaved with its
  baseline's on the same machine type, in an order fixed in the plan
  before the run. The exact order is recorded in the plan and in the
  report.
- Set 4's fixtures go to Kaggle in a private dataset for these runs only.
  The keys never leave this Mac: runs come back without scores and are
  scored here, with the scorer at this file's commit, for every arm.
- A run cut off by a Kaggle session ending is finished with `--resume` in
  the next session, on the same machine type, and listed.

## Used exactly once

Set 3's rules apply unchanged: each run happens once, a run stopped by
something outside the council is finished with `--resume` and listed,
nothing changes after the first run starts, nobody reads runs or reports
before all arms are scored, and afterwards set 4 is spent.

## Terms

As in set 3's rules (council recall, seats-only recall, the interval, seat
false alarms, tier recall). Also:

- **Kind recall** pools every flaw of a kind across the pieces and seeds:
  chances are flaws planted x 3 seeds (66 for contradictions, 39 for missing
  essentials, as planted; see the sixth amendment).
- **Seed spread** of seat false alarms is the highest seed's false alarms
  per clean run minus the lowest's, in the baseline arm.
- **Allowed loss** for each other kind, in chances, is about 1.65 times (and
  at least 3) the
  difference two runs of the same council would show by chance (from set
  3's recall for that kind) on the chances actually planted:
  contradictions 8, missing essentials 4, unbacked claims 4, broken links
  4, unnecessary sections 3, unverifiable numbers 3.

## The rules

1. **Facts check.** It becomes the default if, against baseline, all hold:
   contradiction recall is higher by at least 8 of 66 chances; seat false
   alarms per clean run are not above baseline's by more than the seed
   spread; no other kind loses more than its allowed loss.
2. **Checklist.** It becomes the default if, against baseline, all hold:
   missing-essentials recall is higher by at least 4 of 39 chances; the
   same false-alarm and other-kind conditions as rule 1. The checklist's
   tuning result, once measured, is reported beside set 4's and doesn't
   change these thresholds.
3. **Both.** If both pass alone, both become the default only if the Both
   arm also meets rules 1 and 2 against baseline. If it doesn't, only the
   one with more chances gained on its own kind does.
4. **Failure means not shown.** A fix that fails is off for now and
   eligible for retesting on a later held-out set; the report says which
   condition failed. With these tests' power, a fail means a gain wasn't
   shown, not that the fix doesn't work. It is not retuned and re-measured
   on set 4.
5. **Reporting.** Every arm's council recall, seats-only recall, kind and
   tier recall, format recall and false alarms go on the evals page, and
   contradiction recall per piece beside the overall figure. A
   public recall line from set 4 is decided by the owner after the results;
   if there is one, it is the arm these rules select, with its interval,
   and since that arm was chosen on this set, the baseline's figure is
   shown beside it.

## Limitations, known before the run

- The clean texts were written by one family of language models, from one
  brief, so their style is more uniform than real documents'.
- The flaws were planted by one model and judged by another, not written by
  people; the kind mix copies set 3's, which was itself model-chosen.
- All twelve are set in the UK, in English, and are 450 to 900 words long.
- Four pieces have no far-apart contradiction and the others have one to
  three contradictions each, so set 4's contradiction recall leans on near
  ones; it is reported per piece as well as overall. Three pieces (the
  school report, the lesson plan, the cottage terms) have no tier 3 flaw,
  which thins tier 3's recall.
- Set 4 runs on Kaggle's T4s and set 3 ran on this Mac. A smoke test found
  no difference in format or placement on one review, but figures across
  the two sets differ by machine as well as by documents.

## Amendment, 2026-12-05, before planting

Made by the project's owner before any flaw was planted or any run, after
a power check by simulation of both tests. As first committed, the
checklist test would have adopted a checklist that truly lifts
missing-essentials recall by 10 points about 11% of the time: 7 flaws gave
21 chances and needed a 24-point rise. So:

- 7 contradictions became missing essentials (28 and 14). This departs from
  set 3's mix on purpose: each fix getting a fair test matters more than
  copying set 3's proportions.
- Thresholds were set so that a fix with no effect is adopted at most
  about 5% of the time, and as often as possible otherwise: 9 of 84
  contradiction chances, 4 of 42 missing-essentials chances. Scaling the
  old thresholds in proportion (to 9 of 84 and 10 of 42) would have kept
  the checklist's 24-point bar.
- The bootstrap condition on the facts check was dropped: with 12 pieces
  it cut the power to see a 10-point gain from about 50% to about 37%,
  while lowering false adoption only from about 3% to 2.5%.
- "No other kind loses more than 3 chances" and "overall recall is not
  lower" were replaced by each kind's allowed loss. With 84 contradiction
  chances, seed noise alone tripped the 3-chance guard in 11 to 29% of runs
  of a fix with no effect, and a fix truly gaining 10 points on its own
  kind still lowered overall recall about a quarter of the time.

Estimated chance of adopting each fix, all conditions together:

| True gain on its kind | Facts check | Checklist |
|---|---|---|
| none | about 4% | about 5% |
| 10 points | about 45% | about 55% |
| 15 points | about 70% | about 75% |
| 20 points | about 80% | about 85% |

On the tuning set the facts check pointed at 7 of 15 planted contradictions,
with matching tuned on those same calls. If it points as often here and the
seats confirm half of what it points at, the gain is about 19 points; if it
points half as often, about 10.

## Second amendment, 2026-12-05, before planting

Made by the project's owner before any flaw was planted or any run:

- Rule 4 now says a failed fix is off for now and eligible for retesting
  on a later held-out set. At 45 to 55% power for a 10-point gain, a fail
  means the gain wasn't shown, not that the fix doesn't work.
- The arms run on Kaggle instead of this Mac: every arm on the same machine
  type keeps the comparison fair, and two T4s at once cut about 22 hours
  of runs roughly in half. Planting stays on this Mac, and the keys and
  scoring never leave it.

## Third amendment, 2026-12-05, before planting

Made by the project's owner before any flaw was planted or any run. Word
stopped obeying scripted commands to close or quit a document, so set 4's
files are made without Word or PowerPoint: .docx with python-docx, .pptx
with python-pptx and PDFs with LibreOffice, and the planted edits are applied
with the same libraries. Every edited file is checked against the planned
text, and every file is rendered to page images and its page count and text
compared with its source. Set 3's files were made in Word and PowerPoint,
which is one more way the two sets differ.

## Fourth amendment, 2026-12-05, before planting

Made by the project's owner before any flaw was planted or any run. The
code rule said only the checklist and the Kaggle runner could change
before the run, but the planting code had to change when Word was dropped,
and set 4's own fixtures are committed after planting. The rule now names
what is frozen (what decides the council's output and its scoring) and
what may change, and a script enforces that list.

## Fifth amendment, 2026-12-05, before planting

Made by the project's owner before any flaw was planted or any run. The
run order was written as whole arms one after another, which would put a
fix's runs hours away from its baseline's. The rule now states the
principle (each fix's seeds interleaved with its baseline's, the order
fixed in the plan before the run and reported), so the exact order lives in
the plan.

## Sixth amendment, 2026-12-05, after planting, before any run

Made by the project's owner after planting and before any run. Nobody read
the flaws: the counts below came from the keys by script. Five rounds left
eight pieces short, as the rules allow: 51 flaws, not 60. Contradictions
came out at 22 of 28 and missing essentials at 13 of 14, so the tests have
66 and 39 chances, not 84 and 42.

- Four of the six missing contradictions are the far-apart tier 2
  contradictions of the laser procedure, the builder's quote, the wedding
  speech and the press release: the generator couldn't make one there in
  five rounds. The other two are in the school report and the cottage
  terms, where one contradiction slot stayed empty in five rounds. So set 4's contradictions lean
  towards near ones, and they are spread unevenly: one to three per piece.
  Contradiction recall is reported per piece as well as overall.
- The thresholds follow the first amendment's principle, applied to the
  flaws actually planted: a fix with no effect is adopted at most about 5%
  of the time, and as often as possible otherwise. The facts check needs 8
  of 66 contradiction chances (about 3% false adoption, about 43% at a true
  10-point gain; 7 would have given about 6% and 50%, 9 about 2% and 36%).
  The checklist keeps 4, now of 39 (about 2% and 58%). These are for each
  fix's own-kind test alone; the other conditions lower both a little.
- The allowed losses are recomputed by the same formula on the planted
  chances: contradictions 8 instead of 9, the rest unchanged. Allowed losses
  are never below 3, so with 3 unverifiable-number chances that guard can no
  longer trip.
- The first amendment's table was for the planned counts; these figures
  replace it for both fixes.

## Seventh amendment: decision made 2026-12-05 23:14, before any set 4 score existed (v8 still running, nothing pulled); recorded here after scoring

Decided by the owner at 23:14 Pacific on 2026-12-05. Evidence: the dated
entry recording it in the project's private backlog, written at that time;
set 4's runs finished at 07:51 Pacific the next morning and were pulled and
scored after that. It changes what rule 4 means for the facts check, and nothing else:

- Rule 1 holds: the facts check is on by default, and a public claim citing
  set 4 is allowed.
- Rule 1's contradiction condition fails but its false-alarm and other-kind
  conditions hold, and contradiction recall doesn't fall by more than 8 of
  66: the facts check is on by default anyway, with no public claim, and the
  evals page says it helped on the tuning set but wasn't shown here.
- Otherwise it stays off, as rule 4 says.

Two readings were fixed at 23:20 Pacific, also before any score, and the
owner left them as they were: "false alarms up" means rule 1's own
seed-spread condition, and a contradiction fall of 8 of 66 or less counts as
no harm.

## Eighth amendment, 2026-12-06, after the results: the public line

Made by the owner after the results. The site and README show the
baseline's council recall, 12.1% (5.3 to 19.4), beside held-out set 3's, as
a second set of document kinds the council had never seen. Rule 5 would
show the arm these rules select, with the baseline beside it; under the
seventh amendment the facts check is on by default with no public claim,
so only the baseline's figure is public, and the facts check's 19.7% (12.5
to 27.1) stays on the evals page.
