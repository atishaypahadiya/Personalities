# Eval 2026-11-28

4 of 4 runs scored. Seeds 101. Seats: the control, one plain reviewer prompt in every seat. Server: qwen3.5-9b Q6_K, 4 slots × 24576 context.

Means over seeds, then ± standard deviation and the range.

## Flawed and weak versions

Same flaws is how far two seats' catches overlap (pairs where either caught one); word overlap is the older, rougher measure.

| Work | Council recall | Round-one recall | Kept in the map | Weakness rated serious | Same flaws | Same top weakness | Word overlap |
|---|---|---|---|---|---|---|---|
| async-flawed | 100% | 80% | 60% | 0% | 0.46 | 36% | 0.1 |
| ledger-flawed | 80% | 80% | 75% | 18% | 0.36 | 82% | 0.1 |

## Clean versions

| Work | False alarms | Weakness rated minor | Weakness rated serious | Same top weakness | Word overlap |
|---|---|---|---|---|---|
| async-clean | 3 | 18% | 0% | 46% | 0.1 |
| ledger-clean | 4 | 0% | 18% | 36% | 0.1 |

## Seats

Recall is over the flawed versions; the rest are over the clean ones, where a false alarm is a planted problem reported where it had been fixed, and made-up problems add serious ratings and quotes that aren't in the work.

| Seat | Recall (flawed) | False alarms (clean) | Made-up problems (clean) |
|---|---|---|---|
| Generic reviewer 1 | 40% ± 20% (20%-60%) | 0 ± 0 (0-0) | 0.5 ± 0.5 (0-1) |
| Generic reviewer 2 | 30% ± 10% (20%-40%) | 0.5 ± 0.5 (0-1) | 1 ± 1 (0-2) |
| Generic reviewer 3 | 20% ± 0% (20%-20%) | 1 ± 0 (1-1) | 1 ± 0 (1-1) |
| Generic reviewer 4 | 10% ± 10% (0%-20%) | 0.5 ± 0.5 (0-1) | 0.5 ± 0.5 (0-1) |
| Generic reviewer 5 | 40% ± 20% (20%-60%) | 0 ± 0 (0-0) | 0.5 ± 0.5 (0-1) |
| Generic reviewer 6 | 30% ± 10% (20%-40%) | 0 ± 0 (0-0) | 0 ± 0 (0-0) |
| Generic reviewer 7 | 30% ± 10% (20%-40%) | 0 ± 0 (0-0) | 1 ± 1 (0-2) |
| Generic reviewer 8 | 50% ± 10% (40%-60%) | 1 ± 0 (1-1) | 1 ± 0 (1-1) |
| Generic reviewer 9 | 20% ± 20% (0%-40%) | 0 ± 0 (0-0) | 0 ± 0 (0-0) |
| Generic reviewer 10 | 30% ± 10% (20%-40%) | 0.5 ± 0.5 (0-1) | 0.5 ± 0.5 (0-1) |
| Generic reviewer 11 | 30% ± 10% (20%-40%) | 0 ± 0 (0-0) | 0.5 ± 0.5 (0-1) |

## Agreement

- Strong (clean) work: critics rated their weakness minor 9% ± 9% (0%-18%) of the time.
- False consensus: none found.

## Planted flaws

How many seats found each flaw in round one, per seed.

| Work | Flaw | Seats finding it |
|---|---|---|
| async-flawed | number | 0 |
| async-flawed | still-meeting | 1 |
| async-flawed | everyone-wants | 3 |
| async-flawed | history | 9 |
| async-flawed | template-link | 1 |
| ledger-flawed | number | 3 |
| ledger-flawed | pricing | 0 |
| ledger-flawed | most-trusted | 9 |
| ledger-flawed | marathons | 4 |
| ledger-flawed | call-link | 3 |

## Caught by no seat

In either round, with the seeds where that happened.

- ledger-flawed: pricing (seeds 101)
