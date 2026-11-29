# Eval 2026-11-28

4 of 4 runs scored. Seeds 101. Seats: the persona council. Server: qwen3.5-9b Q6_K, 4 slots × 24576 context.

Means over seeds, then ± standard deviation and the range.

## Flawed and weak versions

Same flaws is how far two seats' catches overlap (pairs where either caught one); word overlap is the older, rougher measure.

| Work | Council recall | Round-one recall | Kept in the map | Weakness rated serious | Same flaws | Same top weakness | Word overlap |
|---|---|---|---|---|---|---|---|
| async-flawed | 60% | 60% | 67% | 20% | 0.41 | 30% | 0.06 |
| ledger-flawed | 80% | 80% | 100% | 50% | 0.09 | 30% | 0.05 |

## Clean versions

| Work | False alarms | Weakness rated minor | Weakness rated serious | Same top weakness | Word overlap |
|---|---|---|---|---|---|
| async-clean | 3 | 0% | 10% | 30% | 0.06 |
| ledger-clean | 4 | 0% | 40% | 30% | 0.05 |

## Seats

Recall is over the flawed versions; the rest are over the clean ones, where a false alarm is a planted problem reported where it had been fixed, and made-up problems add serious ratings and quotes that aren't in the work.

| Seat | Recall (flawed) | False alarms (clean) | Made-up problems (clean) |
|---|---|---|---|
| The Ruthless Prioritizer | 20% ± 0% (20%-20%) | 0.5 ± 0.5 (0-1) | 0.5 ± 0.5 (0-1) |
| The Technical Skeptic | 30% ± 10% (20%-40%) | 0 ± 0 (0-0) | 0.5 ± 0.5 (0-1) |
| The Taste and Standards Enforcer | 10% ± 10% (0%-20%) | 0.5 ± 0.5 (0-1) | 1 ± 0 (1-1) |
| The Outside Observer | 50% ± 10% (40%-60%) | 0.5 ± 0.5 (0-1) | 0.5 ± 0.5 (0-1) |
| The Implementation Realist | 0% ± 0% (0%-0%) | 0 ± 0 (0-0) | 0.5 ± 0.5 (0-1) |
| The Attacker | 20% ± 0% (20%-20%) | 0 ± 0 (0-0) | 0.5 ± 0.5 (0-1) |
| The Long-horizon Thinker | 10% ± 10% (0%-20%) | 0.5 ± 0.5 (0-1) | 0.5 ± 0.5 (0-1) |
| The First-Principles Questioner | 40% ± 20% (20%-60%) | 0.5 ± 0.5 (0-1) | 1 ± 1 (0-2) |
| The Evidence and Honesty Auditor | 40% ± 0% (40%-40%) | 0.5 ± 0.5 (0-1) | 1 ± 1 (0-2) |
| The Simplicity Maximalist | 10% ± 10% (0%-20%) | 0.5 ± 0.5 (0-1) | 0.5 ± 0.5 (0-1) |
| The Advocate | 0% ± 0% (0%-0%) | 0 ± 0 (0-0) | 0 ± 0 (0-0) |

## Agreement

- Strong (clean) work: critics rated their weakness minor 0% ± 0% (0%-0%) of the time.
- Made-up problems on clean work, The Technical Skeptic: 0.5 ± 0.5 (0-1) per run.
- Made-up problems on clean work, The Advocate: 0 ± 0 (0-0) per run.
- False consensus: none found.

## Planted flaws

How many seats found each flaw in round one, per seed.

| Work | Flaw | Seats finding it |
|---|---|---|
| async-flawed | number | 2 |
| async-flawed | still-meeting | 0 |
| async-flawed | everyone-wants | 2 |
| async-flawed | history | 8 |
| async-flawed | template-link | 0 |
| ledger-flawed | number | 3 |
| ledger-flawed | pricing | 0 |
| ledger-flawed | most-trusted | 4 |
| ledger-flawed | marathons | 3 |
| ledger-flawed | call-link | 1 |

## Caught by no seat

In either round, with the seeds where that happened.

- async-flawed: still-meeting (seeds 101)
- async-flawed: template-link (seeds 101)
- ledger-flawed: pricing (seeds 101)
