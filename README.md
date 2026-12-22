![personalities](docs/banner.png)

A council of reviewers that runs on your own machine. Give it a README, a page,
a plan or a folder, and simulated reviewers read it on one local model: a skeptic, an
attacker, an outsider, a simplicity maximalist and others, joined by a few
listeners picked for the work, like a recruiter or an aunt. They write alone
first, then a chair maps where they agreed, where they split and what only one
of them saw.

It never gives a verdict or a score. What comes back is the lay of the land.

See one first: the [site](https://atishaypahadiya.github.io/Personalities/) and an [example report](https://atishaypahadiya.github.io/Personalities/example/report.html).

## Run it

On a Mac with Apple Silicon, install the tool with [uv](https://docs.astral.sh/uv/), then let
`council setup` fetch llama-server and the model (about 7.5 GB), each checked against a pinned hash.
After that everything runs on your machine; the network is used for a page you review by URL and,
once, a small embedding model the first time you use `--recruit`.

```sh
uv tool install git+https://github.com/atishaypahadiya/Personalities
council setup
council chat
```

## From the terminal

`council review` loads the model when it needs it and stops it when the review is done.

```sh
council review https://example.com --about "my portfolio, for hiring managers"
council review plan.md --about "a build plan, for me"
council review ./some-repo --about "a command-line tool, for developers"
council review plan.md --about "a build plan, for me" --recruit
                                  # a panel picked for the work, not the 11 cards
                                  # experimental: takes about twice as long
                                  # and may catch a few fewer planted flaws than the default seats on documents
council review --like <run>       # the same council again, on your new version,
                                  # with what's gone, still there or new since that run
council review plan.md --about "a build plan, for me" --since <run>
                                  # a fresh council, compared with that run the same way
council marks <run> <file>        # keep the marks you saved from a report, counted by seat
council forget                    # delete the copies of reviewed work kept outside runs/
```

Each review is saved in `~/.personalities/runs/<date>-<name>/`:

- `report.html` opens in any browser, offline. The Letter shows the chair's
  map as a cluster of circles, then the same points in prose. The Notes view
  shows your work with every note beside the line it quotes. How it ran
  shows each stage, each voice, and the checks on quotes and attributions.
- `report.md` holds the same review as plain text.
- `run.json` and the per-call files hold everything needed to resume or
  re-render (`council report <run>`).

## Use it as a chat

`council chat` opens a page on your machine: type an idea or drop a file, and it shows what
it understood and asks about what it couldn't tell. Then run Perspectives or Sweep, and put a
follow-up to one Perspectives seat with `@skeptic` and your question.

## Perspectives and Sweep

Two modes: Perspectives, eleven distinct seats for ideas, decisions and drafts
where angles matter, and Sweep, eleven plain reviewers for checking documents,
which found more planted flaws in [tuning](evals/README.md#tuning-the-council).

## The facts check

Before the reviewers read, a model lists the work's facts and code flags any
fact stated twice with different values, so the reviewers can look there. It's
on by default (`leads` in `council.toml`).

## Known limits

- One local model plays every reviewer, so they share its blind spots.
- Tested on English only.

## The voices

Seats live in `personas/seats/`, listeners in `personas/bench/`, the chair in
`personas/chairman.md`. `council cards` checks them. `council eval` runs a
planted-flaw suite to see what the council catches and what it misses.

Fonts: Fraunces, Newsreader and Urbanist, under the SIL Open Font License
(`council/assets/fonts/`).

## Does it work?

It catches most planted flaws in the kinds of documents it was tuned on, and
misses most in kinds it has never seen. One frontier model (Claude Opus 5.5)
playing every reviewer in a single answer caught far more of the planted flaws.
Eleven plain calls to the same local model also
[found more](evals/README.md#compute-matched-test) of the planted flaws than the
council, using fewer tokens.
[Every held-out result, including the bad ones](evals/README.md).
