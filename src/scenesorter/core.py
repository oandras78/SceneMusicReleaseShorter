"""Scanning, planning and executing the sort. No GUI or terminal code in here."""
from __future__ import annotations

import errno
import os
import re
import shutil
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional, Tuple

from . import nfo
from .fsutil import MAX_DEPTH, is_link, is_link_dir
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
            with os.scandir(current) as entries:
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
    total = 0
    stack = [(Path(directory), 0)]
    while stack:
        _check(cancel)
        current, depth = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        if depth < MAX_DEPTH and not is_link_dir(entry):
                            stack.append((Path(entry.path), depth + 1))
                    elif entry.is_file(follow_symlinks=False):
                        try:
                            total += entry.stat().st_size
                        except OSError:
                            continue
        except OSError:
            continue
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


ProgressFn = Callable[[int, int, str], None]


def _check(cancel: Optional[threading.Event]) -> None:
    if cancel is not None and cancel.is_set():
        raise Cancelled()


# -------------------------------------------------------------------- scanning

def scan_releases(config: Config, cancel: Optional[threading.Event] = None) -> Iterator[Path]:
    """Yield release folders. Output folders, links and the insides of releases are never entered."""
    root = Path(config.source)
    excluded = {(config.dest_root / name).resolve() for name in MODES.values()}
    stack = [root]
    while stack:
        _check(cancel)
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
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
    return first.upper() if first.isalpha() else "#"


def key_group(name: str) -> Optional[str]:
    parts = _segments(name)
    group = parts[-1].strip() if len(parts) > 1 else ""
    return group if re.fullmatch(r"[A-Za-z0-9_.&!]{2,24}", group) else None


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
    years = [int(y) for y in YEAR_RE.findall(name)]
    years = [y for y in years if config.year_stop <= y <= config.year_start]
    return str(years[-1]) if years else None


# ------------------------------------------------------------------------ plan

def build_plan(config: Config, mode: str, cancel: Optional[threading.Event] = None,
               progress: Optional[ProgressFn] = None) -> Plan:
    plan = Plan(mode=mode)
    canonical: Dict[str, str] = {}  # same key in different letter case -> one folder
    out_root = config.dest_root / MODES[mode]

    def canon(value: str) -> str:
        return canonical.setdefault(value.lower(), value)

    count = 0
    for release in scan_releases(config, cancel):
        _check(cancel)
        count += 1
        if progress and count % 25 == 0:
            progress(count, 0, f"Scanning... {count} releases")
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
                continue
        else:  # artist
            key = _artist_key(release, plan, cancel)
            if key is None:
                continue
        if key is None:
            plan.unmatched += 1
            continue
        folder = out_root / canon(key) if key else out_root
        plan.items.append(PlanItem(release=release, target=folder / name, mode=mode))
    return plan


def _genre_key(release: Path, config: Config, plan: Plan,
               cancel: Optional[threading.Event] = None) -> Optional[str]:
    genre = ""
    for audio in audio_files(release, limit=5, cancel=cancel):
        tag = read_tags(audio).genre
        if not is_unknown_genre(tag):
            genre = tag
            break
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
        free = shutil.disk_usage(probe).free
    except OSError:
        return True, -1
    return free >= MIN_FREE_BYTES, free


def execute(plan: Plan, config: Config, cancel: Optional[threading.Event] = None,
            progress: Optional[ProgressFn] = None, result: Optional[Result] = None) -> Result:
    result = result or Result()
    total = len(plan.items)
    try:
        ok, free = free_space_ok(config.dest_root)
        if not ok:
            raise DiskFull(f"Not enough free space ({free // 1024 // 1024} MB free, "
                           f"{MIN_FREE_BYTES // 1024 // 1024} MB needed). Nothing was changed.")
        for index, item in enumerate(plan.items, 1):
            _check(cancel)
            if progress:
                progress(index, total, item.release.name)
            _apply(item, config, result, cancel)
    except Cancelled:
        result.stopped = True
        result.errors.append("Stopped by user.")
    except DiskFull as exc:
        result.stopped = True
        result.errors.append(f"STOPPED: {exc}")
    return result


