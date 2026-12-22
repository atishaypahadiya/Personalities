# Does it work?

## Tuning the council

The chat and `council review` now offer two modes: Sweep for finding problems
in documents, which found more planted flaws in every tuning round below, and
Perspectives for ideas and decisions, whose seats raise more points only one of
them makes.

A tuning result that earns a confirming set, not a claim. Plain calls found the
most planted flaws, 57.2%. The finalist, seats answering with open lists of up
to eight points and no cross-review, beat today's council on recall at 0.74
times its tokens and beat plain calls on points only one seat raised.

| | Finalist: open lists of up to 8, no cross-review | Today's council | Plain, eleven calls of sixteen points |
|---|---|---|---|
| Planted flaws found | 46.8% (37.0–57.2) | 21.8% (14.5–29.5) | 57.2% (43.2–70.5) |
| Found, counting either reading of each judge | 63.1% | 39.4% | 84.1% |
| First-round points only one seat raised | 19.5% (17.8–21.4) | 29.4% (26.6–31.9) | 7.5% (6.8–8.2) |
| Of a sample of finds, passing a strict blind audit | 92.5% (80–97) | 97.5% (87–99.6) | 95% (84–99) |
| False alarms per clean run | 0.00 | 0.00 | 0.00 |
| Tokens per run | 12,368 | 16,624 | 16,687 |
| Finds that only one seat's points caught | 2 of 81 | 3 of 43 | 1 of 96 |
| Seat answers holding a single point | 17.9% | 0% | 0% |
| Flawed-version items the judges split on, left out | 17.2% | 14.7% | 24.2% |

The finalist's recall is 25.0 points above today's council's (14.9 to 36.9) and
its share of points only one seat raised is 12.0 points above plain's (10.5 to
13.6). The audit row's intervals are 95% Wilson intervals over 40 sampled finds
an arm; the others are 95% bootstraps over the 24 pieces.

- **What was compared.** The first tuning round tried ten settings of the
  council on 12 tuning pieces and put two through; a dated amendment kept only
  the first. The second round ran it against today's council (four fixed parts
  a seat, full cross-review) and plain calls, each arm running its full
  pipeline from scratch, chairman included (plain has no facts check), on all
  24 tuning pieces: flawed versions on two seeds and clean versions on one, 216
  runs. False alarms therefore rest on one seed.
- **The win rule.** Recall above today's council's and first-round lone share
  above plain's, both by paired differences whose 95% lower bounds are above
  zero, false alarms no higher than today's council's and tokens at most 1.15
  times its. The finalist met all four. Plain was cost-matched: 1.03 times the
  council's tokens on the shorter pieces and 0.95 on the longer, inside the
  0.90 to 1.10 the rules allow.
- **Not a result yet.** The finalist was picked on half of these pieces, and 24
  pieces detect a recall difference of about 14 points at 80% power. The rules
  make a win a reason to run a confirming set on new pieces, and say a setting
  must pass one before it becomes the default. The command line and the chat
  use the finalist from 19 December, ahead of that confirmation; the evals keep
  today's council as their baseline.
- **Plain found the most.** Its recall is 10.4 points above the finalist's, a
  gap the rules didn't test and smaller than these pieces can detect. The
  finalist puts down 70.5 first-round points a run, plain 176 and the council
  44: its edge over plain is in how many of its points are its own, not in how
  many flaws it finds. Today's council still has the highest share of points
  only one seat raised, at the lowest recall.
- **Lower than set 5.** Each judge read every run twice, and a flaw counts only
  when both readings of both judges raise it, because one reading swung too
  much. That lowers recall against set 5's single reading; even counting either
  reading, today's council finds 39.4% here against 44.9% on set 5's different
  pieces, so compare arms within this table, not across tests.
- **The pieces the first round didn't use.** On those 12, the recall gain over
  today's council is 23.8 points (11.3 to 40.5) and the lone-share gain over
  plain 11.4 (9.6 to 13.7).
- **Finds only one seat caught.** Of the agreed finds, 2 of 81 for the
  finalist, 3 of 43 for today's council and 1 of 96 for plain: too few to
  separate the arms, and no sign that a seat on its own catches flaws the
  others miss.
- **Single-point answers.** 17.9% of the finalist's seat answers held only one
  point, which an open list allows. The rules report this and it decides
  nothing.
- **Where it ran.** Every run and label came from Kaggle T4s. An amendment to
  finish on the Mac was written and never used, because the Mac didn't have
  the memory free. No item was left unlabelled.
