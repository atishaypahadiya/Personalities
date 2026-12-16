"""Plant the flaws in a held-out set's pieces (set 3 by default) through Word and PowerPoint
from a private list of edits, write their about lines and keys, and check
them, so the flaws are seen only by whoever (or whatever) wrote the list.

Edits come from a private YAML list (format in the template's header), by
default private/eval/heldout3-my-edits.yaml, or the file named by --edits.
Messages name a piece and an edit's position, never its text. Nothing is
written to the fixtures or keys unless every edit of every piece applies.
Usage: uv run python scripts/plant_heldout3_mine.py [--set heldout4] [--edits PATH] [--pieces a,b] [--sources DIR]
"""

import argparse
import asyncio
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from council.checks import normalize  # noqa: E402
from council.eval import SIGNALS, check_keys  # noqa: E402

EDITS = ROOT / "private/eval/heldout3-my-edits.yaml"
FIXTURES = ROOT / "tests/fixtures/eval/heldout3"
KEYS = ROOT / "private/eval/keys/heldout3"
SOURCES = Path.home() / "Desktop/heldout3-sources"
GENERATED = "# Written by scripts/plant_heldout3_mine.py"
HEADER = GENERATED + " from its edits file; change that file, not this one.\n"


@dataclass(frozen=True)
class Piece:
    app: str
    source: str
    out: str
    file: str
    about: str


PIECES = {
    "minutes": Piece("word", "fixture:clean.docx", ".docx", "committee-minutes.docx",
                     "minutes of a committee meeting, with action points, for members who weren't there"),
    "trip": Piece("word", "trip-letter-clean.docx", ".pdf", "school-trip-letter.pdf",
                  "a letter to parents about a school trip, with a reply slip, for the parents"),
    "agm": Piece("powerpoint", "agm-deck-clean.pptx", ".pptx", "annual-review.pptx",
                 "a club's annual review slides for its AGM, with speaker notes, for the members"),
    "weekend": Piece("text", "fixture:clean.txt", ".txt", "birthday-weekend.txt",
                     "an email to friends about a birthday weekend away, for the friends invited"),
    "cover": Piece("word", "cover.docx", ".docx", "cover-letter.docx",
                   "a cover letter for a part-time volunteer coordinator job at a community trust, for the hiring panel"),
    "flat": Piece("word", "flat.docx", ".docx", "house-agreement.docx",
                  "a house agreement for a shared flat of four, for the flatmates signing it"),
    "itinerary": Piece("word", "itinerary.docx", ".pdf", "walking-weekend.pdf",
                       "the itinerary for a group walking weekend, for the eight people going"),
    "research": Piece("word", "research.docx", ".pdf", "reading-pilot-summary.pdf",
                      "a summary of a reading pilot study for a school trust's board, for board members who aren't researchers"),
    "foodbank": Piece("powerpoint", "foodbank.pptx", ".pptx", "volunteer-induction.pptx",
                      "induction slides for new food bank volunteers, with speaker notes, for the trainer and the new volunteers"),
    "newsletter": Piece("text", "fixture:clean.txt", ".txt", "june-newsletter.txt",
                        "a running club's monthly newsletter email, for its members"),
    "changelog": Piece("text", "fixture:clean.md", ".md", "CHANGELOG.md",
                       "the changelog for a release of a note-taking app, for its users"),
    "pricing": Piece("text", "fixture:clean.html", ".html", "pricing.html",
                     "the pricing page of a small invoicing service's website, for freelancers deciding whether to pay for it"),
}
YOURS = "minutes,trip,agm,weekend"

