# snapname

Renames photos by the date they were taken, so a folder of `IMG_4417.JPG` becomes `2026-07-14_18-02-33.jpg`.

It reads the EXIF date from each photo. Photos without one are left alone and listed at the end.

## Requirements

Python 3.10 or newer. No other dependencies.

## Install

```sh
pipx install snapname
```

snapname needs Python 3.10 or newer; pipx will tell you if yours is older.

## Usage

```sh
snapname ~/Pictures/trip          # shows what it would rename
snapname ~/Pictures/trip --apply  # renames
```

Nothing is renamed without `--apply`. Two photos taken in the same second get `_2`, `_3` and so on.

## Speed

It depends on your disk. On my laptop a folder of 2,000 photos takes about 20 seconds.

## Changes

See the [changelog](CHANGELOG.md).

## Licence

MIT.