def _apply(item: PlanItem, config: Config, result: Result,
           cancel: Optional[threading.Event] = None) -> None:
    source, target = item.release, item.target
    if not source.is_dir():
        return  # moved away together with its parent
    if os.path.lexists(target):
        result.skipped_exists += 1
        return
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        if _is_disk_full(exc):
            raise DiskFull(f"Disk is full while creating {target.parent}") from exc
        result.failed += 1
        result.errors.append(f"Cannot create folder {target.parent}: {exc}")
        return
    try:
        if config.symlink:
            os.symlink(source.resolve(), target, target_is_directory=True)
        else:
            leftover = _move(source, target, cancel)
            if leftover:
                result.errors.append(leftover)
        result.done += 1
    except (DiskFull, Cancelled):
        raise
    except NoRoom as exc:
        result.failed += 1
        result.errors.append(f"{source.name}: {exc}")
    except OSError as exc:
        if _is_disk_full(exc):
            raise DiskFull(f"Disk is full while handling {source.name}") from exc
        result.failed += 1
        hint = " (symbolic links need administrator rights or Developer Mode on Windows)" \
            if config.symlink and os.name == "nt" else ""
        result.errors.append(f"{source.name}: {exc}{hint}")


def _copy_checking_cancel(cancel: Optional[threading.Event]):
    def copy(src, dst, **kwargs):
        _check(cancel)
        return shutil.copy2(src, dst, **kwargs)
    return copy


def _move(source: Path, target: Path, cancel: Optional[threading.Event] = None) -> Optional[str]:
    """Move a release folder. Returns a warning if the copy succeeded but the source could not be removed.

    On the same drive this is a rename. Between drives the folder is copied under a temporary
    name next to the target and renamed into place only when the copy is complete, so an
    interrupted copy (error, Stop, Ctrl+C) never leaves something that looks like a finished
    release. The source is deleted only after that, and a finished copy is never deleted.
    """
    if _same_device(source, target.parent):
        try:
            os.rename(source, target)  # instant, needs no extra space
            return None
        except OSError as exc:
            if exc.errno != errno.EXDEV and getattr(exc, "winerror", None) != 17:
                raise
    needed = directory_size(source, cancel)
    free = shutil.disk_usage(target.parent).free
    if free < needed + MIN_FREE_BYTES:
        raise NoRoom(f"not enough space to move {needed // 1024 // 1024} MB "
                     f"({free // 1024 // 1024} MB free), skipped")
    partial = target.parent / f".{target.name}.partial"
    shutil.rmtree(partial, ignore_errors=True)  # leftover of a killed earlier run
    try:
        shutil.copytree(source, partial, symlinks=True, copy_function=_copy_checking_cancel(cancel))
        os.rename(partial, target)
    except BaseException:  # includes Cancelled and KeyboardInterrupt; the source is still complete
        shutil.rmtree(partial, ignore_errors=True)
        raise
    try:
        shutil.rmtree(source)
    except OSError as exc:
        shutil.rmtree(source, ignore_errors=True)
        if source.exists():
            return (f"{source.name}: copied to {target} but the original could not be fully removed "
                    f"({exc}). Delete it by hand.")
    return None


def run(config: Config, cancel: Optional[threading.Event] = None, progress: Optional[ProgressFn] = None,
        dry_run: bool = False) -> Tuple[List[Plan], Result]:
    """Plan (and unless dry_run, execute) every selected mode."""
    config.validate()
    plans: List[Plan] = []
    result = Result()
    for mode in config.modes:
        try:
            plan = build_plan(config, mode, cancel, progress)
        except Cancelled:
            result.stopped = True
            result.errors.append("Stopped by user.")
            break
        plans.append(plan)
        if dry_run:
            continue
        execute(plan, config, cancel, progress, result)
        if result.stopped:
            break
    return plans, result