- **Record.** The [pieces](../tests/fixtures/eval/tuning-v3) are public; the
  answer keys stay off the repo. [Rules and amendments](hybrid-tuning-rules.md),
  [scoring code](hybrid_tuning/round2.py),
  [full analysis output](hybrid-tuning-result.json).

### The finalist against cheaper plain calls

A tuning result: plain calls cut to nine points a call, at 0.88 times the
finalist's tokens, found more planted flaws, 50.4% against 42.4%, though the
interval on the gap crosses zero. The finalist still had the larger share of
points only one seat raised.

| | Finalist | Plain, eleven calls of nine points |
|---|---|---|
| Planted flaws found | 42.4% (33.9–51.4) | 50.4% (39.6–61.5) |
| Found, counting either reading of each judge | 63.3% | 70.0% |
| First-round points only one seat raised | 19.5% (17.8–21.4) | 11.8% (10.7–12.9) |
| Of a sample of finds, passing a strict blind audit | 85% (71–93) | 90% (77–96) |
| False alarms per clean run | 0.00 | 0.05 |
| Tokens per run | 12,368 | 10,839 |
| Finds that only one seat's points caught | 6 of 79 | 7 of 88 |
| Seat answers holding a single point | 17.9% | 0% |
| Flawed-version items the judges split on, left out | 15.8% | 17.5% |

Paired, the finalist's recall is 8.0 points below plain's (19.8 below to 4.1
above), and 6.7 below (16.5 below to 3.4 above) counting either reading; its
share of points only one seat raised is 7.8 points higher (6.1 to 9.5).
Intervals as in round two: Wilson for the audit, bootstraps over the 24 pieces
otherwise.

- **What was compared.** Plain calls ran on the same 24 tuning pieces, seeds
  and code as round two, with nine points a call instead of sixteen to bring
  their cost near the finalist's. They came in under it, 0.86 of its tokens on
  the shorter pieces and 0.92 on the longer, so round two's 0.90 to 1.10 rule
  counts this as not cost-matched; the cheaper arm still found more. The
  finalist's runs are round two's, judged again with plain's in one shuffled
  session, so drift between judging sessions can't explain the gap.
- **No rule decided it.** This was planned after round two to size a
  confirming set, and had no win rule. No confirming set is planned for now:
  whether points only one seat raised are worth having has to show in real use
  first.
- **The same runs, judged again.** The finalist's recall fell from 46.8% in
  round two to 42.4% here, and its audit from 92.5% to 85%, so compare arms
  within one table, not across them.
- **False alarms.** Counting either reading, plain had 0.22 per clean run; the
  finalist had none.
- **Where it ran.** Every run and label came from Kaggle T4s; no item was left
  unlabelled.
