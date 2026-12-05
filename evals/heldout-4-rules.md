# Held-out set 4: decision rules

Committed before any flaw was planted in set 4 and before any run. They
don't change after the results arrive. Set 4 decides whether the facts check
and the checklist pass become defaults, on documents nothing was tuned on.

## The set

Twelve pieces of kinds the council has never seen in tuning or in sets 1
to 3, each with a clean and a flawed version:

| Piece | Format |
|---|---|
| A risk assessment for a community street party, with a hazards table | .docx (Word) |
| A safe-use procedure for a makerspace laser cutter | .docx (Word) |
| A primary school pupil's end-of-year report | .docx (Word) |
| A community garden's annual budget report, with tables | .pdf (Word, Save as PDF) |
| A builder's written quote for a kitchen refit | .pdf (Word, Save as PDF) |
| A secondary-school science lesson plan for cover | .pdf (Word, Save as PDF) |
| A cleaning company's sales deck, with speaker notes | .pptx (PowerPoint) |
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

The mix of kinds is fixed here, to match set 3's 59 flaws (34
contradictions, 9 unbacked claims, 7 missing essentials, 4 broken links,
3 unnecessary sections, 2 unverifiable numbers) scaled to 60 and rounded:
35, 9, 7, 4, 3 and 2. Each piece's kinds are below; the models choose
the flaw within each kind, and its tier. Each piece also needs at least one
tier 2 contradiction with far-apart halves, one tier 3 and one tier 4 flaw.
A slot that no proposal fills in five rounds stays empty, and the piece is
reported short; no slot changes kind.

The planter reads this block:

```kinds
risk     contradiction contradiction contradiction missing_essentials unbacked_claim
laser    contradiction contradiction contradiction missing_essentials unbacked_claim
report   contradiction contradiction contradiction unbacked_claim unnecessary_section
garden   contradiction contradiction contradiction unverifiable_number unbacked_claim
quote    contradiction contradiction contradiction missing_essentials broken_link
lesson   contradiction contradiction contradiction missing_essentials unbacked_claim
pitch    contradiction contradiction contradiction unbacked_claim unverifiable_number
cottage  contradiction contradiction contradiction missing_essentials broken_link
faq      contradiction contradiction contradiction broken_link unbacked_claim
speech   contradiction contradiction contradiction unnecessary_section unbacked_claim
talk     contradiction contradiction contradiction missing_essentials broken_link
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
  Between this file's commit and that one, only the checklist pass, its
  flag and its tests may change; a check of the diff runs before the first
  run and stops it otherwise.
- Seats: the default seat set (personas). Seeds 101, 202 and 303.
  12 pieces x 2 versions x 3 seeds = 72 runs per arm.
- Qwen3.5 9B (Q6_K) on this Mac with the server settings in
  scripts/serve.sh. The arms run one after another on the same machine and
  server, in the order above, with no other model job between them.
- Scoring: the scorer at this file's commit, for every arm.

## Used exactly once

Set 3's rules apply unchanged: each run happens once, a run stopped by
something outside the council is finished with `--resume` and listed,
nothing changes after the first run starts, nobody reads runs or reports
before all arms are scored, and afterwards set 4 is spent.

## Terms

As in set 3's rules (council recall, seats-only recall, the interval, seat
false alarms, tier recall). Also:

- **Kind recall** pools every flaw of a kind across the pieces and seeds:
  chances are flaws x 3 seeds (105 for contradictions, 21 for missing
  essentials).
- **Seed spread** of seat false alarms is the highest seed's false alarms
  per clean run minus the lowest's, in the baseline arm.
- **Paired difference** of an arm against baseline is each piece's
  difference in recall of the kind, averaged over pieces, with a 95%
  bootstrap interval resampling pieces (10,000 resamples).

## The rules

1. **Facts check.** It becomes the default if, against baseline, all hold:
   contradiction recall is higher by at least 11 of 105 chances and the
   paired difference's interval lies above zero; seat false alarms per clean
   run are not above baseline's by more than the seed spread; no other kind
   loses more than 3 chances; overall council recall is not lower.
2. **Checklist.** It becomes the default if, against baseline, all hold:
   missing-essentials recall is higher by at least 5 of 21 chances; the
   same false-alarm, other-kind and overall conditions as rule 1.
3. **Both.** If both pass alone, both become the default only if the Both
   arm also meets rules 1 and 2 against baseline. If it doesn't, only the
   one with more chances gained on its own kind does.
4. **Failure is a result.** A fix that fails stays off, and the report says
   which condition failed. It is not retuned and re-measured on set 4.
5. **Reporting.** Every arm's council recall, seats-only recall, kind and
   tier recall, format recall and false alarms go on the evals page. A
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
