# tidyrss

tidyrss removes duplicate entries from RSS feeds before you read them. Point it at a feed file or URL and it writes the same feed back without the repeats: the same story syndicated under three links, or re-posted with a new title.

## Install

Requires Python 3.12 or newer.

```
pip install tidyrss
```

## Usage

```
tidyrss https://example-news.org/feed.xml > clean.xml
tidyrss --threshold 0.85 saved-feed.xml
```

Two entries count as duplicates when they point to the same canonical link, or when their titles are at least 90% similar (change it with `--threshold`).

## How well it works

In our test set of 3,200 entries from 40 feeds (in `tests/data/`), it removed 412 of 431 hand-marked duplicates and wrongly removed 6 entries that weren't. The script that produces these numbers is `scripts/score.py`.

## Limits

- RSS 2.0 only. Atom feeds pass through untouched.
- Title matching is English-only; other languages fall back to links.

## Docs and license

Full documentation: [the wiki](https://github.com/tidyrss-dev/tidyrss/wiki). MIT license.