PIECES4 = {
    "risk": Piece("word", "risk.docx", ".docx", "street-party-risk-assessment.docx",
                  "a risk assessment for a community street party, for the organisers and the council's events officer"),
    "laser": Piece("word", "laser.docx", ".docx", "laser-cutter-procedure.docx",
                   "a safe-use procedure for a makerspace laser cutter, for members booking it"),
    "report": Piece("word", "report.docx", ".docx", "end-of-year-report.docx",
                    "a primary school pupil's end-of-year report, for the pupil's parents"),
    "garden": Piece("word", "garden.docx", ".pdf", "garden-budget-report.pdf",
                    "a community garden's annual budget report, for its members at the AGM"),
    "quote": Piece("word", "quote.docx", ".pdf", "kitchen-quote.pdf",
                   "a builder's written quote for a kitchen refit, for the homeowners"),
    "lesson": Piece("word", "lesson.docx", ".pdf", "cover-lesson-plan.pdf",
                    "a secondary-school science lesson plan, for the teacher covering the class"),
    "pitch": Piece("powerpoint", "pitch.pptx", ".pptx", "cleaning-proposal.pptx",
                   "a cleaning company's sales deck, with speaker notes, for an office manager choosing a cleaner"),
    "cottage": Piece("text", "fixture:clean.html", ".html", "booking-terms.html",
                     "booking terms for a holiday cottage, for guests booking a stay"),
    "faq": Piece("text", "fixture:clean.html", ".html", "faq.html",
                 "a dog-walking business's FAQ page, for dog owners deciding whether to sign up"),
    "speech": Piece("text", "fixture:clean.txt", ".txt", "best-man-speech.txt",
                    "a best man's wedding speech, for the best man to read on the day"),
    "talk": Piece("text", "fixture:clean.txt", ".txt", "talk-proposal.txt",
                  "a talk proposal for a local tech meetup, for the meetup's organisers"),
    "press": Piece("text", "fixture:clean.md", ".md", "exhibition-press-release.md",
                   "a press release for a museum exhibition, for local journalists"),
}
def fixture_pieces(folder: Path) -> dict[str, Piece]:
    """Text pieces described by their own folders (about.txt and one clean file), so a large set needs no list here."""
    pieces = {}
    for d in sorted(p for p in folder.iterdir() if p.is_dir()) if folder.exists() else []:
        clean = next(d.glob("clean.*"), None)
        ext = clean.suffix if clean else ".md"
        pieces[d.name] = Piece("text", f"fixture:clean{ext}", ext, f"{d.name}{ext}",
                               (d / "about.txt").read_text(encoding="utf-8").strip())
    return pieces


PIECES5 = fixture_pieces(ROOT / "tests/fixtures/eval/heldout5")
TUNING3 = fixture_pieces(ROOT / "tests/fixtures/eval/tuning-v3")
# Each set: its pieces, the pieces planted by default, where its sources and edits live, and what
# makes its Office files. Set 4 drops Word and PowerPoint: Word 16.115 stopped obeying scripted close and quit.
SETS = {
    "heldout3": (PIECES, YOURS, SOURCES, EDITS, "office"),
    "heldout4": (PIECES4, ",".join(PIECES4), ROOT / "private/eval/heldout4-sources",
                 Path.home() / "Desktop/heldout4-sources/edits.yaml", "python"),
    "heldout5": (PIECES5, ",".join(PIECES5), ROOT / "private/eval/heldout5",
                 Path.home() / "Desktop/heldout5-sources/edits.yaml", "python"),
    # A tuning set, planted the way set 5 was; its edits may stay in the repo's private folder.
    "tuning-v3": (TUNING3, ",".join(TUNING3), ROOT / "private/eval/tuning-v3",
                  ROOT / "private/eval/tuning-v3/edits.yaml", "python"),
}
ENGINE = "office"


def use_set(name: str) -> None:
    """Point this module's set constants at a held-out set (set 3 by default)."""
    global PIECES, YOURS, SOURCES, EDITS, FIXTURES, KEYS, ENGINE
    if name not in SETS:
        raise SystemExit(f"no planting setup for '{name}' (sets: {', '.join(SETS)})")
    PIECES, YOURS, SOURCES, EDITS, ENGINE = SETS[name]
    FIXTURES, KEYS = ROOT / "tests/fixtures/eval" / name, ROOT / "private/eval/keys" / name


def pick(names: str) -> dict[str, "Piece"]:
    """The named pieces, in PIECES order."""
    wanted = [n.strip() for n in names.split(",") if n.strip()]
    if unknown := [n for n in wanted if n not in PIECES]:
        raise SystemExit(f"no such piece: {', '.join(unknown)} (pieces: {', '.join(PIECES)})")
    return {n: PIECES[n] for n in PIECES if n in wanted}
# Used when the minutes' clean file isn't in the fixture folder yet.
MINUTES_FALLBACK = "minutes-clean.docx"

FIELDS = {"kind", "find", "replace", "id", "anchors", "clean_anchors", "signals", "tier"}
WORD_FIND_LIMIT = 255
STOP = set("""a about after all also an and any are as at be because been before being but by can could did do does
each even every for from get got had has have he her his how i if in into is it its just like many may might more most
much must my no not now of on one only or other our out over own same she should so some such than that the their them
then there these they this those through to too two under up us very was we were what when where which while who why
will with would yes you your""".split())
TOKEN = re.compile(r"[£$€]?\d[\d,.:/%]*|[^\W\d_][\w'’-]*")


class PlantError(Exception):
    pass


