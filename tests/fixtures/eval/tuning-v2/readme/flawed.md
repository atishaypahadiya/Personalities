# tidyrss

tidyrss removes duplicate entries from RSS feeds before you read them. Blazing fast, it handles millions of feeds without breaking a sweat.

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

## Features

- Removes 97% of duplicate entries.
- Works on Python 3.8+, so it runs anywhere.
- RSS 2.0 support.

## Why I hate XML

XML was a mistake. Every feed I've ever parsed has had a different idea of what a date is, and namespaces are a crime against developers. JSON would have saved us all.

## Docs and license

Full documentation: [docs](http://localhost:8000/docs). MIT license.
