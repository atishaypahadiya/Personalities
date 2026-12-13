# Compute-matched test: rules (9 December 2026)

Approved by the owner on 9 December 2026 with the changes below, and committed before set 5 is
built. Every script, prompt, model file and the arm-order file are hashed before the first call.

## Settled with the owner

- 54 pieces.
- Seeds 101 and 202; a Phi-4 strict audit of 40 items per arm (reported only); a note or map
  line that only reports or rebuts another seat's claim does not count as raising it; if no N
  reaches the 15% band on the tuning set, the test stops before set 5 is used and the owner
  decides; the chairman's input is capped the same way in both arms.
- Planting: Claude Opus 5.5 with thinking plants set 5's flaws, capped at $30; if the cap would be
  hit, planting stops and the owner decides. Phi-4 checks each planted flaw locally; gpt-oss does
  not check.

## The question

Do the council's personas plus cross-review find more of the planted flaws than plain sampling
plus the same merge, at equal cost?

## Material

Set 5: 54 fresh pieces, each with a clean and a flawed version, built and frozen before any arm
runs. Flaws are planted blind by one model and checked by a second, as in sets 3 and 4, with
set 4's planting prompt (five flaws a piece, its kinds and tiers). The planting model is from a family
other than Qwen, Gemma and gpt-oss: Claude Opus 5.5 (`claude-opus-5-5`, adaptive thinking)
through Anthropic's API plants every flaw, spend capped at $30; if the next call could pass the
cap, planting stops and the owner decides. Phi-4 (Q4_K, local, reasoning off) checks each
planted flaw in place of set 4's checker; gpt-oss does not check. The actual planting spend is
reported with the result. No one reads set 5 before both arms are scored. It serves this test only.

## Arms

- **Council.** The default review, unchanged: the facts check, eleven persona seats at their
  own temperatures, cross-review, and the chairman.
- **Plain.** Eleven independent calls of council/cards.py's control prompt plus one length line,
  "Give at least N separate points.", with no personas, facts check or cross-review, merged by
  the same chairman code. Plain call k uses persona seat k's temperature.
- **Chairman input:** in both arms the chairman reads what the council's code gives it today;
  if an input would exceed the chairman's slot, the same cut applies in both arms (the council's
  existing cut), and the number of cut runs is reported per arm.
- Both arms: same model file and server build (hashes pinned); seeds 101 and 202; per-call
  seed = run seed + seat index; an invalid answer's retry moves to seed + 1.

## Choosing N (before set 5, tuning set only)

- Material: the tuning set (v2), flawed and clean versions, seed 101.
- The council's figure: the mean total generated tokens per run of fresh council runs of those
  pieces on the frozen code and model.
- N is tried at 3, 5, 7, 9 and 12. For each, the plain arm runs on the same pieces and seed, and
  its mean tokens per run is divided by the council's. The chosen N gives the ratio closest to 1
  within 0.85 to 1.15; a tie goes to the smaller N. Recall is not computed for these runs.

## Cost match

Tokens per run are all generated tokens over every call of the run: the facts check (council),
every seat call, cross-review (council), the chairman and its repair, thinking included, and
retried calls included. The plain-to-council ratio over set 5 is reported. **Outside 0.85 to
1.15, the result is published as not cost-matched, no claim is made, and the rule below is not
applied.**

## Scores

