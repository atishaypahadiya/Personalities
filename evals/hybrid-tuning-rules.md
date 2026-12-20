# Tuning the council: rules, fixed before any run

Written 14 December 2026, before round one ran. The compute-matched test found that plain calls catch more planted
flaws than the council, while the council's points repeat less. This tuning looks for a council setting that finds more
without losing that variety. It runs on tuning pieces only; nothing here is a held-out result.

## Pieces

24 new pieces (`tuning-v3`) of 1,971 to 2,427 tokens, inside set 5's range. Opus 5.5 planted five flaws in each and
Phi-4 checked them, as for set 5. Nobody has read the edits.

Round one uses 12, drawn with one Python `random.Random(20261214)`, taking formats in the order .html (3), .md (5),
.txt (4), sampling from the sorted folder names, then dealt alternately to the two GPUs. Each GPU keeps its six for
every cell:

- GPU 0: boattrip, storage, archery, translators, chimney, marquee
- GPU 1: codeclub, beekeeping, fieldtrip, oralhistory, heating, regatta

## Round one: ten cells

Flawed versions, seed 101, the eleven default seats, facts check on, no chairman.

- Points per seat: today's four fixed parts, an open list of up to 8, or an open list of up to 12.
- Cross-review: none, at most 2 misses and 2 errors a seat, or at most 4 and 4 (today's).
- The tenth cell is an open list of up to 4 with today's cross-review. It separates the change of format from the
  change of count.
- Plain calls at 12 and 16 points, for comparison. They have no facts check or cross-review.

Cells that differ only in cross-review share the same round-one answers, and all ten share one facts check per piece.
A run whose copied answers aren't byte for byte its source's is left out and run again.

**Valid runs.** A run is valid when every call returned a valid answer, as in set 5. A piece without a valid run in all
ten cells and both plain settings is left out of recall and lone share for all of them, and so is a piece with no agreed
item in any one of them. Tokens count every run, as in set 5. The number of pieces left is reported.

**Judging.** Gemma and gpt-oss with set 5's prompts, settings and shuffling (seed 20261209 plus the run's index in an
order file hashed before judging), on round-one points and cross-review notes. An item counts when both judges agree
after the rebuttal rule.

One setting differs: gpt-oss runs with three slots of 32,768 tokens, not four of 24,576, because the longest cells' lists
don't fit the shorter ones. Every cell is judged with the same launch. The judges see each flaw's change beside
the piece's clean text, which is loaded separately since no round-one run reads it.

**Different from set 5:** flawed versions only, one seed, no map lines, no false alarms and no audit, and the runs are
generated on Kaggle, not the Mac. So neither these recalls nor these lone shares can be set beside set 5's.

**Measures.** Recall is the mean over pieces of each piece's share of agreed items found. The lone-point share is
round one's, as set 5 counted it. Also reported:

- the lone share over round-one points plus "missed" notes, where a note counts as a point of the seat that wrote it
  and a quote not found in the piece names no span and is left out, as in set 5;
- lone points per run, and the contested share;
- flaws only one seat caught: agreed finds whose counting lines, cited by either judge, all come from one seat.

**Tokens.** Generated tokens per run, as set 5 counted them (every call, with retries and failed calls), plus set 5's
mean for the chairman, placement and repair calls, which don't run here: 2,929 for every council cell and 3,503 for
plain at either N. These are estimates: longer lists may cost the chairman more. A facts check or round one that a cell
reused counts in full.

**Plain's reference N** is 12 or 16, whichever has mean tokens per run closer to today's council's over all the round-one
pieces, both GPUs pooled; a tie goes to 12. Round two uses the same N.

**Who goes through,** on point estimates. A cell qualifies if:

1. its recall is above today's council's (four parts, full cross-review);
2. its round-one lone share is above plain's at the reference N;
3. its tokens are at most 1.15 times today's council's.

Places are filled one at a time, on unrounded figures. Take the highest recall among the qualifying cells not yet placed.
Of the cells at most 3 points below it, the highest round-one lone share takes the place; ties go to the higher share
including "missed" notes, then fewer tokens, then fewer points per seat, then less cross-review. The first two go
through, and the third too if its recall is no more than 5 points below the second's. If only one qualifies, it goes
alone. If none does, the tuning stops there.

