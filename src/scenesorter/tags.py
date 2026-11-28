"""Minimal audio tag reading (genre and artist only).

MP3 (ID3v2.2/2.3/2.4 and ID3v1) and FLAC (Vorbis comment) are read with the
built-in parsers below, so the common scene formats need no extra packages.
Other formats (m4a, ogg, opus, wma, ape, wv ...) are read with ``mutagen`` when
it is installed (``pip install mutagen``); without it they simply have no tags.
"""
from __future__ import annotations

import re
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

ID3V1_GENRES = [
    "Blues", "Classic Rock", "Country", "Dance", "Disco", "Funk", "Grunge", "Hip-Hop",
    "Jazz", "Metal", "New Age", "Oldies", "Other", "Pop", "R&B", "Rap", "Reggae", "Rock",
    "Techno", "Industrial", "Alternative", "Ska", "Death Metal", "Pranks", "Soundtrack",
    "Euro-Techno", "Ambient", "Trip-Hop", "Vocal", "Jazz+Funk", "Fusion", "Trance",
    "Classical", "Instrumental", "Acid", "House", "Game", "Sound Clip", "Gospel", "Noise",
    "Alt. Rock", "Bass", "Soul", "Punk", "Space", "Meditative", "Instrumental Pop",
    "Instrumental Rock", "Ethnic", "Gothic", "Darkwave", "Techno-Industrial", "Electronic",
    "Pop-Folk", "Eurodance", "Dream", "Southern Rock", "Comedy", "Cult", "Gangsta",
    "Top 40", "Christian Rap", "Pop/Funk", "Jungle", "Native American", "Cabaret",
    "New Wave", "Psychedelic", "Rave", "Showtunes", "Trailer", "Lo-Fi", "Tribal",
    "Acid Punk", "Acid Jazz", "Polka", "Retro", "Musical", "Rock & Roll", "Hard Rock",
    # Winamp extensions
    "Folk", "Folk-Rock", "National Folk", "Swing", "Fast Fusion", "Bebop", "Latin",
    "Revival", "Celtic", "Bluegrass", "Avantgarde", "Gothic Rock", "Progressive Rock",
    "Psychedelic Rock", "Symphonic Rock", "Slow Rock", "Big Band", "Chorus",
    "Easy Listening", "Acoustic", "Humour", "Speech", "Chanson", "Opera", "Chamber Music",
    "Sonata", "Symphony", "Booty Bass", "Primus", "Porn Groove", "Satire", "Slow Jam",
    "Club", "Tango", "Samba", "Folklore", "Ballad", "Power Ballad", "Rhythmic Soul",
    "Freestyle", "Duet", "Punk Rock", "Drum Solo", "A Cappella", "Euro-House", "Dance Hall",
]

_UNKNOWN_GENRES = {"", "unknown", "other", "n/a", "none", "(255)", "255"}


@dataclass
class Tags:
    genre: str = ""
    artist: str = ""


def is_unknown_genre(genre: Optional[str]) -> bool:
    return (genre or "").strip().lower() in _UNKNOWN_GENRES


def normalize_genre(raw: str) -> str:
    """Turn ID3 genre strings like ``(17)Rock``, ``(17)`` or ``17`` into a name."""
    raw = (raw or "").strip()
    match = re.match(r"^\((\d+)\)(.*)$", raw)
    if match:
        rest = match.group(2).strip()
        if rest:
            return rest
        raw = match.group(1)
    if raw.isdigit():
        index = int(raw)
        return ID3V1_GENRES[index] if index < len(ID3V1_GENRES) else ""
    if raw in ("(RX)", "RX"):
        return "Remix"
    if raw in ("(CR)", "CR"):
        return "Cover"
    return raw


# --------------------------------------------------------------------- ID3v2

def _synchsafe(data: bytes) -> int:
    value = 0
    for byte in data:
        value = (value << 7) | (byte & 0x7F)
    return value


def _decode_text(data: bytes) -> str:
    if not data:
        return ""
    encoding, body = data[0], data[1:]
    try:
        if encoding == 0:
            text = body.decode("latin-1")
        elif encoding == 1:
            text = body.decode("utf-16")
        elif encoding == 2:
            text = body.decode("utf-16-be")
        else:
            text = body.decode("utf-8")
    except UnicodeDecodeError:
        text = body.decode("latin-1", errors="replace")
    return text.split("\x00")[0].strip()