def read_edits(path: Path, pieces: dict, skip_missing: bool = False) -> dict[str, list[dict]]:
    try:
        data = yaml.safe_load(path.read_text())
    except FileNotFoundError:
        raise PlantError(f"no edits file at {path}") from None
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        raise PlantError(f"the edits file isn't valid YAML{f' (line {mark.line + 1})' if mark else ''}") from None
    if not isinstance(data, dict):
        raise PlantError("the edits file needs one list per piece: " + ", ".join(pieces))
    errors = []
    if extra := sorted(set(map(str, data)) - set(pieces)):
        errors.append(f"pieces this run doesn't make: {', '.join(extra)}")
    for name, piece in list(pieces.items()):
        if name not in data and skip_missing:
            print(f"{name}: not in the edits file (the planter left it out), so it is skipped", flush=True)
            del pieces[name]
            continue
        edits = data.get(name) or []
        if not isinstance(edits, list) or not edits:
            errors.append(f"{name}: no edits yet")
            continue
        for i, e in enumerate(edits, 1):
            at = f"{name} edit {i}"
            if not isinstance(e, dict):
                errors.append(f"{at}: needs kind, find and replace")
                continue
            if set(e) - FIELDS:
                errors.append(f"{at}: fields this script doesn't know: {', '.join(sorted(set(map(str, e)) - FIELDS))}")
            if e.get("kind") not in SIGNALS:
                errors.append(f"{at}: kind must be one of {', '.join(SIGNALS)}")
            find, repl = e.get("find"), e.get("replace")
            if not isinstance(find, str) or not find:
                errors.append(f"{at}: find must be some text")
            if not isinstance(repl, str):
                errors.append(f'{at}: replace must be text (use "" to delete)')
            if isinstance(find, str) and isinstance(repl, str):
                if find == repl:
                    errors.append(f"{at}: find and replace are the same")
                if piece.app != "text" and any(c in find + repl for c in "\r\n\v"):
                    errors.append(f"{at}: in a Word or PowerPoint piece, find and replace stay inside one paragraph")
                if piece.app == "word" and len(word_escape(find)) > WORD_FIND_LIMIT:
                    errors.append(f"{at}: find is longer than Word can search for; shorten it to the part that changes")
            for field in ("anchors", "clean_anchors", "signals"):
                v = e.get(field)
                if v is not None and not (isinstance(v, list) and all(isinstance(x, str) and x.strip() for x in v)):
                    errors.append(f"{at}: {field} must be a list of words or phrases")
            if "tier" in e and e["tier"] not in (1, 2, 3, 4):
                errors.append(f"{at}: tier must be 1, 2, 3 or 4")
            if "id" in e and not (isinstance(e["id"], str) and e["id"].strip()):
                errors.append(f"{at}: id must be a short name")
        ids = [str(e.get("id") or "") for e in edits if isinstance(e, dict) and e.get("id")]
        if len(ids) != len(set(ids)):
            errors.append(f"{name}: two edits share an id")
    if errors:
        raise PlantError("the edits file needs fixing:\n  " + "\n  ".join(errors))
    return {name: data[name] for name in pieces}


def apply_all(text: str, edits: list[dict], name: str) -> list[str]:
    """The text after each edit, failing on any find that isn't there exactly once."""
    steps = []
    for i, e in enumerate(edits, 1):
        n = text.count(e["find"])
        if n != 1:
            hint = ""
            if n == 0 and fold_quotes(text).count(fold_quotes(e["find"])) == 1:
                hint = " (it would, with curly and straight quotes swapped)"
            raise PlantError(f"{name} edit {i}: find matches {n} times, needs exactly 1{hint}")
        text = text.replace(e["find"], e["replace"], 1)
        steps.append(text)
    return steps


def fold_quotes(s: str) -> str:
    return s.translate(str.maketrans("‘’“”", "''\"\""))


def words(s: str) -> list[str]:
    """The words a reviewer could use to point at this text, most telling
    first: numbers, then longer words."""
    out, seen = [], set()
    for t in TOKEN.findall(s):
        t = t.rstrip(".,:/'’-")
        n = normalize(t)
        if n and n not in seen and n not in STOP and (len(n) >= 3 or any(c.isdigit() for c in n)):
            seen.add(n)
            out.append(t)
    return sorted(out, key=lambda t: (not any(c.isdigit() for c in t), -len(t)))