On set 5's assumptions twelve pieces detect a difference of about 17 points at 80% power, and one seed makes it somewhat
worse, so round one ranks cells and proves nothing.

## Round two: the finalists

Round two runs only after the owner approves it. Until then this section can be amended, with a date.

All 24 pieces, clean and flawed versions, seeds 101 and 202. Arms: the finalists, the first-placed cell without the
facts check, today's council, and plain at round one's reference N. The arm without the facts check is reported only and can't win. Every arm runs the full pipeline from
scratch, chairman included; nothing is reused from round one.

Scored exactly as set 5: the same judges, prompts, settings and shuffling, map lines traced, agreed items, the rebuttal
rule, false alarms on the clean versions for every arm, paired bootstraps over pieces, and the audit of 40 found items
an arm.

A finalist wins if its recall is above today's council's and its round-one lone share above plain's (paired 95% lower
bounds above zero), its false alarms (point estimate) are no higher than today's council's, and its tokens (point
estimate) are at most 1.15 times today's council's. If more than one wins, the one-place procedure above picks between
them. If none wins, today's council stays the default. Results are also shown on the 12 pieces round one didn't use,
since the finalists were picked on the others.

The lone-share test and the win rule are new here. Intervals use set 5's bootstrap (10,000 resamples, seed 20261209).
With two or three finalists tested and no correction, and 24 pieces detecting about 12 points, a win is a reason to run
the confirming set, not a result.

**Cost match.** Plain's token ratio to today's council must lie within 0.90 to 1.10 on the shorter and the longer 12
pieces separately, by the clean pieces' tokens. If either is outside, the result is published as not cost-matched and no
claim is made against plain. If the two differ by more than 0.10, the confirming set's N is set per length band.

A setting that wins here still has to be confirmed on a new held-out set before it becomes the default.

## Correction, 14 December 2026 (no rule changed)

Measured on set 5's judged runs, the paired council-minus-plain difference in recall spreads 24.1 points a piece with
two seeds and 32.2 with one. At 80% power, twelve pieces detect about 19 points with two seeds, not 17, and about 26
with the one seed round one uses. Twenty-four pieces with two seeds detect about 14, not 12. Not measured: if two council
settings differ less from piece to piece than council does from plain, these figures are pessimistic for comparing
cells, and set 5 can't tell. Round one still only ranks cells.

## Amendment, 14 December 2026: round two (before any round-two run)

Round one put two cells through: open lists of up to 8 points without cross-review, then up to 12 without cross-review.
Their recall gap was 5.7 points against a 95% half-width of about 22.7, and the first had the higher lone-point share
(20.7% against 14.8%), so only it goes on. With one finalist, round two costs about 20 of the week's 30 Kaggle GPU hours and still
detects about 14 points of recall four times in five.

This replaces, in "Round two" above:

- the arms: the finalist, today's council, and plain at N = 16, round one's reference; no arm without the facts check;
- the seeds: all 24 pieces, flawed versions on seeds 101 and 202, clean versions on seed 101 only, so false alarms rest
  on one seed;
- the one-place procedure, which one finalist doesn't need;
- "two or three finalists tested and no correction": one finalist is tested, and a win is still a reason to run the
  confirming set, not a result;
- the cost match's clean tokens, which come from the seed-101 clean runs.

The win rule and the results on the 12 pieces round one didn't use are unchanged.

Also reported per arm, deciding nothing: the share of agreed finds caught by only one seat, pooled over the arm's
flawed runs. A find counts if the counting lines either judge cited all come from one seat, with a map line counting
as the points it names, as set 5's tracing does. It counts finds, not points, so it is not the lone-point share the
win rule uses.

## Amendment, 15 December 2026: each judge reads every run twice (before any round-two run)

Rejudging round one's runs of open lists of up to 8 with two-and-two cross-review, on identical lists and settings,
gpt-oss raised 26 of 60 items where its first pass raised 15. One pass per judge swings too much, so in round two both
judges label every run twice. This replaces the single label per judge in "Scored exactly as set 5" above.