def _read_id3v2(handle) -> Tags:
    header = handle.read(10)
    if len(header) < 10 or header[:3] != b"ID3":
        return Tags()
    major, flags = header[3], header[5]
    size = _synchsafe(header[6:10])
    if major not in (2, 3, 4) or size > 32 * 1024 * 1024:
        return Tags()
    data = handle.read(size)
    if flags & 0x80 and major < 4:  # unsynchronisation of the whole tag
        data = data.replace(b"\xff\x00", b"\xff")
    pos = 0
    if flags & 0x40 and major >= 3 and len(data) >= 4:  # extended header
        ext = _synchsafe(data[:4]) if major == 4 else struct.unpack(">I", data[:4])[0] + 4
        pos = min(ext, len(data))
    ids = {
        2: {"TCO": "genre", "TP1": "artist", "TP2": "albumartist"},
        3: {"TCON": "genre", "TPE1": "artist", "TPE2": "albumartist"},
        4: {"TCON": "genre", "TPE1": "artist", "TPE2": "albumartist"},
    }[major]
    found = {}
    head = 6 if major == 2 else 10
    idlen = 3 if major == 2 else 4
    while pos + head <= len(data):
        frame_id = data[pos:pos + idlen]
        if frame_id[:1] == b"\x00":
            break  # padding
        raw_size = data[pos + idlen:pos + head - (0 if major == 2 else 2)]
        if major == 2:
            frame_size = int.from_bytes(raw_size, "big")
        elif major == 3:
            frame_size = struct.unpack(">I", raw_size)[0]
        else:
            frame_size = _synchsafe(raw_size)
        body_start = pos + head
        body = data[body_start:body_start + frame_size]
        name = ids.get(frame_id.decode("latin-1", errors="replace"))
        if name and name not in found:
            found[name] = _decode_text(body)
        pos = body_start + frame_size
        if frame_size <= 0:
            break
    return Tags(
        genre=normalize_genre(found.get("genre", "")),
        artist=found.get("artist") or found.get("albumartist", ""),
    )


def _read_id3v1(handle, file_size: int) -> Tags:
    if file_size < 128:
        return Tags()
    handle.seek(file_size - 128)
    block = handle.read(128)
    if block[:3] != b"TAG":
        return Tags()
    artist = block[33:63].split(b"\x00")[0].decode("latin-1").strip()
    index = block[127]
    genre = ID3V1_GENRES[index] if index < len(ID3V1_GENRES) else ""
    return Tags(genre=genre, artist=artist)


# ---------------------------------------------------------------------- FLAC

def _read_flac(handle) -> Tags:
    head = handle.read(10)
    if head[:3] == b"ID3" and len(head) == 10:  # some taggers put an ID3v2 tag in front of the stream
        size = ((head[6] & 0x7F) << 21) | ((head[7] & 0x7F) << 14) | ((head[8] & 0x7F) << 7) | (head[9] & 0x7F)
        handle.seek(10 + size)
    else:
        handle.seek(0)
    if handle.read(4) != b"fLaC":
        return Tags()
    for _ in range(64):
        header = handle.read(4)
        if len(header) < 4:
            break
        last, block_type = bool(header[0] & 0x80), header[0] & 0x7F
        length = int.from_bytes(header[1:4], "big")
        if block_type == 4 and length < 16 * 1024 * 1024:
            block = handle.read(length)
            return _parse_vorbis_comment(block)
        handle.seek(length, 1)
        if last:
            break
    return Tags()


def _parse_vorbis_comment(block: bytes) -> Tags:
    try:
        pos = 4 + struct.unpack("<I", block[:4])[0]
        count = struct.unpack("<I", block[pos:pos + 4])[0]
        pos += 4
        values = {}
        for _ in range(count):
            length = struct.unpack("<I", block[pos:pos + 4])[0]
            entry = block[pos + 4:pos + 4 + length].decode("utf-8", errors="replace")
            pos += 4 + length
            if "=" in entry:
                key, value = entry.split("=", 1)
                value = value.strip()
                if value and not values.get(key.upper()):  # first non-empty value of a repeated field
                    values[key.upper()] = value
    except (struct.error, IndexError):
        return Tags()
    artist = values.get("ARTIST") or values.get("ALBUMARTIST") or values.get("PERFORMER", "")
    return Tags(genre=normalize_genre(values.get("GENRE", "")), artist=artist)


# ------------------------------------------------------------------- mutagen

def _read_mutagen(path: Path) -> Tags:
    try:
        import mutagen  # type: ignore
    except ImportError:
        return Tags()
    try:
        audio = mutagen.File(str(path), easy=True)
        if audio is None or not audio.tags:
            return Tags()

        def first(key: str) -> str:
            for value in audio.tags.get(key) or []:  # a tag can hold several values
                if str(value).strip():
                    return str(value).strip()
            return ""

        return Tags(
            genre=normalize_genre(first("genre")),
            artist=first("artist") or first("albumartist"),
        )
    except Exception:  # damaged file, unsupported tag type ...
        return Tags()


def read_tags(path: Path) -> Tags:
    """Read genre and artist. Never raises: damaged or empty files give empty tags."""
    path = Path(path)
    suffix = path.suffix.lower()
    result = Tags()
    try:
        size = path.stat().st_size
        if size == 0:
            return result
        with open(path, "rb") as handle:
            if suffix == ".flac":
                result = _read_flac(handle)
            elif suffix in (".mp3", ".aac", ".wav"):
                handle.seek(0)
                v2 = _read_id3v2(handle)
                result = v2
                if is_unknown_genre(v2.genre) or not v2.artist:
                    v1 = _read_id3v1(handle, size)
                    if is_unknown_genre(result.genre):
                        result.genre = v1.genre
                    if not result.artist:
                        result.artist = v1.artist
    except (OSError, ValueError, struct.error):
        result = Tags()
    if suffix != ".mp3" and not result.genre and not result.artist:
        result = _read_mutagen(path)
    return result
