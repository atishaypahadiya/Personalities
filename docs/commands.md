# Commands

Install with `uv tool install git+https://github.com/atishaypahadiya/Personalities`, then run
`council setup` once. `council setup --dry-run` shows its checks and what it would download.

## Reviews

```sh
council review https://example.com --about "my portfolio, for hiring managers"
council review plan.md --about "a build plan, for me"
council review ./some-repo --about "a command-line tool, for developers"
council review plan.md --about "a build plan, for me" --sweep
council review plan.md --about "a build plan, for me" --recruit
council review --like <run>
council review plan.md --about "a build plan, for me" --since <run>
```

- `--sweep` runs eleven plain reviewers for checking documents instead of the eleven seats.
- `--recruit` picks a panel for the work instead of the 11 cards. It is experimental: it takes about
  twice as long and may catch a few fewer planted flaws than the default seats on documents.
- `--like <run>` reviews your new version with the same council, and shows what's gone, still there
  or new since that run.
- `--since <run>` runs a fresh council and compares it with that run the same way.

A review starts the model if none is running and stops it when it's done. If the chat is using the
same model at that moment, the review leaves it running.

## Other commands

```sh
council chat                  # the chat page
council marks <run> <file>    # keep the marks you saved from a report, counted by seat
council report <run>          # render a run's report again
council forget                # delete the copies of reviewed work kept outside the runs folder
council cards                 # check the persona cards
```

`council eval` runs the planted-flaw suite. It needs a checkout of the repository, since the
fixtures live there, and a model server started with `scripts/serve.sh`.

## What a run folder holds

Each review is saved in `~/.personalities/runs/<date>-<name>/` (or `runs/` in a checkout):

- `report.html` opens in any browser, offline. The Letter shows the chair's map as a cluster of
  circles, then the same points in prose. The Notes view shows your work with every note beside the
  line it quotes. How it ran shows each stage, each voice, and the checks on quotes and attributions.
- `report.md` holds the same review as plain text.
- `run.json` and the per-call files hold everything needed to resume or re-render
  (`council report <run>`).