- The first pass shuffles as set 5 does (seed 20261209 plus the run's index in the order file). The second uses seed
  20261215 plus the same index, from the same hashed order file. Prompts and settings are the same in both passes, and
  gpt-oss runs with round one's three slots of 32,768 tokens.
- Each pass is filtered by the rebuttal rule first, as in set 5. A judge then labels a (run, planted problem) as raised
  only if both its filtered passes do. A judge's label needs both passes; a call that still fails after set 5's retries
  leaves the item unlabelled.
- The agreed items and contested share, recall, false alarms, the one-seat share, the audit sample and the win rule
  all use these labels. A line counts as cited by a judge if either of its passes cited it.
- Every measure that uses labels is also reported with a judge's label raised if either filtered pass raises it. That
  figure decides nothing, and the audit sample is drawn once, from the both-pass agreed finds.

Two passes add about 2.5 GPU hours, so round two comes to about 22 of the week's 30.

## Also reported in round two, 15 December 2026 (before any round-two run)

Per arm, deciding nothing: the share of round-one seat answers in valid runs that hold exactly one point, pooled over
the arm's flawed and clean runs.

## Amendment, 16 December 2026: two readings, and the code published first (before any round-two judging)

- If plain-16 isn't cost-matched, the finalist can't win. Half of the win rule is round-one lone share above plain's,
  and without the cost match no claim is made against plain.
- The order file lists the runs shuffled with `random.Random(20261214)`, round one's seed. It is hashed before any
  label exists.

The judging and scoring code ([evals/hybrid_tuning/round2.py](hybrid_tuning/round2.py) and the session it runs in),
and the frozen judging prompts in [evals/judging/](judging/), were published before any round-two run was judged.

## Amendment, 16 December 2026: the last runs and all judging on the Mac (before those runs and any judging)

Kaggle's weekly GPU quota ran out with 14 of the 216 runs left (four-full 2, plain-16 12, all flawed on seed 202),
and it comes back on 19 December. Rather than wait for it, the rest of round two runs on the Mac (Metal), with the
same llama.cpp commit (b1b770d90), model files, prompts and code.

- The 14 runs resume their planned evals with Qwen served by serve.sh as on Kaggle, less the two flags only the T4
  needs (`-ngl 99`, `--load-mode none`), and with set 5's Mac cap of 8 context checkpoints per slot, which gave the same answers call for call
  when set 5 checked it. Each run records the server it ran on.
- Both passes of both judges and the Phi-4 audit run on the Mac, one model at a time, with the pinned launches less
  the same two flags and with the model, key and slot files under the home folder. Labels from any other launch are
  refused, and no model loads unless llama-server is built from b1b770d90.
- Before each model loads, its estimated size plus 1 GiB must fit in free memory with at least 40% free, waiting up
  to 30 minutes. A logger records free memory and swap every 10 seconds, and the run stops if free memory stays under
  4% for 15 seconds or nothing moves for 30 minutes. If a model doesn't load, the run stops; no smaller settings
  are tried.
- Everything is scored as before. Recall, false alarms, lone share and tokens per arm are also reported on the pieces
  whose runs all came from Kaggle, deciding nothing. All labels come from the Mac, so judging has no such split.

The code for this ([evals/hybrid_tuning/mac_run2.py](hybrid_tuning/mac_run2.py) and the `--mac` launches in
[cells.py](hybrid_tuning/cells.py)) was published before any of these runs.

## Amendment, 17 December 2026: the Mac switch was never used (before any round-two judging)

The Mac amendment above was never used: its pre-load check refused Qwen, so no model loaded and no run or label was
made on the Mac. None of it applies. Round two finishes on Kaggle as first planned once the quota returns on 19
December: the last 14 runs, both passes of both judges, the audit and the scoring, under the rules and amendments up
to "two readings, and the code published first". The figures on pieces whose runs all came from Kaggle cover every
piece, so they equal the main figures. The Mac code stays in the repo, unused.

## Note, 19 December 2026: the default moved ahead of confirmation (after round two was scored)

Round two's finalist, open lists of up to 8 points for the standing seats without cross-review, became the default
of `council review` and the chat on 19 December, before the confirming set that "Round two" above asks for. Listeners
picked for the work keep their own parts. That departs from the rule that a winning setting is confirmed before it
becomes the default; the owner chose it so the command line matches the chat. The evals keep today's council, four
fixed parts and full cross-review, as their baseline, and round two alone does not confirm that the new setting finds
more. `council review --four-parts` runs today's council.
