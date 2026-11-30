"""Read the genre from a release's .nfo file (scene nfo files are CP437 text)."""
from __future__ import annotations

import os
import re
import threading
from pathlib import Path
from typing import Optional

from .fsutil import MAX_DEPTH, extended, is_link_dir
from .tags import is_unknown_genre

MAX_NFO_BYTES = 512 * 1024
MAX_NFO_FILES = 5

# "Genre ....: Trance", "genre: Hip-Hop", "GENRE.....: Drum & Bass   |"
_GENRE_RE = re.compile(
    r"\bgenre\b[ \t._\-]*?(?::|=|>|\.\.)[ \t._:=>\-]*"
    r"([A-Za-z0-9][\x20-\x7E]*?)(?=[ \t]{2,}|[^\x20-\x7E]|$)",
    re.IGNORECASE | re.MULTILINE,
)
_TRAILING = " \t|*#=_-.:<>~"


def genre_from_text(text: str) -> Optional[str]:
    for match in _GENRE_RE.finditer(text):
        value = match.group(1).strip().rstrip(_TRAILING)
        if 2 <= len(value) <= 40 and re.search(r"[A-Za-z]", value) and not is_unknown_genre(value):
            return value
    return None


def _find_nfos(release: Path, cancel: Optional[threading.Event] = None) -> list:
    """Up to MAX_NFO_FILES .nfo files, the release folder first, then subfolders."""
    found: list = []
    stack = [(release, 0)]
    while stack and len(found) < MAX_NFO_FILES:
        if cancel is not None and cancel.is_set():
            from .core import Cancelled
            raise Cancelled()
        current, depth = stack.pop()
        try:
            with os.scandir(extended(current)) as entries:
                subdirs = []
                for entry in sorted(entries, key=lambda e: e.name.lower()):
                    if entry.is_dir(follow_symlinks=False):
                        if depth < MAX_DEPTH and not is_link_dir(entry):
                            subdirs.append((Path(entry.path), depth + 1))
                    elif entry.is_file(follow_symlinks=False) and entry.name.lower().endswith(".nfo"):
                        if len(found) < MAX_NFO_FILES:
                            found.append(Path(entry.path))
                stack.extend(reversed(subdirs))
        except OSError:
            continue
    return found


def find_genre(release: Path, cancel: Optional[threading.Event] = None) -> Optional[str]:
    """Genre from the first .nfo of the release (subfolders included) that states one."""
    for nfo in _find_nfos(Path(release), cancel):
        try:
            size = nfo.stat().st_size
            if size == 0 or size > MAX_NFO_BYTES:
                continue
            text = nfo.read_bytes().decode("cp437", errors="replace")
        except OSError:
            continue
        genre = genre_from_text(text)
        if genre:
            return genre
    return None