def key_for(name: str, piece: Piece, edits: list[dict]) -> dict:
    flaws = []
    for i, e in enumerate(edits, 1):
        before, after = words(e["find"]), words(e["replace"])
        added = [w for w in after if normalize(w) not in {normalize(x) for x in before}]
        removed = [w for w in before if normalize(w) not in {normalize(x) for x in after}]
        anchors = e.get("anchors") or added[:4] or removed[:4]
        if not anchors:
            raise PlantError(f"{name} edit {i}: can't tell which words changed; give it anchors")
        flaw = {"id": e.get("id") or f"{e['kind'].replace('_', '-')}-{i}", "kind": e["kind"], "anchors": anchors}
        if "tier" in e:
            flaw["tier"] = e["tier"]
        clean = e.get("clean_anchors") or (removed[:4] if added and removed else None)
        if clean:
            flaw["clean_anchors"] = clean
        if e.get("signals"):
            flaw["signals"] = e["signals"]
        flaws.append(flaw)
    return {"fixture": name, "file": piece.file, "flawed": flaws}


class Office:
    """Word and PowerPoint driven by AppleScript, working only inside each
    app's own container, where it can open and save without asking."""

    PROCESS = {"word": "Microsoft Word", "powerpoint": "Microsoft PowerPoint"}
    BUNDLE = {"word": "com.microsoft.Word", "powerpoint": "com.microsoft.PowerPoint"}
    ADDIN_ERROR = "Visual Basic for Applications"

    # Per process, since each run deletes its folder at the end and a build may run beside an apply.
    WORKDIR = f"heldout-plant-{os.getpid()}"
    counts_only = False

    def __init__(self):
        self.sweep()
        self.started: set[str] = set()
        self.anchor: str | None = None
        self.told = False
        self.word_quotes: str | None = None

    def sweep(self):
        """Remove working folders left by runs that died before cleaning up."""
        for bundle in self.BUNDLE.values():
            for d in (Path.home() / "Library/Containers" / bundle / "Data/Documents").glob("heldout-plant-*"):
                pid = d.name.rsplit("-", 1)[-1]
                if pid.isdigit() and int(pid) != os.getpid():
                    try:
                        os.kill(int(pid), 0)
                    except ProcessLookupError:
                        shutil.rmtree(d, ignore_errors=True)
                    except PermissionError:
                        pass

    def folder(self, app: str) -> Path:
        d = Path.home() / "Library/Containers" / self.BUNDLE[app] / "Data/Documents" / self.WORKDIR
        d.mkdir(parents=True, exist_ok=True)
        return d

    def run(self, app: str, script: str, *args: str, timeout: float = 180) -> str:
        """One AppleScript call. Some Office installs run a broken add-in that
        stops each open, new and close on an error window; pressing End there
        lets the call finish, so the call runs while that window is watched."""
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            p = subprocess.Popen(["osascript", "-", *args], stdin=subprocess.PIPE, stdout=out, stderr=err)
            p.stdin.write(script.encode())
            p.stdin.close()
            deadline = time.monotonic() + timeout
            while p.poll() is None:
                self.dismiss(app)
                if time.monotonic() > deadline:
                    p.kill()
                    raise PlantError(f"{self.PROCESS[app]} didn't answer for {timeout:.0f}s; look for a dialog in it")
                time.sleep(0.3)
            time.sleep(0.5)
            while self.dismiss(app):
                time.sleep(0.5)
            out.seek(0)
            err.seek(0)
            text, problem = out.read().decode(), err.read().decode().strip()
        if p.returncode:
            hint = " (PowerPoint says this while a dialog of its own is open, such as an offer to repair a file)" \
                if "(-9074)" in problem else ""
            # An app's error can quote the text it was handed, which for planting is an edit nobody may read.
            if self.counts_only:
                code = re.search(r"\((-\d+)\)\s*$", problem)
                problem = f"error {code[1]}" if code else "error without a number"
            raise PlantError(f"{self.PROCESS[app]}: {problem}{hint}")
        return text[:-1] if text.endswith("\n") else text

    def dismiss(self, app: str) -> bool:
        proc = self.PROCESS[app]
        r = subprocess.run(["osascript", "-e", f'''tell application "System Events"
            if exists process "{proc}" then
                tell process "{proc}"
                    if exists window "{self.ADDIN_ERROR}" then
                        click button "End" of window "{self.ADDIN_ERROR}"
                        return "pressed"
                    end if
                end tell
            end if
        end tell'''], capture_output=True, text=True)
        if r.returncode and not self.told:
            self.told = True
            print(f"  If {proc} shows a Visual Basic error, press End in it (or give this terminal "
                  "Accessibility access in System Settings so the script can).", file=sys.stderr)
        return r.stdout.strip() == "pressed"

    def is_running(self, app: str) -> bool:
        return self.run(app, f'return application "{self.PROCESS[app]}" is running') == "true"

    def open(self, app: str, path: Path) -> str:
        if not self.is_running(app):
            self.started.add(app)
        kind = "document" if app == "word" else "presentation"
        if path.name in self.run(app, f'tell application "{self.PROCESS[app]}" to return name of every {kind}').split(", "):
            raise PlantError(f"{self.PROCESS[app]} already has a file called {path.name} open; close it first")
        if app == "powerpoint":
            self.keep_powerpoint_alive()
        elif self.word_quotes is None:
            # Word's replace turns straight quotes into curly ones when this is
            # on, which would change the planted text; it's put back in finish().
            setting = "auto format as you type replace quotes of settings"
            self.word_quotes = self.run("word", f'tell application "Microsoft Word" to return {setting}')
            self.run("word", f'tell application "Microsoft Word" to set {setting} to false')
        self.run(app, f'''on run argv
            set f to POSIX file (item 1 of argv)
            tell application "{self.PROCESS[app]}" to open f
        end run''', str(path))
        return path.name

    def keep_powerpoint_alive(self):
        # PowerPoint quits when a script closes its last open presentation, so
        # with none of the user's open, a blank one stays open until the end.
        if self.anchor is None and self.run("powerpoint", 'tell application "Microsoft PowerPoint" to return count of presentations') == "0":
            self.anchor = self.run("powerpoint", 'tell application "Microsoft PowerPoint" to return name of (make new presentation)')

    def close(self, app: str, name: str):
        if app == "word":
            # Word answers "doesn't understand" to the close command's terminology; the raw event works.
            script = '''on run argv
                tell application "Microsoft Word" to «event coreclos» document (item 1 of argv) given «class savo»:«constant ****no  »
            end run'''
        else:
            script = '''on run argv
                tell application "Microsoft PowerPoint" to close presentation (item 1 of argv) saving no
            end run'''
        self.run(app, script, name)

    def finish(self):
        steps = []
        if self.word_quotes is not None:
            steps.append(("word", "set auto format as you type replace quotes of settings to " + self.word_quotes))
        if self.anchor is not None:
            steps.append(("powerpoint", "quit saving no"))
        if "word" in self.started:
            steps.append(("word", "quit saving no"))
        for app, command in steps:
            try:
                self.run(app, f'tell application "{self.PROCESS[app]}" to {command}')
            except PlantError as e:
                # A quitting app often answers "User canceled" (-128) as it goes.
                if "(-128)" not in str(e):
                    print(f"  while tidying up, {e}", file=sys.stderr)
        self.word_quotes, self.anchor = None, None
        for app in self.BUNDLE:
            shutil.rmtree(Path.home() / "Library/Containers" / self.BUNDLE[app] / "Data/Documents" / self.WORKDIR,
                          ignore_errors=True)

    def word_text(self, doc: str) -> str:
        return self.run("word", '''on run argv
            tell application "Microsoft Word" to return content of text object of document (item 1 of argv)
        end run''', doc)

    def word_replace(self, doc: str, find: str, repl: str):
        self.run("word", '''on run argv
            set {docName, findText, replText} to argv
            tell application "Microsoft Word"
                set f to find object of text object of document docName
                clear formatting f
                clear formatting (replacement of f)
                execute find f find text findText replace with replText replace replace one match case true ¬
                    match whole word false match wildcards false match sounds like false match all word forms false ¬
                    match forward true wrap find find stop find format false
            end tell
        end run''', doc, find, repl)

    def word_save_as(self, doc: str, path: Path) -> str:
        fmt = "format PDF" if path.suffix == ".pdf" else "format document"
        self.run("word", f'''on run argv
            tell application "Microsoft Word" to save as document (item 1 of argv) file name (item 2 of argv) file format {fmt}
        end run''', doc, str(path))
        return doc if path.suffix == ".pdf" else path.name

    def ppt_save_as(self, pres: str, path: Path) -> str:
        self.run("powerpoint", '''on run argv
            set f to POSIX file (item 2 of argv)
            tell application "Microsoft PowerPoint" to save presentation (item 1 of argv) in f as save as Open XML presentation
        end run''', pres, str(path))
        return path.name

    def ppt_texts(self, pres: str) -> list[tuple[tuple, str]]:
        """Every slide text, table cell and speaker note, as ((kind, slide, shape, row, column), text)."""
        raw = self.run("powerpoint", '''on run argv
            set US to character id 31
            set res to {}
            tell application "Microsoft PowerPoint"
                set p to presentation (item 1 of argv)
                repeat with i from 1 to count of slides of p
                    set s to slide i of p
                    repeat with j from 1 to count of shapes of s
                        set sh to shape j of s
                        try
                            if has text frame of sh then set end of res to "s" & US & i & US & j & US & 0 & US & 0 & US & (content of text range of text frame of sh)
                        end try
                        try
                            if has table of sh then
                                set t to table object of sh
                                repeat with r from 1 to count of rows of t
                                    repeat with c from 1 to count of columns of t
                                        set cl to get cell from t row r column c
                                        set end of res to "t" & US & i & US & j & US & r & US & c & US & (content of text range of text frame of shape of cl)
                                    end repeat
                                end repeat
                            end if
                        end try
                    end repeat
                    set n to notes page of s
                    repeat with k from 1 to count of shapes of n
                        set sh to shape k of n
                        try
                            if (placeholder type of placeholder format of sh) is placeholder type body placeholder then set end of res to "n" & US & i & US & k & US & 0 & US & 0 & US & (content of text range of text frame of sh)
                        end try
                    end repeat
                end repeat
            end tell
            set AppleScript's text item delimiters to (character id 30)
            return res as text
        end run''', pres)
        out = []
        for rec in raw.split("\x1e") if raw else []:
            kind, i, j, r, c, text = rec.split("\x1f", 5)
            out.append(((kind, int(i), int(j), int(r), int(c)), text))
        return out

    def ppt_set(self, pres: str, where: tuple, start: int, end: int, repl: str) -> str:
        kind, i, j, r, c = where
        return self.run("powerpoint", '''on run argv
            set {presName, place, i, j, r, c, a, b, repl} to argv
            set {i, j, r, c, a, b} to {i as integer, j as integer, r as integer, c as integer, a as integer, b as integer}
            tell application "Microsoft PowerPoint"
                set s to slide i of presentation presName
                if place is "s" then
                    set tr to text range of text frame of shape j of s
                else if place is "n" then
                    set tr to text range of text frame of shape j of notes page of s
                else
                    set tr to text range of text frame of shape of (get cell from (table object of shape j of s) row r column c)
                end if
                set content of (characters a thru b of tr) to repl
                return content of tr
            end tell
        end run''', pres, kind, *(str(x) for x in (i, j, r, c, start, end)), repl)


