# Frontier-prompt test: rules

Written 8 December 2026, before any run of this test, and frozen at the
commit that adds it: nothing in this text changes afterwards. The scripts
that run and score it are pinned by hash in a later commit, before the first
call. The result is due by 20 December 2026 and is published on the evals
page whichever way it goes.

## The question

Does the council show a more distinct split than one model asked to play the
same panel in a single answer? The answer decides the site's lead copy:
version A leads with where the reviewers split, version B with "alone, on your
own machine". Version B stays until this test passes.

## Material

Held-out set 3's twelve pieces, clean and flawed versions, under set 3's
fourth amendment. Set 3 was never tuned on. Its council runs already exist and
are not rerun.

## Arms

- **Council.** Set 3's persona-seat runs (`eval-2026-12-03`): eleven seats,
  seeds 101, 202 and 303, council code at tag `phase-5-frozen`, Qwen3.5 9B
  (Q6_K). That code predates the facts check, so this is the older council.
- **Hosted panel.** Claude Opus 5.5 (`claude-opus-5-5`) through Anthropic's
  Messages API, one call per piece, version and replicate, three replicates.
  API defaults except effort set to `medium` (the default, written out),
  structured JSON output, and no server-side model fallback: a refused call is
  recorded as failed, never answered by another model. Temperature can't be
  set on this model, so replicates are independent calls, not seeds.
