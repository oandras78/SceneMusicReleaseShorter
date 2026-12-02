"""Scanning, planning and executing the sort. No GUI or terminal code in here."""
from __future__ import annotations

import errno
import os
import re
import shutil
import tempfile
import threading
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional, Tuple

from . import nfo
from .fsutil import MAX_DEPTH, extended, is_link, is_link_dir
from .tags import is_unknown_genre, read_tags

AUDIO_EXTENSIONS = {
    ".mp3", ".flac", ".m4a", ".mp4", ".ogg", ".oga", ".opus", ".wma", ".ape", ".wv", ".aac", ".wav",
}

#: mode -> output folder created inside the destination
MODES: Dict[str, str] = {
    "letters": "MP3-ALPHABETICAL",
    "flat": "MP3-UNSORTED",
    "type": "MP3-TYPE",
    "group": "MP3-GROUP",
    "year": "MP3-YEAR",
    "genre": "MP3-GENRE",
    "artist": "MP3-ARTIST",
    "foreign": "MP3-FOREIGN",
}
OUTPUT_FOLDER_NAMES = {name.upper() for name in MODES.values()}

TYPE_TAGS = [
    "WEB", "DAB", "SAT", "LIVE", "FM", "STREAM", "EP", "SBD", "CABLE", "VLS", "DVBS",
    "BOOTLEG", "VINYL", "CDS", "CDM", "CDR", "DVD", "MCD",
]
FOREIGN_TAGS = ["SE", "DE", "PL", "NO", "DK", "FI", "NL", "FR", "CZ", "ES", "RU", "RO"]

MIN_RELEASE_NAME = 16  # scene release names are long and contain no spaces
MIN_FREE_BYTES = 20 * 1024 * 1024
YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}


class Cancelled(Exception):
    """The user asked to stop."""


class DiskFull(Exception):
    """No space left on the target drive."""


class NoRoom(Exception):
    """This one release does not fit on the target drive (the others may)."""


# --------------------------------------------------------------------- helpers

