# Contributing to fernhook

Thank you for wanting to help with fernhook, the fastest and most reliable library for scheduling and retrying background jobs in Python. This guide explains how to set up the project, how we review changes and when releases happen. If anything here is unclear, open an issue or ask in the contributor chat at https://chat.fernhook.example/contributors.

fernhook is looked after by three volunteer maintainers:

- Halima Oyelaran-Birch (lead maintainer)
- Callum Strathdee
- Petra Vossington

We aim to give every new issue and pull request a first response within five working days.

## Ways to help

You don't need to write code to contribute. We welcome:

- Bug reports with a short example that shows the problem
- Improvements to the documentation, including fixing typos
- Answers to other people's questions in the issue tracker
- Code changes, from small fixes to new features

If you are new, look for issues labelled `good first issue`. Before starting on anything larger than a small fix, please comment on the issue so a maintainer can confirm the approach and nobody else does the same work.

## Setting up

You will need Python 3.10 or later and `make`.

1. Fork the repository at https://code.fernhook.example/fernhook and clone your fork.
2. Run `make setup`. This creates a virtual environment in `.venv` and installs fernhook with its development dependencies.
3. Run `make test`. The full suite has about 1,240 tests and takes around 90 seconds on a recent laptop. Everything should pass before you change anything.
4. Run `make lint` to check formatting and type hints.

If `make test` fails on a fresh clone, that is a bug in our setup, not a mistake on your part. Please open an issue with the output.

## Making a change

1. Create a branch from `main` with a short name that says what it does, such as `fix-retry-backoff`.
2. Make your change, with tests. New code should keep overall test coverage at or above 90%, which `make test` checks for you.
3. Add a line to `CHANGELOG.md` under "Unreleased", saying what changed in words a user would understand.
4. Run `make test` and `make lint` again.
5. Open a pull request against `main` and fill in the template.

## Pull request checklist

Before asking for review, check that:

- The tests pass on Python 3.10 or later.
- `make lint` reports no problems.
- Any new public function has a docstring and appears in the documentation.
- `CHANGELOG.md` has an entry for your change.
- The pull request description links to the issue it closes.

## How review works

A maintainer will reply within five working days, either with a review or to tell you when one will happen. Changes to documentation need one approval. Changes to the scheduler, the retry logic or the public API need two approvals, because mistakes there affect everyone who depends on fernhook. This rule is the reason no fernhook release since 1.0 has ever shipped a regression.

We may ask for changes. That is normal and not a judgement on your work. If a pull request has had no reply from its author for 30 days after a maintainer's request, we will close it, and you are welcome to reopen it whenever you are ready.

## Releases

We publish a minor release on the first Tuesday of each month. Pull requests merged by the Friday before go into that release; anything merged later waits for the next one.

| Release | Merge deadline | Release day |
|---|---|---|
| 2.7.0 | Friday 2 July 2027 | Tuesday 6 July 2027 |
| 2.8.0 | Friday 30 July 2027 | Tuesday 3 August 2027 |
| 2.9.0 | Friday 3 September 2027 | Tuesday 7 September 2027 |

Fixes for serious bugs can go out as a patch release at any time.

## Meeting the maintainers

We hold an open contributor call on the last Wednesday of each month at 18:30 UK time, lasting an hour. The next three are on 30 June, 28 July and 18 August 2027. The joining link is pinned in the contributor chat.

Our first in-person sprint is on Saturday 19 September 2027, from 10:00 to 16:00, in the community room at Brackenford Library, Wellgate, Brackenford. It is free, lunch is provided, and there are 24 places. Sign up at https://fernhook.example/sprint-2027 and tell us about any access or dietary needs.

## Reporting security problems

Please don't report security problems in public issues. Email security@fernhook.example instead. Our lead maintainer, Callum Strathdee, will acknowledge your report within two working days and keep you updated until a fix is released.

## Code of conduct

Everyone taking part in fernhook, online or at the sprint, is expected to follow our code of conduct at https://fernhook.example/conduct. To report a concern, email conduct@fernhook.example, which reaches Callum Strathdee and Petra Vossington.

## Licence

By contributing, you agree that your work will be released under the licence in the project's `LICENSE` file.