- **Same-Qwen panel.** The council's model file and server build (Qwen3.5 9B
  Q6_K), served on one slot with the context sized to the longest prompt plus
  32,000 tokens (room for a retry's doubled limit), one call per piece, version and seed 101, 202, 303, at
  temperature 0.8 (the frozen code's own figure for the persona seats' mean),
  with the same prompt and schema as the hosted panel.

Both panel arms get, in one call, every block the council's round-one call
gives a seat, built by the frozen `phase-5-frozen` code rather than copied by
hand:

- the council's system text;
- each run's own input (`input.md`), with its line saying what the work is and
  who it's for;
- the round-one rules, with the banned phrases, where the line "You are one
  seat, described below, answering alone. You have not seen any other seat's
  answer." becomes "You play each of the eleven seats below in turn. Each
  answers alone, as if it had not seen the others' answers. Show where they
  disagree; give no verdict.";
- for each of the eleven seats, in the cards' own order, its full card
  (including its "Also look at" block and its own banned phrases) and its
  round-one task with the same parts.

The answer has one entry per seat, each with that seat's parts, a quote and a
point each, and stakes where the council's schema has them. Each seat's entry
becomes that seat's round-one answer, so the scorer reads a panel run exactly
as it reads a council run. Seat names stay as the cards give them. Quotes and
points longer than the council's limits are cut to them.

Output limits: 16,000 tokens for the Qwen panel and 32,000 for the hosted
panel, whose thinking counts inside its limit.

## Scores

Every score uses round-one points only. For the council that means each
seat's round-one answer; its cross-review notes, the chair's map and the
factual checks are left out, so all three arms are scored on one answer per
seat.

- **Recall** and **false alarms per clean run** (primary): from two judges'
  labels, as in the recruiter screen. gemma-4-12B-it (Q4_K_M) and gpt-oss-20b
  (Q8_0) each label every (run, planted flaw) as raised or not by the run's
  round-one points (in a clean run, raised means a point claims that planted
  problem is there), with the screen's judge prompt, schema and
  settings (`recruiter_screen_judge.py`, pinned by hash), blind to arm and
  seat. Where they agree, their label stands; where they disagree, set 3's
  scorer (the commit that added set 3's rules) decides at the same level:
  raised if any seat's round-one point matches. Recall is the share of
  planted flaws raised in flawed runs; false alarms are the planted problems
  raised in a clean run, each counted once per run however many seats raised
  it. The contested share, items the judges split on, is reported per arm.
- **Recall and false alarms by set 3's scorer alone** (secondary), on the
  same round-one points, with seat false alarms counted per seat as set 3's
  terms define them. Set 3's published council recall, which counts
  cross-review notes and the factual checks, is quoted beside it and decides
  nothing here.
- **Distinctness** uses every round-one part of every seat, in both clean
  and flawed runs.
- **A point names a span** when its quote, cut to its first fifteen words,
  is found in the input after folding case, whitespace and quote marks. The
  span is the quote's first occurrence. Points whose quote isn't found are
  left out of both distinctness scores and counted per arm as the unfound
  share.
- **Lone share:** of a run's span-naming points, the share whose span
  overlaps no span named by another seat in that run. A run with no
  span-naming point is left out and counted.
- **Pairwise overlap:** for each pair of seats in a run, the points of
  either seat whose span overlaps a span of the other, over both seats'
  span-naming points, pooled; then the mean over pairs. A pair where neither
  seat names a span is left out.
- Spans overlap when their character ranges in the input intersect.
- Each score is a run's value, averaged per piece over both versions and
  all valid replicates or seeds, then over the twelve pieces. The rule is decided on these point estimates; each is
  reported with a 95% bootstrap interval resampling pieces (10,000
  resamples).
- **Tokens per arm:** prompt and output tokens over all calls (the hosted
  panel's thinking tokens included), and for the council its round-one calls
  apart from the whole run. The arms are not compute-matched: the council
  makes eleven round-one calls per run, each panel arm one, and the result
  says so.
- Set 3's published flaw-level overlap (the share of caught flaws that two or
  more seats caught) is reported for every arm, beside these.

## The rule

The thresholds come from research note 09's proposal (6 December 2026), not
chosen now. Version A ships only if all three hold against the hosted panel:

1. The council is at least 10 points better on both distinctness scores: its
   lone share at least 10 points higher and its pairwise overlap at least 10
   points lower. Rule 1 fails if the two arms' unfound shares differ by more
   than 10 points, since dropping unfound quotes moves both scores.
2. Its false alarms per clean run (primary, judged) are no higher.
3. Its recall (primary, judged) is no more than 10 points lower.

Otherwise version B ships. If the hosted panel's judged recall interval lies
wholly above the council's, version B ships and the evals page opens with
that result.

The same-Qwen panel decides nothing. It is reported beside the others to show
how much of any difference comes from the model and how much from separate
calls.

## Running it

- Each arm runs once, and every retry is listed.
- A call that fails outside the arm (network, server error, the server
  crashing) is retried at most twice.
- An answer that is cut off, isn't valid JSON, or doesn't have exactly the
  eleven seats with their parts gets one retry, as the council's own
  round-one call did: the Qwen panel moves to seed + 1, and only a cut-off
  answer also doubles the output limit. If it is still invalid, that
  replicate failed.
- A refusal fails that replicate, with no retry and no other model.
- No call is repeated for any other reason.
- If a piece has no valid replicate in the hosted panel, or the spend cap
  stops it, version B ships and the result says why. Gaps in the Qwen panel
  are reported.
- Nothing changes after the first call: no prompt, schema, setting or score.
- The hosted arm sends set 3's clean and flawed inputs to Anthropic. Keys and
  scoring stay on this machine. Its spend stops at $25; if it would pass that,
  the arm stops and the result says so.
- Nobody reads panel answers before all three arms are scored.

## Amendment, 8 December 2026, before any run

Made by the owner on 8 December 2026, before the scripts were frozen and
before any call of this test; no result of it exists.

- **Primary recall and false alarms** use only the items both judges label
  the same way. Items they split on are left out of the primary figures and
  reported as the contested share per arm.
  - Recall: per piece, the agreed items in its flawed runs that are raised,
    over all its agreed flawed items, pooled over its runs; then the mean over
    the twelve pieces.
  - False alarms per clean run: per piece, the share of agreed clean items
    raised, pooled over its clean runs, times the number of planted problems
    in that piece's clean version; then the mean over the twelve pieces.
  - Both get a 95% bootstrap interval resampling pieces (10,000 resamples).
- **The earlier primary**, where set 3's scorer settles the items the judges
  split on, becomes a secondary figure, reported beside the scorer-alone
  figure.
- Rules 2 and 3 and the recall-loss clause use the new primary figures.

## Amendment, 8 December 2026, after the result: a blind audit of judged recall

Made by the owner on 8 December 2026, after the result was in and before any
audit sample was drawn. It cannot change rules 1 to 3 or the version they
decided; it only sets how the size of the hosted panel's judged recall is
reported.

- **Why.** The hosted panel's judged recall (95.8%) is 61 points above set 3's
  scorer for the same runs (35.1%); for the council the gap is 9 points.
- **Sample.** From flawed-run items both judges labelled raised: 60 from the
  hosted panel and 30 from the council, the council as a control. Drawn at
  random with seed 20261208, then shuffled together.
- **Blind.** One item per call. The third judge sees no arm, judge label or
  seat name: only the planted problem as the judges saw it (its kind, anchor
  words and changed passage) and the points either judge cited for it. An
  item whose judges cited no point is shown with none.
- **Judge.** Phi-4 (Q4_K), a third model family, local, reasoning off,
  temperature 0, one retry on a failed call. An item still without an answer
  is reported and left out.
- **Question, strict.** Found only if a point names the planted problem
  specifically enough that a reader could fix it from the point alone.
- **Reported.** Per arm, the share of sampled items that pass, with a 95%
  Wilson interval, beside the judged recall. Nothing is multiplied into a new
  recall figure.
- **Spend.** The analysis script's spend line counted each call's reserved
  worst case on top of its real cost; it is fixed to count real cost once, and
  the analysis is run again. No other figure changes.