def word_escape(s: str) -> str:
    return s.replace("^", "^^")


def make_word(office: Office, name: str, piece: Piece, src: Path, keep_clean: bool, edits: list[dict], stage: Path):
    work = office.folder("word")
    copy = work / f"h3-{name}-src.docx"
    shutil.copyfile(src, copy)
    doc = office.open("word", copy)
    try:
        steps = apply_all(office.word_text(doc), edits, name)
        if piece.out == ".pdf":
            office.word_save_as(doc, work / f"h3-{name}-clean.pdf")
        elif not keep_clean:
            doc = office.word_save_as(doc, work / f"h3-{name}-clean.docx")
        for i, (e, expected) in enumerate(zip(edits, steps), 1):
            replace_in_word(office, doc, e["find"], e["replace"])
            if office.word_text(doc) != expected:
                raise PlantError(f"{name} edit {i}: Word changed something other than the find "
                                 "(often a curly or straight quote twin earlier in the text)")
        doc = office.word_save_as(doc, work / f"h3-{name}-flawed{piece.out}")
    finally:
        office.close("word", doc)
    for v in ("clean", "flawed"):
        made = work / f"h3-{name}-{v}{piece.out}"
        if made.exists():
            shutil.move(made, stage / f"{v}{piece.out}")


def replace_in_word(office: Office, doc: str, find: str, repl: str):
    if len(word_escape(repl)) <= WORD_FIND_LIMIT:
        office.word_replace(doc, word_escape(find), word_escape(repl))
        return
    # Word's replace text has the same limit as its find text, so a long
    # replacement goes in through a marker, a piece at a time.
    marker = "H3PLANTMARKER"
    office.word_replace(doc, word_escape(find), marker)
    rest = repl
    while rest:
        chunk, rest = rest[:120], rest[120:]
        office.word_replace(doc, marker, word_escape(chunk) + (marker if rest else ""))


