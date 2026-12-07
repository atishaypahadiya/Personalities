# Held-out set 4: full results

Baseline is the persona council as frozen for set 4; facts is the same council
with the facts check on. Seeds 101, 202 and 303, Qwen3.5 9B on Kaggle T4s.
Intervals are 95% bootstrap intervals over the twelve pieces (10,000
resamples), with seeds averaged per piece first. Rules:
[held-out set 4 rules](heldout-4-rules.md).

| | Baseline | Facts |
|---|---|---|
| The whole council | 12.1% (5.3 to 19.4) | 19.7% (12.5 to 27.1) |
| Seats only | 12.1% (5.3 to 19.4) | 19.7% (12.5 to 27.1) |
| Before cross-review (round one) | 10.5% (4.4 to 17.1) | 17.8% (10.8 to 25.1) |
| Seat false alarms per clean run | 0.83 (0.42 to 1.31) | 0.67 (0.36 to 1.06) |
| Text-check false alarms per clean run | 0.00 | 0.00 |

## By kind of flaw

Caught by the council, over all three seeds.

| | Baseline | Facts |
|---|---|---|
| Contradiction | 6 of 66 | 12 of 66 |
| Something essential missing | 1 of 39 | 5 of 39 |
| Unbacked claim | 1 of 27 | 3 of 27 |
| Link that goes nowhere | 2 of 9 | 3 of 9 |
| Section that doesn't belong | 7 of 9 | 6 of 9 |
| Number with no source | 0 of 3 | 1 of 3 |

## By tier

| | Baseline | Facts |
|---|---|---|
| 1 surface | 2 of 24 | 4 of 24 |
| 2 cross-reference | 6 of 45 | 9 of 45 |
| 3 inference | 1 of 33 | 6 of 33 |
| 4 judgment | 8 of 51 | 11 of 51 |

## By format

Council recall, seeds averaged per piece, then pieces.

| | Baseline | Facts |
|---|---|---|
| .docx (3 pieces) | 12.8% | 13.3% |
| .pdf (3 pieces) | 5.6% | 15.6% |
| .pptx (1 piece) | 0.0% | 8.3% |
| .html (2 pieces) | 16.7% | 36.7% |
| .txt (2 pieces) | 20.0% | 30.0% |
| .md (1 piece) | 16.7% | 8.3% |

## Contradictions per piece

| | Baseline | Facts |
|---|---|---|
| Cottage booking terms | 3 of 6 | 3 of 6 |
| Dog-walking FAQ | 0 of 6 | 6 of 6 |
| Garden budget report | 0 of 9 | 0 of 9 |
| Laser cutter procedure | 0 of 3 | 0 of 3 |
| Lesson plan | 0 of 6 | 0 of 6 |
| Sales deck | 0 of 9 | 1 of 9 |
| Press release | 0 of 3 | 0 of 3 |
| Kitchen quote | 0 of 6 | 1 of 6 |
| Pupil's report | 0 of 3 | 0 of 3 |
| Street party risk assessment | 2 of 6 | 1 of 6 |
| Wedding speech | 1 of 3 | 0 of 3 |
| Talk proposal | 0 of 6 | 0 of 6 |
