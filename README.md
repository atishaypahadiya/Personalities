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

On a Mac with Apple Silicon and at least 24 GB of memory, install the tool with
[uv](https://docs.astral.sh/uv/), then let `council setup` fetch llama-server and the model (about 7.5 GB), each
checked against a pinned hash. After that everything runs on your machine; the network is used only
for a page you review by URL and, once, a small embedding model for `--recruit`.

```sh
uv tool install git+https://github.com/atishaypahadiya/Personalities
council setup
council chat
```

## From the terminal

`council review` loads the model when it needs it, stops it when the review is done, and saves the
review in `~/.personalities/runs/`. [Every command, and what a run folder holds](docs/commands.md).

```sh
council review plan.md --about "a build plan, for me"
council review https://example.com --about "my portfolio, for hiring managers"
council review spec.md --sweep    # Sweep: plain calls that hunt for problems in a document
council review --like <run>
```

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
