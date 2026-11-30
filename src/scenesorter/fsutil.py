"""Small file system helpers shared by the scanner and the nfo reader."""
from __future__ import annotations

import os
from pathlib import Path

#: folders deeper than this inside a release are not searched (a loop can never run away)
MAX_DEPTH = 16
_REPARSE_POINT = 0x400  # Windows: symbolic links, junctions, mount points


def is_link(path: Path) -> bool:
    """Symlink or Windows junction. Links are never followed, because they can loop."""
    try:
        if os.path.islink(extended(path)):
            return True
        if os.name == "nt":
            attributes = getattr(os.lstat(extended(path)), "st_file_attributes", 0)
            return bool(attributes & _REPARSE_POINT)
        return False
    except OSError:
        return True


def is_link_dir(entry: "os.DirEntry") -> bool:
    """True for a directory entry that is a symlink or a junction (use on directories only)."""
    try:
        if entry.is_symlink():
            return True
        if os.name == "nt":
            attributes = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
            return bool(attributes & _REPARSE_POINT)
        return False
    except OSError:
        return True


def extended(path) -> str:
    """Windows long path form (``\\\\?\\C:\\...``) for paths near the 260 character limit.

    Everything else (other systems, normal length paths) is returned unchanged, so the
    normal case never goes through this.
    """
    text = os.fspath(path)
    if os.name != "nt" or text.startswith("\\\\?\\"):
        return text
    absolute = os.path.abspath(text)  # the length that counts is the full path, not the relative one
    if len(absolute) < 240:
        return text
    if absolute.startswith("\\\\"):
        return "\\\\?\\UNC\\" + absolute[2:]
    return "\\\\?\\" + absolute