- **What the judges see:** per run, one numbered list of everything the run outputs (round-one
  points, cross-review notes and the chairman's map), seat names removed, shuffled with a fixed
  seed (20261209 plus the run's index in the order file) before judging. The facts check's
  leads are not scored. Only the council has cross-review notes; shuffling reduces, but does
  not remove, this arm leakage, and the result says so.
- **Recall and false alarms per clean run (primary):** Gemma 4 12B and gpt-oss 20B with the
  frontier test's judge prompt and settings, each labelling every (run, planted problem) as
  raised or not. Agreed items only; the contested share is reported per arm. A problem counts
  once per run however many lines raise it.
- **Paired recall difference (council minus plain):** per piece, averaged over the valid seeds
  and both versions, with a paired 95% bootstrap interval over pieces (10,000 resamples).
- **Reported, not deciding:** distinctness on round-one spans (lone share, pairwise overlap,
  unfound share), as in the frontier test, where identical plain prompts are expected to
  overlap more by construction; recall of the chairman's map alone; the Phi-4 strict audit
  (40 agreed-found items per arm, seed 20261209, shuffled, blind; nothing multiplied); tokens per
  arm and per stage.

## The rule

Applied only when the cost ratio is within 0.85 to 1.15. The council passes only if both hold:

1. The paired 95% lower bound on (council recall minus plain recall) is above zero.
2. Its false alarms per clean run (judged primary, point estimate) are no higher than the plain
   arm's.

Otherwise the evals page says the personas and cross-review did not beat plain sampling plus
merge at equal cost.

## Power

Per-piece recall SD is about 17.7 points (from the frontier test's intervals). At 54 pieces, with
80% power and a per-piece correlation of 0.3, the smallest true gain detected is about 8 points
(about 7 at 0.45).

## Running it

- **Order:** within each piece, which arm runs first is drawn with seed 20261209 and written to
  an order file, committed and hashed before the first call.
- **Paging:** free memory and swap activity are logged every 10 s. Before each call, if swap
  activity over the last 30 s averaged above 10 MB/s, the call waits until it falls below. A call
  cut short by paging reruns at the same seed and isn't counted as a retry.
- **Failures:** a call failing outside the arm is retried at most twice; an invalid answer gets
  one retry at seed + 1, and a cut-off answer also doubles its output limit.
- **Valid runs and drops:** a run is valid when every call returned a valid answer. A piece
  needs at least one valid seed for each version in both arms, or it is dropped from both arms;
  a version with one valid seed uses it. The bootstrap runs over the pieces left, and n is
  reported.
- Each arm runs once and every retry is listed. Nothing changes after the first call. No one
  reads answers before both arms are scored.

## Amendment, 9 December 2026, before any tuning run: the plain arm's answers

The rules above didn't say what a plain call's answer looks like. The council's round-one answer
has four fixed parts, which caps a plain run at about half the council's tokens whatever N is, so
no N could be cost-matched.

- Each plain call returns exactly N fields, "Point 1" to "Point N", each a quote and a point,
  shaped like a round-one field. The prompt keeps "Give at least N separate points."
- The chairman code is unchanged; plain points reach it as round-one points.
- For each candidate N, the chairman's input must fit its context with no truncation in either
  arm on the tuning runs. An N that would truncate is excluded before the token-ratio choice.
- N, the token ratio and the chairman's input size are reported before any set 5 run.

## Amendment, 9 December 2026, before any set 5 run: seeds

Each call's seed is the run seed offset by its seat's card ID (the council's existing scheme), not by seat index; the scheme is identical in both arms.

## Amendment, 10 December 2026, during the set 5 runs, before any scoring: N and tokens against length

N stays 12. If the set 5 ratio is outside 0.85 to 1.15, the Cost match section applies as written.

Each set 5 run's tokens, counted as under Cost match, are recorded against its piece's length: the tokens of the piece as loaded, digest lines included, before any cut (`input.original_tokens` in the run record). The write-up shows council tokens per run against piece length, with plain tokens alongside, so a reader can see whether a gap comes from council cost growing with document size. It is reported only and changes no arm, call or rule, but it breaks "Nothing changes after the first call". It was added after 7 of the 432 runs, whose token totals had been seen; no piece lengths had been looked at.

## Amendment, 10 December 2026, during the set 5 runs, before any scoring: checkpoint cap

The server's memory use kept swap activity above the paging limit even after a reboot, so set 5 calls kept waiting. From the server restart that follows this amendment, the server keeps at most 8 context checkpoints per slot (`--ctx-checkpoints 8`) instead of the default 32; every other flag, the model and the binary are unchanged. The cap changes no prompt, seed, sampling setting, model or binary. A later call may then recompute a prompt start it would have reused, which need not give identical answers, so answers and generated-token counts (the cost-match metric) can shift slightly; how tokens are counted does not change. Only the council has cross-review, so the shift need not be even across arms; reused prompt tokens per call are reported per arm. Because the arm order was drawn at random, runs on both sides of the switch come from both arms; the first run on the capped server is reported by its order-file index, along with any piece whose runs fall on both sides. Before set 5 resumes, one finished tuning run is rerun on the capped server and compared with its stored answers; the result is reported.

This breaks "Nothing changes after the first call".

## Amendment, 13 December 2026, after the set 5 runs, before any judging: the judges run on Kaggle

Set 5's 432 runs finished on the Mac on 12 December. Their token totals had been seen; no judge had labelled any of them. The judges need more free memory than the Mac has while in use, so Gemma, gpt-oss and the Phi-4 audit run on Kaggle (GPU T4 x2) instead, for both arms. No label of set 5 comes from the Mac.

- **Unchanged:** the model files (checked by hash), the llama.cpp commit, the prompts, answer format, seeds and sampling settings, what the judges see and how labels are counted. Slots and context per slot are: 4 slots of 24,576 tokens for Gemma and gpt-oss, 1 of 7,168 for Phi-4.
- **Changed:** llama.cpp is built for CUDA instead of Metal, with every layer on the GPU. Gemma and gpt-oss run at the same time, one per GPU and port, then Phi-4. The build's hash and each model's full launch command are in `evals/compute-matched-manifest.json`.
- **Effect:** CUDA and Metal round differently, so some labels can differ from what the Mac would have given. Each judge labels both arms with the same build on the same kind of machine, so the comparison between arms isn't split across the two.
- **Failed calls:** a judge's call that fails is tried again, in up to three passes per session. Nothing is scored while any item lacks a label. If an item still fails in a second session, judging stops, and what happens to it is set by a dated amendment before anything is scored.
- **First, a tuning test:** the same code judges 12 tuning runs on Kaggle. Set 5 is judged only if that needs no change to what the judges see or how labels are counted, and if each judge gives at least 54 of the 60 items the label it gave them on the Mac. The agreement is reported.
- **Answer keys:** set 5's keys and runs go to Kaggle in a private dataset. After scoring, it is deleted with the judging notebook and its saved labels. Scoring runs on the Mac.

This breaks "Nothing changes after the first call".