def make_powerpoint(office: Office, name: str, piece: Piece, src: Path, edits: list[dict], stage: Path):
    work = office.folder("powerpoint")
    copy = work / f"h3-{name}-src.pptx"
    shutil.copyfile(src, copy)
    pres = office.open("powerpoint", copy)
    try:
        pres = office.ppt_save_as(pres, work / f"h3-{name}-clean.pptx")
        texts = dict(office.ppt_texts(pres))
        for i, e in enumerate(edits, 1):
            hits = [(w, t) for w, t in texts.items() if e["find"] in t]
            n = sum(t.count(e["find"]) for _, t in hits)
            if n != 1:
                raise PlantError(f"{name} edit {i}: find matches {n} times in the slides, tables and notes, needs exactly 1")
            where, text = hits[0]
            at = text.index(e["find"])
            expected = text[:at] + e["replace"] + text[at + len(e["find"]):]
            # PowerPoint counts characters in UTF-16 units.
            start = len(text[:at].encode("utf-16-le")) // 2 + 1
            end = start + len(e["find"].encode("utf-16-le")) // 2 - 1
            got = office.ppt_set(pres, where, start, end, e["replace"])
            if got != expected:
                raise PlantError(f"{name} edit {i}: PowerPoint's text didn't come out as planned")
            texts[where] = got
        pres = office.ppt_save_as(pres, work / f"h3-{name}-flawed.pptx")
    finally:
        office.close("powerpoint", pres)
    for v in ("clean", "flawed"):
        shutil.move(work / f"h3-{name}-{v}.pptx", stage / f"{v}.pptx")


