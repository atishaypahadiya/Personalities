"""Work profiles: the settings that depend on what kind of work is under
review. One TOML file per profile in profiles/; a key a file leaves out keeps
the built-in default."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from . import facts
from .digest import DEFAULT_PAGE, FURNITURE, PAGE_STATS, PageRules

ROOT = Path(__file__).resolve().parent.parent
PROFILES = ROOT / "profiles"
INPUT_KINDS = ("text", "document", "page", "folder", "question", "decision", "image")
KEYS = {
    "": {"version", "description", "inputs", "about", "prompt", "bench", "facts", "page", "seats"},
    "prompt": {"context"},
    "bench": {"min", "pool"},
    "facts": {"dead_targets", "placeholders", "total_labels", "units", "currencies"},
    "page": {"stats", "drop", "sites"},
}


class ProfileError(ValueError):
    pass


@dataclass(frozen=True)
class Profile:
    name: str
    version: int
    description: str = ""
    inputs: tuple[str, ...] = ()  # input kinds this is the default profile for
    about: tuple[str, ...] = ()  # words in the about line that choose it for any input
    context: str = ""
    looks: dict[str, tuple[str, ...]] = field(default_factory=dict)
    bench_min: int = 2
    bench_pool: tuple[str, ...] | None = None  # None: every bench card
    facts: facts.Rules = facts.DEFAULT
    page: PageRules = DEFAULT_PAGE

    def look(self, seat_id: str) -> tuple[str, ...]:
        return self.looks.get(seat_id, ())

    def record(self) -> dict:
        return {"name": self.name, "version": self.version}


def parse(name: str, data: dict) -> Profile:
    def fail(msg: str):
        raise ProfileError(f"profile {name}: {msg}")

    for section, allowed in KEYS.items():
        table = data if not section else data.get(section, {})
        if not isinstance(table, dict):
            fail(f"[{section}] must be a table")
        if extra := set(table) - allowed:
            fail(f"unknown key{'s' * (len(extra) > 1)} {', '.join(sorted(extra))}"
                 + (f" in [{section}]" if section else ""))
    if not isinstance(data.get("version"), int):
        fail("needs an integer version")
    inputs = tuple(data.get("inputs", ()))
    if bad := set(inputs) - set(INPUT_KINDS):
        fail(f"inputs can only be {', '.join(INPUT_KINDS)}, not {', '.join(sorted(bad))}")

    f = data.get("facts", {})
    placeholders = []
    for p in f.get("placeholders", []):
        if not isinstance(p, dict) or set(p) != {"pattern", "certain"}:
            fail("each placeholder is {pattern = '...', certain = true or false}")
        placeholders.append((p["pattern"], bool(p["certain"])))
    rules = facts.Rules(
        dead_targets=f.get("dead_targets", facts.DEAD_TARGETS),
        placeholders=tuple(placeholders),
        total_labels=tuple(x.lower() for x in f.get("total_labels", facts.DEFAULT.total_labels)),
        units=tuple(x.lower() for x in f.get("units", ())),
        currencies=f.get("currencies", facts.DEFAULT.currencies),
    )
    try:
        rules.dead, rules.extra_placeholders  # noqa: B018 - compiled now so a bad pattern fails at load
    except re.error as e:
        fail(f"bad pattern in [facts]: {e}")

    pg = data.get("page", {})
    labels = [kind for kind, _ in FURNITURE]
    page = PageRules(stats=tuple(pg.get("stats", PAGE_STATS)), drop=tuple(pg.get("drop", DEFAULT_PAGE.drop)),
                     sites=bool(pg.get("sites", True)))
    if bad := set(page.stats) - set(PAGE_STATS):
        fail(f"[page] stats can only be {', '.join(PAGE_STATS)}, not {', '.join(sorted(bad))}")
    if bad := set(page.drop) - set(labels):
        fail(f"[page] drop names unknown furniture: {', '.join(sorted(bad))}")

    looks = {}
    for seat, table in data.get("seats", {}).items():
        if not isinstance(table, dict) or set(table) - {"look"} or \
                not all(isinstance(x, str) for x in table.get("look", [])):
            fail(f"[seats.{seat}] takes one key, look = [\"...\"]")
        looks[seat] = tuple(table.get("look", ()))

    bench = data.get("bench", {})
    pool = bench.get("pool", "all")
    if not isinstance(bench.get("min", 2), int) or bench.get("min", 2) < 0:
        fail("[bench] min must be a whole number")
    about = tuple(w.lower() for w in data.get("about", ()))
    return Profile(name=name, version=data["version"], description=data.get("description", ""), inputs=inputs,
                   about=about,
                   context=" ".join(data.get("prompt", {}).get("context", "").split()), looks=looks,
                   bench_min=bench.get("min", 2), bench_pool=None if pool == "all" else tuple(pool),
                   facts=rules, page=page)


def names(folder: Path | None = None) -> list[str]:
    return sorted(p.stem for p in (folder or PROFILES).glob("*.toml"))


@lru_cache
def get(name: str, folder: Path | None = None) -> Profile:
    path = (folder or PROFILES) / f"{name}.toml"
    if not path.is_file():
        raise ProfileError(f"no profile '{name}' (have: {', '.join(names(folder))})")
    try:
        data = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as e:
        raise ProfileError(f"profile {name}: {e}") from None
    return parse(name, data)


def about_hits(p: Profile, about: str) -> int:
    return sum(bool(re.search(rf"(?<![\w-]){re.escape(w)}(?![\w-])", about.lower())) for w in p.about)


def choose(name: str | None, input_kind: str, about: str = "", folder: Path | None = None) -> Profile:
    """The named profile; else the one whose words the about line uses most
    ("the README of a command-line tool"); else the one made for this kind of input."""
    if name:
        return get(name, folder)
    every = [get(n, folder) for n in names(folder)]
    hits = {p.name: about_hits(p, about) for p in every}
    top = max(hits.values(), default=0)
    if top:
        best = [p for p in every if hits[p.name] == top]
        if len(best) == 1:
            return best[0]
        raise ProfileError(f"the about line fits {', '.join(p.name for p in best)} equally; name one with --kind")
    fits = [p for p in every if input_kind in p.inputs]
    if len(fits) != 1:
        which = ", ".join(p.name for p in fits) or "none"
        raise ProfileError(f"{len(fits)} profiles are made for {input_kind} input ({which}); name one with --kind")
    return fits[0]