def clean_name(name: str, max_len: int = 100) -> str:
    """Make text usable as a folder name on Windows, macOS and Linux."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", (name or "").strip())
    name = re.sub(r"\s+", ".", name)[:max_len].strip(". ")
    if name and name.split(".")[0].upper() in _RESERVED:
        name = "_" + name
    return name


def is_release_name(name: str) -> bool:
    return len(name) >= MIN_RELEASE_NAME and not re.search(r"\s", name)


def audio_files(directory: Path, limit: Optional[int] = None,
                cancel: Optional[threading.Event] = None) -> List[Path]:
    """Non-empty audio files of a release (subfolders such as CD1/CD2 included).

    Symlinks and junctions are skipped, the depth is capped and ``cancel`` is checked, so a
    folder loop or a huge tree can neither run away nor block the Stop button.
    """
    found: List[Path] = []
    stack = [(Path(directory), 0)]
    while stack:
        _check(cancel)
        current, depth = stack.pop()
        try:
            with os.scandir(extended(current)) as entries:
                subdirs = []
                for entry in sorted(entries, key=lambda e: e.name.lower()):
                    if entry.is_dir(follow_symlinks=False):
                        if depth < MAX_DEPTH and not is_link_dir(entry):
                            subdirs.append((Path(entry.path), depth + 1))
                    elif entry.is_file(follow_symlinks=False) \
                            and Path(entry.name).suffix.lower() in AUDIO_EXTENSIONS:
                        try:
                            if entry.stat().st_size > 0:  # 0 byte files are ignored
                                found.append(Path(entry.path))
                        except OSError:
                            continue
                        if limit and len(found) >= limit:
                            return found
                stack.extend(reversed(subdirs))
        except OSError:
            continue
    return found


def directory_size(directory: Path, cancel: Optional[threading.Event] = None) -> int:
    """Bytes of everything copytree will copy: every file at every depth (links are not followed,
    so there is no loop to guard against and no depth limit that could under-count).

    Raises OSError when something cannot be read: a partial sum would look like a reliable
    number but could be too small."""
    total = 0
    stack = [Path(directory)]
    while stack:
        _check(cancel)
        current = stack.pop()
        try:
            with os.scandir(extended(current)) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        if not is_link_dir(entry):
                            stack.append(Path(entry.path))
                    elif entry.is_file(follow_symlinks=False):
                        total += entry.stat().st_size
        except OSError as exc:
            raise OSError(exc.errno, f"cannot read {current}: {exc.strerror or exc}") from exc
    return total


# ---------------------------------------------------------------------- config

@dataclass
class Config:
    source: Path
    modes: List[str]
    symlink: bool = False
    dest: Optional[Path] = None          # default: inside the source folder
    year_start: int = 2100               # newest year to include
    year_stop: int = 1900                # oldest year to include
    genre_fallback: Optional[str] = None  # folder for releases without any genre

    def validate(self) -> None:
        if not self.modes:
            raise ValueError("Select at least one sort mode.")
        for mode in self.modes:
            if mode not in MODES:
                raise ValueError(f"Unknown mode: {mode}")
        if len(self.modes) > 1 and not self.symlink:
            raise ValueError("Moving folders works with one mode at a time; use symbolic links to combine modes.")
        if not Path(self.source).is_dir():
            raise ValueError(f"Not a folder: {self.source}")
        if self.year_start < self.year_stop:
            self.year_start, self.year_stop = self.year_stop, self.year_start

    @property
    def dest_root(self) -> Path:
        return Path(self.dest or self.source)


@dataclass
class PlanItem:
    release: Path
    target: Path   # final path of the release (or of the link)
    mode: str


@dataclass
class Plan:
    mode: str
    items: List[PlanItem] = field(default_factory=list)
    unmatched: int = 0                      # name does not carry the info (no year, no type ...)
    warnings: List[str] = field(default_factory=list)  # releases skipped for a reason worth showing


@dataclass
class Result:
    done: int = 0
    skipped_exists: int = 0
    failed: int = 0
    errors: List[str] = field(default_factory=list)
    stopped: bool = False


ProgressFn = Callable[[int, int, str], None]   # (done, total, what is happening); total 0 = not known yet
LogFn = Callable[[str], None]                  # one finished line per release, for a window or a log


def _check(cancel: Optional[threading.Event]) -> None:
    if cancel is not None and cancel.is_set():
        raise Cancelled()


# -------------------------------------------------------------------- scanning

def _inside(path: Path, folder: Path) -> bool:
    try:
        resolved = path.resolve()
        base = folder.resolve()
    except OSError:
        return False
    return resolved == base or base in resolved.parents


def scan_releases(config: Config, cancel: Optional[threading.Event] = None) -> Iterator[Path]:
    """Yield release folders. Output folders, links and the insides of releases are never entered."""
    root = Path(config.source)
    excluded = {(config.dest_root / name).resolve() for name in MODES.values()}
    try:
        if config.dest_root.resolve() != root.resolve():
            excluded.add(config.dest_root.resolve())  # a separate destination is never searched
    except OSError:
        pass
    stack = [root]
    while stack:
        _check(cancel)
        current = stack.pop()
        try:
            with os.scandir(extended(current)) as entries:
                subdirs = sorted((Path(e.path) for e in entries if e.is_dir(follow_symlinks=False)),
                                 key=lambda p: p.name.lower())
        except OSError:
            continue
        for sub in subdirs:
            if is_link(sub) or sub.name.upper() in OUTPUT_FOLDER_NAMES:
                continue
            try:
                if sub.resolve() in excluded:
                    continue
            except OSError:
                continue
            if is_release_name(sub.name) and audio_files(sub, limit=1, cancel=cancel):
                if _inside(config.dest_root, sub):
                    raise ValueError(f"The destination folder {config.dest_root} is inside the release "
                                     f"{sub.name}. Choose a destination outside of every release.")
                yield sub
            else:
                stack.append(sub)


# ------------------------------------------------------------------------ keys

def _segments(name: str) -> List[str]:
    return name.split("-")


def key_letters(name: str) -> Optional[str]:
    if re.match(r"(?i)^va[-_]", name):
        return "VA"
    stripped = name.lstrip("_.-([ ")
    if not stripped:
        return "#"
    first = stripped[0]
    if first.isdigit():
        return "0-9"
    if not first.isalpha():
        return "#"
    base = unicodedata.normalize("NFD", first)[0]  # É -> E, Ö -> O: accented letters sort with their base letter
    return base.upper() if base.isalpha() else first.upper()


def key_group(name: str) -> Optional[str]:
    parts = _segments(name)
    group = parts[-1].strip() if len(parts) > 1 else ""
    return group if re.fullmatch(r"[A-Za-z0-9_.&!~+]{2,32}", group) else None


def key_type(name: str) -> Optional[str]:
    tokens = []
    for part in _segments(name)[1:-1]:
        tokens.extend(re.split(r"[_()\s]+", part.upper()))
    for tag in TYPE_TAGS:
        if tag in tokens:
            return tag
    return None


def key_foreign(name: str) -> Optional[str]:
    """Country tag such as -DK- or -SE- between artist and group (exact segment match)."""
    for part in _segments(name)[1:-1]:
        if part.upper() in FOREIGN_TAGS:
            return part.upper()
    return None


def key_year(name: str, config: Config) -> Optional[str]:
    def allowed(values: List[int]) -> List[int]:
        return [y for y in values if config.year_stop <= y <= config.year_start]

    # Scene names put the release year in a segment of its own (Artist-Album-WEB-2012-GRP);
    # years inside the title (remasters, "Best of 1999") only count when there is no such segment.
    own = allowed([int(part) for part in _segments(name)[1:-1] if YEAR_RE.fullmatch(part)])
    if own:
        return str(own[-1])
    anywhere = allowed([int(y) for y in YEAR_RE.findall(name)])
    return str(anywhere[-1]) if anywhere else None


# ------------------------------------------------------------------------ plan

def find_releases(config: Config, cancel: Optional[threading.Event] = None,
                  progress: Optional[ProgressFn] = None) -> List[Path]:
    """All release folders (a quick pass that only looks at names and whether audio is present)."""
    found: List[Path] = []
    for release in scan_releases(config, cancel):
        found.append(release)
        if progress:
            progress(len(found), 0, f"Searching releases... {len(found)} found: {release.name}")
    return found


def build_plan(config: Config, mode: str, cancel: Optional[threading.Event] = None,
               progress: Optional[ProgressFn] = None, releases: Optional[List[Path]] = None,
               log: Optional[LogFn] = None, log_plan: bool = False) -> Plan:
    if releases is None:
        releases = find_releases(config, cancel, progress)
    plan = Plan(mode=mode)
    canonical: Dict[str, str] = {}  # same key in different letter case -> one folder
    out_root = config.dest_root / MODES[mode]

    def canon(value: str) -> str:
        return canonical.setdefault(value.lower(), value)

    total = len(releases)
    for count, release in enumerate(releases, 1):
        _check(cancel)
        if progress:
            progress(count - 1, total, f"Planning {mode}: {release.name}")
        name = release.name
        key: Optional[str]
        if mode == "letters":
            key = key_letters(name)
        elif mode == "flat":
            key = ""
        elif mode == "type":
            key = key_type(name)
        elif mode == "group":
            key = key_group(name)
        elif mode == "year":
            key = key_year(name, config)
        elif mode == "foreign":
            key = key_foreign(name)
        elif mode == "genre":
            key = _genre_key(release, config, plan, cancel)
            if key is None:
                if log and log_plan:
                    log(f"[{count}/{total}] {name}  ->  skipped, no genre found")
                continue
        else:  # artist
            key = _artist_key(release, plan, cancel)
            if key is None:
                if log and log_plan:
                    log(f"[{count}/{total}] {name}  ->  skipped, no artist found")
                continue
        if key is None:
            plan.unmatched += 1
            if log and log_plan:
                log(f"[{count}/{total}] {name}  ->  skipped, no matching info for '{mode}'")
            continue
        folder = out_root / canon(key) if key else out_root
        plan.items.append(PlanItem(release=release, target=folder / name, mode=mode))
        if log and log_plan:
            log(f"[{count}/{total}] {name}  ->  {MODES[mode]}{os.sep}{canon(key)}" if key
                else f"[{count}/{total}] {name}  ->  {MODES[mode]}")
    if progress:
        progress(total, total, f"Planned {mode}")
    return plan


def _genre_key(release: Path, config: Config, plan: Plan,
               cancel: Optional[threading.Event] = None) -> Optional[str]:
    votes: Counter = Counter()
    shown: Dict[str, str] = {}
    for audio in audio_files(release, limit=5, cancel=cancel):
        tag = read_tags(audio).genre
        if not is_unknown_genre(tag):
            votes[tag.lower()] += 1
            shown.setdefault(tag.lower(), tag)
    # the genre most of the first files agree on; on a tie the first one found wins
    genre = shown[votes.most_common(1)[0][0]] if votes else ""
    if not genre:
        genre = nfo.find_genre(release, cancel) or ""
    genre = clean_name(genre)
    if not genre and config.genre_fallback:
        genre = clean_name(config.genre_fallback)
    if not genre:
        plan.warnings.append(f"No genre in tag or nfo: {release.name}")
        return None
    return genre


def _artist_key(release: Path, plan: Plan,
                cancel: Optional[threading.Event] = None) -> Optional[str]:
    artist = ""
    for audio in audio_files(release, limit=5, cancel=cancel):
        artist = read_tags(audio).artist
        if artist:
            break
    artist = clean_name(artist)
    if not artist:  # scene names start with the artist: Artist_Name-Album-2012-GRP
        first = release.name.split("-")[0]
        if first.upper() in ("VA", "VARIOUS", "VARIOUS_ARTISTS", "VARIOUS.ARTISTS"):
            first = "Various Artists"
        artist = clean_name(first.replace("_", " "))
    if not artist:
        plan.warnings.append(f"No artist in tag or name: {release.name}")
        return None
    return artist


# --------------------------------------------------------------------- execute

def _is_disk_full(exc: OSError) -> bool:
    return exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) in (39, 112)


def _same_device(a: Path, b: Path) -> bool:
    try:
        return os.stat(a).st_dev == os.stat(b).st_dev
    except OSError:
        return False


def free_space_ok(path: Path) -> Tuple[bool, int]:
    """(enough room for the new folders and links, free bytes). Unknown space counts as enough."""
    probe = Path(path)
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        free = shutil.disk_usage(extended(probe)).free
    except OSError:
        return True, -1
    return free >= MIN_FREE_BYTES, free


def execute(plan: Plan, config: Config, cancel: Optional[threading.Event] = None,
            progress: Optional[ProgressFn] = None, result: Optional[Result] = None,
            log: Optional[LogFn] = None) -> Result:
    result = result or Result()
    total = len(plan.items)
    index = 0
    current = ""
    last_done = ""
    try:
        ok, free = free_space_ok(config.dest_root)
        if not ok:
            raise DiskFull(f"Not enough free space ({free // 1024 // 1024} MB free, "
                           f"{MIN_FREE_BYTES // 1024 // 1024} MB needed). Nothing was changed.")
        for index, item in enumerate(plan.items, 1):
            _check(cancel)
            current = item.release.name
            verb = "Linking" if config.symlink else "Moving"
            if progress:
                progress(index - 1, total, f"{verb} {current}")  # items finished so far

            def note(text: str, _done=index - 1, _total=total) -> None:
                if progress:
                    progress(_done, _total, text)

            before = (result.done, result.skipped_exists, result.failed, len(result.errors))
            _apply(item, config, result, cancel, note)
            if result.done > before[0]:
                last_done = current
            if log:
                log(f"[{index}/{total}] {current}  ->  {_outcome(item, config, result, before)}")
            if progress:
                progress(index, total, f"Finished {current}")
            current = ""
    except Cancelled as exc:
        _stopped(result, "Stopped by user.", exc, current, last_done, total - index + (0 if current else 1))
    except KeyboardInterrupt as exc:  # Ctrl+C in the command line version
        _stopped(result, "Interrupted (Ctrl+C).", exc, current, last_done, total - index + (0 if current else 1))
    except DiskFull as exc:
        result.stopped = True
        result.errors.append(f"STOPPED: {exc}" + (f" {exc.leftover}" if getattr(exc, "leftover", "") else ""))
    return result


def _outcome(item: PlanItem, config: Config, result: Result, before: tuple) -> str:
    """What happened to one release, in a few words, for the log."""
    if result.done > before[0]:
        try:
            where = item.target.parent.relative_to(config.dest_root)
        except ValueError:
            where = item.target.parent
        text = f"{'linked' if config.symlink else 'moved'} to {where}"
        if len(result.errors) > before[3]:
            text += f" (note: {result.errors[-1]})"
        return text
    if result.skipped_exists > before[1]:
        return "skipped, the target already exists"
    if result.failed > before[2]:
        return f"FAILED: {result.errors[-1] if len(result.errors) > before[3] else 'see the messages'}"
    return "nothing to do"


def _stopped(result: Result, why: str, exc: BaseException, current: str, last_done: str, remaining: int) -> None:
    """Say exactly where a stop happened: what finished, what was cut off, what was never started."""
    result.stopped = True
    result.errors.append(why)
    if last_done:
        result.errors.append(f"Last release finished: {last_done}")
    if current:
        result.errors.append(f"Cut off while handling: {current} (its original is intact)")
    if getattr(exc, "leftover", ""):
        result.errors.append(exc.leftover)
    if remaining > 0:
        result.errors.append(f"{remaining} release(s) were not processed.")


def _missing_folders(directory: Path, stop: Path) -> List[Path]:
    """The folders between ``stop`` and ``directory`` that do not exist yet (deepest first)."""
    missing: List[Path] = []
    while directory != stop and stop in directory.parents and not os.path.lexists(directory):
        missing.append(directory)
        directory = directory.parent
    return missing


def _remove_created(created: List[Path]) -> None:
    """Remove only folders this run created (and only while they are still empty)."""
    for directory in created:
        try:
            directory.rmdir()
        except OSError:
            return


def _apply(item: PlanItem, config: Config, result: Result,
           cancel: Optional[threading.Event] = None, note: Optional[Callable[[str], None]] = None) -> None:
    source, target = item.release, item.target
    if not source.is_dir():
        return  # moved away together with its parent
    if os.path.lexists(target):
        result.skipped_exists += 1
        return
    created = _missing_folders(target.parent, config.dest_root)  # what this release has to create itself
    try:
        Path(extended(target.parent)).mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        _remove_created(created)
        if _is_disk_full(exc):
            raise DiskFull(f"Disk is full while creating {target.parent}") from exc
        result.failed += 1
        result.errors.append(f"Cannot create folder {target.parent}: {exc}")
        return
    succeeded = False
    try:
        if config.symlink:
            os.symlink(source.resolve(), extended(target), target_is_directory=True)
        else:
            leftover = _move(source, target, cancel, note)
            if leftover:
                result.errors.append(leftover)
        result.done += 1
        succeeded = True
    except (DiskFull, Cancelled):
        raise
    except NoRoom as exc:
        result.failed += 1
        result.errors.append(f"{source.name}: {exc}")
    except FileExistsError:  # somebody created the target after the check: never replace it
        result.skipped_exists += 1
    except OSError as exc:
        extra = f" {exc.leftover}" if getattr(exc, "leftover", "") else ""
        if _is_disk_full(exc):
            full = DiskFull(f"Disk is full while handling {source.name}")
            full.leftover = extra.strip()
            raise full from exc
        result.failed += 1
        hint = " (symbolic links need administrator rights or Developer Mode on Windows)" \
            if config.symlink and os.name == "nt" else ""
        result.errors.append(f"{source.name}: {exc}{hint}{extra}")
    finally:
        if not succeeded:
            _remove_created(created)


def _rename_no_replace(source: Path, target: Path) -> None:
    """Rename a folder, and fail with FileExistsError if ``target`` appeared in the meantime.

    Windows already refuses to rename onto an existing folder. POSIX would silently replace an
    empty one (or, with a non-empty one, fail with a different error), so there the target is
    first claimed with mkdir, which is atomic and fails if somebody else created it.
    """
    if os.name == "nt":
        os.rename(extended(source), extended(target))
        return
    os.mkdir(target)  # the claim: FileExistsError if another process got there first
    try:
        os.rename(source, target)  # replaces only the empty folder we just made
    except BaseException:
        try:
            os.rmdir(target)
        except OSError:
            pass
        raise


def _copy_checking_cancel(cancel: Optional[threading.Event], note: Optional[Callable[[str], None]] = None):
    last = [0.0]

    def copy(src, dst, **kwargs):
        _check(cancel)
        if note and time.monotonic() - last[0] > 0.15:  # a status line, not one message per file
            last[0] = time.monotonic()
            note(f"Copying {Path(src).name}")
        return shutil.copy2(src, dst, **kwargs)
    return copy


def _remove_partial(partial: Path, exc: BaseException) -> None:
    """Delete a half copy and make sure it is really gone; if not, tell the user where it is."""
    shutil.rmtree(partial, ignore_errors=True)
    if os.path.lexists(partial):
        exc.leftover = f"A half copy could not be deleted, remove this folder by hand: {partial}"  # type: ignore[attr-defined]


def _move(source: Path, target: Path, cancel: Optional[threading.Event] = None,
          note: Optional[Callable[[str], None]] = None) -> Optional[str]:
    """Move a release folder. Returns a warning if the copy succeeded but the source could not be removed.

    On the same drive this is a rename. Between drives the folder is copied into a uniquely named
    temporary folder next to the target (two running copies of the program never share one) and
    renamed into place only when the copy is complete, so an interrupted copy (error, Stop,
    Ctrl+C) never leaves something that looks like a finished release. The source is deleted
    only after that, and a finished copy is never deleted.
    """
    if _same_device(source, target.parent):
        try:
            _rename_no_replace(source, target)  # instant, needs no extra space
            return None
        except OSError as exc:
            if exc.errno != errno.EXDEV and getattr(exc, "winerror", None) != 17:
                raise
    try:
        needed = directory_size(source, cancel)
    except OSError as exc:  # an unreadable file would make the space check unreliable and the copy fail later
        raise NoRoom(f"the size could not be measured ({exc}), skipped") from exc
    free = shutil.disk_usage(extended(target.parent)).free
    needed += needed // 50  # ~2 % for cluster rounding and folder entries
    if free < needed + MIN_FREE_BYTES:
        raise NoRoom(f"not enough space to move {needed // 1024 // 1024} MB "
                     f"({free // 1024 // 1024} MB free), skipped")
    partial = Path(tempfile.mkdtemp(prefix=f".{target.name[:60]}.", suffix=".partial",
                                    dir=extended(target.parent)))
    try:
        shutil.copytree(extended(source), partial, symlinks=True, dirs_exist_ok=True,
                        copy_function=_copy_checking_cancel(cancel, note))
        _check(cancel)  # Stop pressed during the last file: do not finish the move
        if os.path.lexists(target):  # somebody else created it while we were copying
            raise FileExistsError(errno.EEXIST, "target appeared during the copy", str(target))
        _rename_no_replace(partial, target)
    except BaseException as exc:  # includes Cancelled and KeyboardInterrupt; the source is still complete
        _remove_partial(partial, exc)
        raise
    try:
        shutil.rmtree(extended(source))
    except OSError as exc:
        shutil.rmtree(extended(source), ignore_errors=True)
        if os.path.lexists(source):
            return (f"{source.name}: copied to {target} but the original could not be fully removed "
                    f"({exc}). Delete it by hand.")
    return None


def run(config: Config, cancel: Optional[threading.Event] = None, progress: Optional[ProgressFn] = None,
        dry_run: bool = False, log: Optional[LogFn] = None) -> Tuple[List[Plan], Result]:
    """Plan (and unless dry_run, execute) every selected mode.

    ``progress`` reports the whole job as one bar: for every mode N steps of planning and, when
    something is really changed, N steps of moving (N = releases found). ``log`` gets one line
    per release, as it happens.
    """
    config.validate()
    plans: List[Plan] = []
    result = Result()
    modes = list(config.modes)
    releases: Optional[List[Path]] = None
    n = 0
    per_mode = overall = 0

    def stage(base: int, size: int) -> Optional[ProgressFn]:
        if not progress:
            return None

        def report(done: int, total: int, message: str) -> None:
            if total == 0 or overall == 0:
                progress(done, 0, message)  # searching: the size of the job is not known yet
            else:
                progress(min(base + done * size // total, overall), overall, message)
        return report

    for index, mode in enumerate(modes):
        try:
            if releases is None:
                releases = find_releases(config, cancel, stage(0, 0))
                if index == 0:
                    n = len(releases)
                    per_mode = n * (1 if dry_run else 2)
                    overall = per_mode * len(modes)
                    if log:
                        log(f"Found {n} release(s)." if n else "No releases found.")
            plan = build_plan(config, mode, cancel, stage(index * per_mode, n), releases, log, log_plan=dry_run)
        except (Cancelled, KeyboardInterrupt) as exc:
            result.stopped = True
            result.errors.append("Stopped by user." if isinstance(exc, Cancelled) else "Interrupted (Ctrl+C).")
            result.errors.append(f"Stopped while scanning for mode '{mode}': nothing was changed for this mode"
                                 + (f", {result.done} release(s) were already handled by earlier modes."
                                    if result.done else "."))
            break
        plans.append(plan)
        if dry_run:
            continue
        if log and len(modes) > 1:
            log(f"--- mode: {mode} ---")
        execute(plan, config, cancel, stage(index * per_mode + n, n), result, log)
        if result.stopped:
            break
        if not config.symlink:
            releases = None  # the folders moved: look again for the next mode
    return plans, result