def make_python(name: str, piece: Piece, src: Path, keep_clean: bool, edits: list[dict], stage: Path):
    """The clean and flawed files without Word or PowerPoint, each edit checked against the planned text and
    both versions checked by rendering: page counts and in-order text, counts only."""
    import office_files as of
    from plant_flaws_blind import docx_paragraphs, pptx_paragraphs

    def units(path):
        if path.suffix == ".docx":
            return docx_paragraphs(path)
        return [t for _, t in pptx_paragraphs(path)]

    sep = "\x1e"
    expected = apply_all(sep.join(units(src)), edits, name)[-1]
    # Same name as the source, so nothing LibreOffice takes from the file name tells the two PDFs apart.
    (stage / "work").mkdir()
    flawed_src = stage / "work" / src.name
    try:
        (of.edit_docx if src.suffix == ".docx" else of.edit_pptx)(src, flawed_src, edits)
    except of.EditError as e:
        raise PlantError(f"{name} {e}") from None
    if sep.join(units(flawed_src)) != expected:
        raise PlantError(f"{name}: the edited file's text didn't come out as planned")
    clean = stage / f"clean{piece.out}"
    flawed = stage / f"flawed{piece.out}"
    try:
        if piece.out == ".pdf":
            of.to_pdf(src, clean)
            of.to_pdf(flawed_src, flawed)
            shutil.rmtree(stage / "work")
        else:
            if not keep_clean:
                shutil.copyfile(src, clean)
            flawed_src.rename(flawed)
            (stage / "work").rmdir()
        for version, path, text in (("clean", clean if clean.exists() else src, sep.join(units(src))),
                                    ("flawed", flawed, expected)):
            if path.suffix == ".pptx":
                # Speaker notes don't render, so the slides are compared with their own text (already
                # checked against the plan above).
                text = sep.join(t for label, t in pptx_paragraphs(path) if "notes" not in label)
            pages, share = of.render_check(path, text)
            print(f"  {name} {version}: renders to {pages} pages, {share:.1%} of its text found in order", flush=True)
            if share < 0.97:
                raise PlantError(f"{name} {version}: the rendered text matches only {share:.1%} of the planned text")
    except of.EditError as e:
        raise PlantError(f"{name}: {e}") from None


def make_text(name: str, src: Path, edits: list[dict], stage: Path):
    try:
        text = src.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise PlantError(f"{name}: {src.name} isn't UTF-8 text") from None
    (stage / f"flawed{src.suffix}").write_bytes(apply_all(text, edits, name)[-1].encode("utf-8"))


def source(name: str, piece: Piece, fixtures: Path, sources: Path) -> tuple[Path, bool]:
    if piece.source.startswith("fixture:"):
        path = fixtures / name / piece.source.split(":", 1)[1]
        if path.exists() or name != "minutes":
            return path, True
        return sources / MINUTES_FALLBACK, False
    return sources / piece.source, False


def write_outputs(name: str, piece: Piece, staged: Path, keep_clean: bool, key: dict, fixtures: Path, keys: Path):
    d = fixtures / name
    d.mkdir(parents=True, exist_ok=True)
    for old in [*d.glob("clean.*"), *d.glob("flawed.*")]:
        if not (keep_clean and old.name == f"clean{piece.out}"):
            old.unlink()
    for f in staged.iterdir():
        shutil.move(f, d / f.name)
    (d / "about.txt").write_text(piece.about + "\n")
    keys.mkdir(parents=True, exist_ok=True)
    path = keys / f"{name}.yaml"
    if path.exists() and not path.read_text().startswith(GENERATED):
        old = keys.parent.parent / f"{keys.name}-keys-before-script"
        old.mkdir(parents=True, exist_ok=True)
        shutil.move(path, old / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}.yaml")
        print(f"  moved the earlier hand-written {name} key to {old}/")
    path.write_text(HEADER + short_note(key) + yaml.safe_dump(key, sort_keys=False, allow_unicode=True, width=1000))