- **Record.** Scored with [round two's scoring functions](hybrid_tuning/round2.py)
  on its counting rules; [full analysis output](hybrid-step0-result.json).

### Asking each seat for at least three points

A tuning result: asking each seat for at least three points, up to eight, didn't
close the gap to plain calls. Its recall was 6.4 points below plain's, outside
the 3 points a stopping rule written before the run allowed, so tuning the
council's design stopped here.

| | Finalist | At least three, up to eight | Plain, eleven calls of nine points |
|---|---|---|---|
| Planted flaws found | 41.8% (33.8–50.7) | 41.3% (32.1–51.6) | 47.6% (36.9–59.0) |
| Found, counting either reading of each judge | 61.8% | 65.2% | 67.7% |
| First-round points only one seat raised | 19.5% (17.8–21.4) | 22.2% (20.2–24.2) | 11.8% (10.7–12.9) |
| Of a sample of finds, passing a strict blind audit | 95% (84–99) | 95% (84–99) | 90% (77–96) |
| False alarms per clean run | 0.00 | 0.00 | 0.00 |
| Tokens per run | 12,368 | 11,642 | 10,839 |
| Finds that only one seat's points caught | 6 of 81 | 7 of 69 | 5 of 79 |
| First-round points a run | 70.5 | 61.6 | 99.0 |
| Seat answers holding a single point | 17.9% | 0% | 0% |
| Flawed-version items the judges split on, left out | 14.2% | 18.9% | 20.0% |

Paired, the new setting's recall is 6.4 points below plain's (17.6 below to 5.2
above) and 0.6 below the finalist's (7.1 below to 6.2 above); its share of points
only one seat raised is 10.4 points above plain's (8.7 to 12.4) and 2.7 above the
finalist's (0.7 to 4.7). Intervals as in round two.

- **What was compared.** The finalist with one change, each seat's list asking
  for at least three points, on the same 24 tuning pieces and seeds; the change
  isn't in the repo's code. All three arms were judged together in one shuffled
  session; the finalist's and plain's runs are the ones above.
- **The stopping rule.** Written before the run: if the new setting's recall,
  paired against plain's, wasn't within 3 points, stop tuning the design and
  report.
- **Fewer points.** No answer held a single point any more, but a run put down
  fewer first-round points than the finalist's, and found about as many flaws.
- **False alarms.** Counting either reading, plain had 0.14 per clean run, the
  finalist 0.04 and the new setting none.
- **The finalist against plain, judged again.** Its recall is 5.8 points below
  plain's here (16.2 below to 4.6 above), against 8.0 in the session above.
- **Where it ran.** Every run and label came from Kaggle T4s; no item was left
  unlabelled.
- **Record.** Scored with [round two's scoring functions](hybrid_tuning/round2.py)
  on its counting rules; [full analysis output](hybrid-step1-result.json).

## Compute-matched test

No pre-registered claim: the plain arm used 0.81 of the council's tokens,
outside the 0.85 to 1.15 the rules allow. Descriptively, eleven plain calls to
the same model (Qwen3.5 9B) found 73.8% of the planted flaws and the council
44.9%, and the plain arm used about 19% fewer tokens.

| | Council | Plain, eleven calls |
|---|---|---|
| Planted flaws found | 44.9% (40.0–49.9) | 73.8% (68.7–78.8) |
| Of a sample of those, passing a strict blind audit | 95% (84–99) | 80% (65–90) |
| Found in the chairman's map alone | 16.9% (12.7–21.4) | 24.9% (20.2–29.7) |
| False alarms per clean run | 0.02 (0.00–0.06) | 0.02 (0.00–0.05) |
| Tokens per run | 17,034 | 13,804 |
| Points only one call raised | 27% | 9% |
| Overlap between two calls | 19% | 47% |
| Flawed-version items the judges split on, left out | 20.7% | 29.6% |

The gap is 28.9 points (22.4 to 35.1). Plain found more on 49 of the 54 pieces,
the council on 4, and one tied. The audit row's intervals are 95% Wilson
intervals over 40 sampled items an arm; the others are 95% bootstraps over the
pieces.

- **What was compared.** The council as it runs by default (facts check, eleven
  personas, cross-review, chairman) against eleven calls with one plain prompt
  and no personas, facts check or cross-review, merged by the same chairman
  code. The plain arm puts down 132 first-round points a run. The council puts
  down 44, and cross-review adds about 39 notes that can count as finds. The
  test can't say how much of the gap comes from that.
- **The judges' splits matter.** Only items both judges (Gemma 4 12B and
  gpt-oss 20B) labelled the same way count. With every split counted as missed,
  the council finds 35.6% and plain 52.4%, a gap of 16.9 points; with every
  split counted as found, 56.3% and 82.0%, a gap of 25.7. The rules didn't set
  these figures.
- **Rebuttals don't count.** A council note that only rebuts another seat isn't
  a find. Without that rule, which the map row leaves out, the council finds
  46.5% and plain 74.2%.
- **A blind audit.** Phi-4 relabelled 40 found items from each arm under a
  stricter test. Plain's passed less often, though the intervals overlap. The
  rules say not to multiply by these rates; doing it anyway, as a rough
  estimate, gives about 43% for the council and 59% for plain.
- **The judges weren't fully blind.** Seat names were removed and each run's
  points shuffled, but only the council has cross-review notes, so a judge could
  sometimes tell the arms apart.
- **Judged on another machine.** The runs were made on a Mac. An amendment
  written before set 5 was judged moved both judges and the audit to Kaggle,
  where the same model files round slightly differently. On tuning runs, 2 of
  120 labels differed from the Mac's, and both differences went against the
  plain arm.
- **Changed after the first call.** Three dated amendments did this, all before
  set 5 was judged: the length plot, a cap on the server's checkpoints, and the
  move to Kaggle. The cap started at run 32 of 432, with one piece's runs on
  both sides; a tuning run repeated under it gave identical answers. Twelve
  points a call gave a ratio of 0.92 on the tuning runs, and it stayed at twelve
  after early set 5 token totals had been seen.
- **Variety.** 27% of the council's points quote a passage no other seat quoted,
  against 9% for plain. The rules expected identical prompts to overlap more, so
  this doesn't decide anything.
- **Length.** Within set 5 the council's tokens barely rise with a piece's length
  and plain's rise slightly more, but most pieces are between 1,900 and 2,400
  tokens, so this says little about other lengths. From the short tuning pieces
  to set 5, the facts check grew from 853 to 3,679 tokens a run, which is most of
  why the ratio fell from 0.92 to 0.81.

![Scatter plot of generated tokens per run against piece length for 216 council runs and 216 plain runs. Most council runs sit higher than most plain runs, and neither arm rises steeply with length.](compute-matched-tokens.svg)

- **Retries.** Every run finished with valid answers. The plain arm needed 82
  answer retries and the council none, and their tokens are counted. Two council
  runs were interrupted; one resumed with the answers it already had, the other
  started over. One judge call ran out of room on all three passes of the first
  session, then gave its labels in the second, which the amendment allows.
- **Cost and record.** Claude Opus 5.5 planted the 270 flaws for $5.24, trial
  calls included, and Phi-4 checked each one. The set is now spent, so its
  [pieces](../tests/fixtures/eval/heldout5) are public; the answer keys stay off
  the repo. [Rules and amendments](compute-matched-rules.md),
  [hashes](compute-matched-manifest.json),
  [full analysis output](compute-matched-result.json).

## Frontier-prompt test

Claude Opus 5.5, asked to play all eleven reviewers in a single answer, found
more of set 3's planted flaws than the council, and its reviewers repeated each
other less. The same local model asked the same way did about as well as the
council, so the difference comes from the model, not from the separate calls.

| | Council, eleven calls | Opus 5.5, one call | Qwen3.5 9B, one call |
|---|---|---|---|
| Planted flaws found | 38% (28–47) | 96% (91–99) | 34% (24–44) |
| Of a sample of those, passing a strict blind audit | 87% (70–95) | 78% (66–87) | not audited |
| False alarms per clean run | 0.00 | 0.00 | 0.00 |
| Points only one reviewer raised | 21% | 42% | 22% |
| Overlap between two reviewers | 24% | 10% | 21% |
| Items the judges split on, left out | 9.0% | 9.3% | 11.9% |

The found and false-alarm rows count only the items both judges (Gemma 4 12B
and gpt-oss 20B) labelled the same way, as the rules' amendment set before any
run; the last row is the share they split on. The audit row's intervals are
95% Wilson intervals over the sampled items; the others are 95% bootstraps over
the twelve pieces, and every arm reads round one only.

- **A blind audit.** A judge from a third model family, Phi-4, relabelled 60
  of Opus's found items and 30 of the council's, drawn at random and shuffled
  with no arm shown. It counted an item only if a reader could fix the flaw
  from the point alone. Opus's sample passed less often, though the intervals
  overlap. The audit was added after the result and cannot change the rules'
  decision. Scaling the judged recall by the pass rates, an estimate the rules
  didn't set, gives roughly 75% for Opus and 33% for the council if the
  samples are typical, so the gap holds.
- **The judges and the scorer disagree on size.** Set 3's own scorer, the one
  behind its published result, gives the council 29%, Opus 35% and Qwen 25%,
  with overlapping intervals: the judges are 9, 61 and 9 points higher. With
  the scorer settling the judges' splits, 35%, 82% and 31%.
- **Not compute-matched.** The council makes eleven calls per review and each
  one-call arm makes one; Opus is a hosted frontier model, the council a 9B
  model on a laptop. Output per review: about 3.6k tokens for the council's
  round one, 8.5k for Opus and 3.5k for Qwen.
- **What the rules decided.** The council fails the recall and distinctness
  rules and passes the false-alarm rule, so the site leads with "alone, on
  your own machine" rather than with where the reviewers split, until a later
  test passes.
- **Also reported.** Quotes not found in the input: council 4.7%, Opus 0.2%,
  Qwen 5.9%. Of the flaws each arm caught, the share two or more of its
  reviewers raised: 69%, 18%, 50%. No call failed or was retried. Set 3's
  published council recall, which counts cross-review, is 35.6%.
- **Not fitted to this result.** Set 3's seat-overlap figures were published
  before this rule was written, and its thresholds come from earlier research.
  The council arm is the older council code, from before the facts check.
- **Cost and record.** The Opus arm cost $17.04. Every script, prompt and
  model file was hashed before the first call. The judges' launch script was
  re-pinned after both panel arms ran and before any judge did, to fix a
  quoting bug, and a dated amendment added the audit, pinning its script and
  model before its sample was drawn, and fixed the spend line, which had
  counted reserved cost on top of real cost: [rules](frontier-prompt-rules.md),
  [hashes](frontier-prompt-manifest.json).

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

## Held-out set 4

Twelve more pieces of kinds the council had never seen (a risk assessment, a
builder's quote, a lesson plan for cover, a wedding speech and eight more),
with 51 flaws planted blind by models as in set 3. It tested one change: a
facts check that points the seats at places where a document may contradict
itself. (A checklist pass was planned too, but wasn't ready, so its arms
didn't run.) Three seeds, Qwen3.5 9B, persona seats, with and without the
check.
Rules fixed before the run, with one amendment made before scoring:
[held-out set 4 rules](heldout-4-rules.md).
A bug meant the planting model never saw the find/replace rules for its edits; code checks and the judge model enforced them, so accepted flaws met them, except that nothing kept each edit as small as possible.

| | Without the facts check | With it |
|---|---|---|
| Contradictions caught, of 66 chances | 6 | 12 |
| All flaws caught | 12.1% (5.3 to 19.4) | 19.7% (12.5 to 27.1) |
| Seat false alarms per clean run | 0.83 | 0.67 |

What the rules say:

- **Below the bar.** The check needed 8 more contradictions to count as a
  win. It found 6 more, all from one piece (an FAQ page); on the other
  eleven, gains and losses cancelled out.
- **No harm.** False alarms and every other kind of flaw stayed within
  their limits.
- **On by default, no claim.** Set 4's rules leave a check below the bar
  off. A decision made before scoring turns it on anyway when it does no
  harm, with no claim on the site (see the seventh amendment). On the
  tuning set it caught 41 of 45 contradictions, against 34 without it.

What the scorer misses: it counts a flaw as found when a point names the
changed text and uses a word that fits the kind of flaw. Two other models
(gpt-oss-20b and Gemma 4 12B) read every point on the flaws it missed.
Across both arms, the two models agree the seats raised 29 of the 50 unbacked claims the
scorer missed, so for
that kind the counts run low. On contradictions they disagree too much to
settle it: by their reading the check's gain is between 3 and 9. The results
stand as scored, and a better scorer for unbacked claims goes into set 5's
rules.

Every result by kind, tier, format and piece: [held-out set 4](heldout-4.md).

Run it yourself: `uv run council eval --heldout heldout4 --seats personas`,
and add `--leads` for the facts check (the answer keys stay private, so
scoring needs them).

## Held-out set 3

Twelve pieces of kinds the council had never seen (meeting minutes, a letter
to parents, a club's deck, a cover letter, a walking weekend's itinerary and
seven more), in Word, PDF, PowerPoint, text, Markdown and HTML. The 59 flaws
were planted blind by one model and judged by a second, not written by a
person; nobody read them before the runs. Three seeds, Qwen3.5 9B, the same
three seat sets as set 2. Rules fixed before the run:
[held-out set 3 rules](heldout-3-rules.md).

| | Personas | Generic | Mixed |
|---|---|---|---|
| The whole council | 35.6% (25.0 to 46.1) | 45.6% (36.7 to 55.0) | 41.8% (33.2 to 50.7) |
| Of the flaws caught in round one, caught by two or more seats | 69% | 66% | 61% |
| Seat false alarms per clean run | 1.00 (0.39 to 1.67) | 1.83 (0.83 to 2.97) | 1.42 (0.81 to 2.08) |

What the rules say:

- **Tie.** The three intervals overlap, so personas stay the default.
- **Text checks.** They caught nothing the seats didn't, and raised no false
  alarms.
- **Tiers.** Recall didn't fall tier by tier. Personas caught judgment flaws,
  meant to be the hardest, most often (76.2%) and inference flaws least
  (13.9%), so the tiers don't rank difficulty the way they were meant to.
- **PDF.** Personas caught 17.8% on the three PDFs, below the interval, so
  the PDF loader gets another look and the site makes no PDF claim.

On the tuning set, scored the same way, personas catch 91.5% (85.9 to 96.1).
The gap is the point of a held-out set: recall falls on kinds of document
the council wasn't tuned on. Contradictions fell most (personas caught 17.6%
of 102 chances), and most misses were never raised by any seat, rather than
raised and missed by the scorer.

Run it yourself: `uv run council eval --heldout heldout3 --seats personas`
(the answer keys stay private, so scoring needs them).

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
