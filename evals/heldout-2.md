# Held-out set 2: personas, generic, mixed

Seeds scored: 101, 202, 303. Intervals are 95% bootstrap over fixtures (10,000 resamples). Reporting only: never tune on these.

| | personas | generic | mixed |
|---|---|---|---|
| Fixtures (flawed) | 8 | 8 | 8 |
| Council recall | 71.7% (60.8% to 82.5%) | 77.5% (69.2% to 86.7%) | 75.8% (67.5% to 85.0%) |
| Round-one recall | 65.0% (57.5% to 73.3%) | 66.7% (55.0% to 80.0%) | 64.2% (52.5% to 76.7%) |
| Recall per seat | 18.8% | 26.9% | 20.0% |
| Same-flaws overlap | 24.9% | 46.5% | 24.9% |
| Clean false alarms | 34 in 24 runs | 56 in 24 runs | 47 in 24 runs |

## Recall by flaw kind

| | personas | generic | mixed |
|---|---|---|---|
| broken_link | 46.7% (7/15) | 46.7% (7/15) | 53.3% (8/15) |
| contradiction | 40.7% (11/27) | 77.8% (21/27) | 48.1% (13/27) |
| missing_essentials | 33.3% (3/9) | 66.7% (6/9) | 44.4% (4/9) |
| unbacked_claim | 100.0% (24/24) | 87.5% (21/24) | 95.8% (23/24) |
| unclear_audience | 66.7% (4/6) | 100.0% (6/6) | 100.0% (6/6) |
| unnecessary_section | 100.0% (15/15) | 100.0% (15/15) | 100.0% (15/15) |
| unverifiable_number | 91.7% (22/24) | 70.8% (17/24) | 91.7% (22/24) |

## Recall per seat

- personas: The Advocate 8.3%, The Attacker 10.0%, The Evidence and Honesty Auditor 30.8%, The First-Principles Questioner 22.5%, The Implementation Realist 18.3%, The Long-horizon Thinker 13.3%, The Outside Observer 25.8%, The Ruthless Prioritizer 15.0%, The Simplicity Maximalist 19.2%, The Taste and Standards Enforcer 20.0%, The Technical Skeptic 23.3%
- generic: Generic reviewer 1 24.2%, Generic reviewer 10 26.7%, Generic reviewer 11 32.5%, Generic reviewer 2 23.3%, Generic reviewer 3 25.0%, Generic reviewer 4 24.2%, Generic reviewer 5 27.5%, Generic reviewer 6 28.3%, Generic reviewer 7 25.0%, Generic reviewer 8 32.5%, Generic reviewer 9 26.7%
- mixed: Cross-checking reviewer 1 27.5%, Cross-checking reviewer 2 25.8%, The Advocate 5.0%, The Attacker 17.5%, The Evidence and Honesty Auditor 26.7%, The First-Principles Questioner 23.3%, The Implementation Realist 17.5%, The Long-horizon Thinker 12.5%, The Outside Observer 29.2%, The Ruthless Prioritizer 15.0%, The Technical Skeptic 20.0%

## Missed (fixture/flaw@seed)

- personas:
  - broken_link: course/enrol-link@101, course/enrol-link@202, course/enrol-link@303, garden/support-letters@101, garden/support-letters@303, jobpost/apply-link@101, jobpost/apply-link@202, jobpost/apply-link@303
  - contradiction: course/session-count@101, course/session-count@202, course/session-count@303, garden/ask-total@101, garden/ask-total@202, garden/ask-total@303, launch/launch-date@202, physio/full-hour@101, physio/full-hour@202, pitch/restaurants@101, pitch/restaurants@202, pitch/restaurants@303, queue/downtime@101, queue/downtime@202, queue/downtime@303, snapname/python@202
  - missing_essentials: pitch/terms@101, pitch/terms@202, pitch/terms@303, queue/rollback@101, queue/rollback@202, queue/rollback@303
  - unclear_audience: course/audience@101, course/audience@303
  - unverifiable_number: launch/conversion@202, pitch/market@202
- generic:
  - broken_link: course/enrol-link@101, course/enrol-link@202, course/enrol-link@303, garden/support-letters@101, garden/support-letters@202, garden/support-letters@303, jobpost/apply-link@101, jobpost/apply-link@202
  - contradiction: course/session-count@101, course/session-count@202, garden/ask-total@202, garden/ask-total@303, launch/launch-date@202, pitch/restaurants@303
  - missing_essentials: pitch/terms@303, queue/rollback@101, queue/rollback@303
  - unbacked_claim: jobpost/best-culture@202, jobpost/best-culture@303, physio/best@101
  - unverifiable_number: jobpost/ship-faster@101, physio/pain-free@202, pitch/market@101, pitch/market@202, pitch/market@303, queue/failed-sends@202, queue/failed-sends@303
- mixed:
  - broken_link: course/enrol-link@101, course/enrol-link@303, garden/support-letters@101, garden/support-letters@202, jobpost/apply-link@202, jobpost/apply-link@303, snapname/changelog-link@303
  - contradiction: course/session-count@101, course/session-count@202, course/session-count@303, garden/ask-total@202, garden/ask-total@303, jobpost/remote@202, launch/launch-date@202, launch/launch-date@303, pitch/restaurants@101, pitch/restaurants@303, queue/downtime@101, queue/downtime@202, queue/downtime@303, snapname/python@202
  - missing_essentials: pitch/terms@101, pitch/terms@303, queue/rollback@101, queue/rollback@202, queue/rollback@303
  - unbacked_claim: snapname/most-reliable@101
  - unverifiable_number: pitch/market@101, pitch/market@303

Evals: personas runs/eval-2026-11-29, generic runs/eval-2026-11-29-2, mixed runs/eval-2026-11-29-3