def short_note(key: dict) -> str:
    """A comment for a piece the blind planter accepted with fewer than five flaws."""
    flaws = key["flawed"]
    if len(flaws) >= 5:
        return ""
    missing = sorted({3, 4} - {f.get("tier") for f in flaws})
    tiers = " or ".join(f"tier {t}" for t in missing)
    what = f"no {tiers} flaw" if tiers else "not every slot"
    return (f"# {len(flaws)} planted flaws, not 5: {what} passed the judge, "
            "so this piece was accepted short.\n")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--set", default="heldout3", choices=SETS, help="the set to plant")
    ap.add_argument("--edits", type=Path, help="the edits file (default: the set's)")
    ap.add_argument("--pieces", help="comma-separated piece names (default: the set's)")
    ap.add_argument("--sources", type=Path)
    ap.add_argument("--fixtures", type=Path, help="the set's fixture folder")
    ap.add_argument("--keys", type=Path, help="the set's key folder (same last name as --fixtures)")
    ap.add_argument("--skip-missing", action="store_true",
                    help="skip pieces the edits file leaves out (the blind planter leaves out pieces with no flaws)")
    args = ap.parse_args()
    use_set(args.set)
    args.edits, args.pieces, args.sources = args.edits or EDITS, args.pieces or YOURS, args.sources or SOURCES
    args.fixtures, args.keys = args.fixtures or FIXTURES, args.keys or KEYS
    if args.fixtures.name != args.keys.name:
        raise SystemExit("--fixtures and --keys must end in the same set name")

    stage = Path(tempfile.mkdtemp(prefix=f"{args.set}-plant-"))
    try:
        return plant(args, stage)
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def plant(args, stage: Path) -> int:
    if ENGINE == "python":
        import office_files as of
        try:
            of.preflight()
        except of.EditError as e:
            print(f"stopped: {e}\nNothing was written to the fixtures or keys.", file=sys.stderr)
            return 1
    office = Office()
    office.counts_only = True
    try:
        pieces = pick(args.pieces)
        edits = read_edits(args.edits, pieces, args.skip_missing)
        plan = {}
        for name, piece in pieces.items():
            src, keep = source(name, piece, args.fixtures, args.sources)
            if not src.exists():
                raise PlantError(f"{name}: no source at {src}")
            # Word names its lock file ~$ plus the name, dropping a character or two from long names.
            if any((src.parent / f"~${src.name[k:]}").exists() for k in (0, 1, 2)):
                raise PlantError(f"{name}: {src.name} looks open in Word or PowerPoint; save and close it first")
            plan[name] = (src, keep, key_for(name, piece, edits[name]))
        # The email first: a find that misses there stops the run before any app opens.
        for name, piece in sorted(pieces.items(), key=lambda kv: kv[1].app != "text"):
            src, keep, _ = plan[name]
            (stage / name).mkdir()
            guessed = sum(not e.get("anchors") for e in edits[name])
            print(f"{name}: planting {len(edits[name])} edits ({guessed} with anchors guessed)", flush=True)
            if piece.app in ("word", "powerpoint") and ENGINE == "python":
                make_python(name, piece, src, keep, edits[name], stage / name)
            elif piece.app == "word":
                make_word(office, name, piece, src, keep, edits[name], stage / name)
            elif piece.app == "powerpoint":
                make_powerpoint(office, name, piece, src, edits[name], stage / name)
            else:
                make_text(name, src, edits[name], stage / name)
    except PlantError as e:
        print(f"stopped: {e}\nNothing was written to the fixtures or keys.", file=sys.stderr)
        return 1
    finally:
        office.finish()
    for name, piece in pieces.items():
        src, keep, key = plan[name]
        write_outputs(name, piece, stage / name, keep, key, args.fixtures, args.keys)

    lines, _ = asyncio.run(check_keys(args.fixtures.name, args.fixtures.parent, args.keys.parent))
    mine, show = [], False
    for line in lines:
        if not line.startswith(" "):
            show = line.split(":", 1)[0] in pieces
        if show:
            mine.append(line)
    print("\n".join(mine))
    return 1 if any(line.endswith("to fix") for line in mine) else 0


if __name__ == "__main__":
    sys.exit(main())
