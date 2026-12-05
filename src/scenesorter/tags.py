"""Minimal audio tag reading (genre and artist only).

MP3 (ID3v2.2/2.3/2.4 and ID3v1), FLAC (Vorbis comment) and WAV (RIFF INFO or an
embedded ID3 chunk) are read with the built-in parsers below, so the common scene formats
need no extra packages. Whatever the built-in parser could not find (genre or artist) is
filled in field by field from ``mutagen`` when it is installed. Other formats (m4a, ogg, opus, wma, ape, wv ...) are read with ``mutagen`` when
it is installed (``pip install mutagen``); without it they simply have no tags.
"""
from __future__ import annotations

import io
import os
import re
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from .fsutil import extended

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
    text = (genre or "").strip().lower()
    # no letter or digit at all (garbage such as a mis-decoded byte order mark) is not a genre either
    if text.startswith(("þÿ", "ÿþ")):  # a UTF-16 byte order mark read as latin-1
        return True
    return text in _UNKNOWN_GENRES or not any(ch.isalnum() for ch in text)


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


def _decode_values(data: bytes) -> List[str]:
    """All non-empty values of an ID3 text frame (a NUL separates several values)."""
    if not data:
        return []
    encoding, body = data[0], data[1:]
    if body[:2] in (b"\xff\xfe", b"\xfe\xff"):
        encoding = 1  # a byte order mark means UTF-16, whatever the encoding byte claims (many taggers get this wrong)
    if encoding in (1, 2):
        body = body[:len(body) & ~1]  # a stray byte after the terminator (seen in the wild) would break UTF-16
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
        text = body.decode("utf-16" if encoding in (1, 2) else "latin-1", errors="replace")
    text = text.replace("\ufeff", "")
    return [part.strip() for part in text.split("\x00") if part.strip()]


def _decode_text(data: bytes) -> str:
    values = _decode_values(data)
    return values[0] if values else ""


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
    found: dict = {}
    head = 6 if major == 2 else 10
    idlen = 3 if major == 2 else 4
    while pos + head <= len(data):
        frame_id = data[pos:pos + idlen]
        if frame_id[:1] == b"\x00":
            break  # padding
        if major == 2:
            frame_size = int.from_bytes(data[pos + 3:pos + 6], "big")
            format_flags = 0
        elif major == 3:
            frame_size = struct.unpack(">I", data[pos + 4:pos + 8])[0]
            format_flags = data[pos + 9]
        else:
            frame_size = _synchsafe(data[pos + 4:pos + 8])
            format_flags = data[pos + 9]
        body_start = pos + head
        if frame_size <= 0 or body_start + frame_size > len(data):
            break  # damaged frame: keep what was read so far, never run past the tag
        body = data[body_start:body_start + frame_size]
        pos = body_start + frame_size
        name = ids.get(frame_id.decode("latin-1", errors="replace"))
        if not name:
            continue
        body = _frame_payload(body, major, format_flags)
        if body is None:
            continue  # compressed or encrypted frame
        found.setdefault(name, []).extend(_decode_values(body))
    genre = ""
    for value in found.get("genre", []):
        candidate = normalize_genre(value)
        if not is_unknown_genre(candidate):
            genre = candidate
            break
    artists = found.get("artist") or found.get("albumartist") or [""]
    return Tags(genre=genre, artist=artists[0])


def _frame_payload(body: bytes, major: int, format_flags: int) -> Optional[bytes]:
    """Apply the per-frame flags of ID3v2.3/2.4; None for frames that cannot be read (compressed, encrypted)."""
    if major == 3:
        if format_flags & 0xC0:  # compression, encryption
            return None
        if format_flags & 0x20:  # grouping identity byte
            body = body[1:]
        return body
    if major == 4:
        if format_flags & 0x0C:  # compression, encryption
            return None
        if format_flags & 0x40:  # grouping identity byte
            body = body[1:]
        if format_flags & 0x01:  # data length indicator
            body = body[4:]
        if format_flags & 0x02:  # unsynchronisation of this frame
            body = body.replace(b"\xff\x00", b"\xff")
    return body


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


# ----------------------------------------------------------------------- WAV

def _riff_text(data: bytes) -> str:
    data = data.split(b"\x00")[0]
    try:
        return data.decode("utf-8").strip()
    except UnicodeDecodeError:
        return data.decode("latin-1").strip()


def _read_wav(handle) -> Tags:
    """RIFF INFO (IART, IGNR) and an embedded ID3 chunk (``id3 ``), whichever the file has."""
    head = handle.read(12)
    if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
        return Tags()
    riff_end = 8 + struct.unpack("<I", head[4:8])[0]  # nothing outside the declared RIFF block counts
    info = Tags()
    embedded = Tags()
    for _ in range(2000):
        position = handle.tell()
        if position + 8 > riff_end:
            break
        chunk = handle.read(8)
        if len(chunk) < 8:
            break
        chunk_id, length = chunk[:4], struct.unpack("<I", chunk[4:])[0]
        if position + 8 + length > riff_end:
            break  # chunk claims to reach past the end of the RIFF block: damaged, stop here
        # the pad byte of an odd sized chunk counts only if it is still inside the block
        padded = length + (length & 1) if position + 8 + length + (length & 1) <= riff_end else length
        if chunk_id == b"LIST" and length >= 4 and length < 1024 * 1024:
            body = handle.read(padded)
            if body[:4] == b"INFO":
                pos = 4
                while pos + 8 <= len(body):
                    sub_id, sub_len = body[pos:pos + 4], struct.unpack("<I", body[pos + 4:pos + 8])[0]
                    if pos + 8 + sub_len > min(len(body), length):
                        break  # sub-chunk reaches outside the INFO list: damaged, keep what was read
                    text = _riff_text(body[pos + 8:pos + 8 + sub_len])
                    if sub_id == b"IART" and text and not info.artist:
                        info.artist = text
                    elif sub_id == b"IGNR" and text and not info.genre:
                        info.genre = normalize_genre(text)
                    pos += 8 + sub_len + (sub_len & 1)
        elif chunk_id.lower() == b"id3 " and length < 32 * 1024 * 1024:
            embedded = _read_id3v2(io.BytesIO(handle.read(padded)))
        else:
            handle.seek(padded, 1)
    return _merge(embedded, info)


def _merge(primary: Tags, extra: Tags) -> Tags:
    """Field by field: keep what ``primary`` found and only fill in what it is missing."""
    genre = primary.genre if not is_unknown_genre(primary.genre) else extra.genre
    return Tags(genre=genre, artist=primary.artist or extra.artist)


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
        audio = mutagen.File(extended(path), easy=True)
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
    """Read genre and artist. Never raises: damaged or empty files give empty tags.

    The built-in reader goes first; a missing genre or artist is then filled in from mutagen
    (when installed), so a file that has only one of them still gives both.
    """
    path = Path(path)
    suffix = path.suffix.lower()
    result = Tags()
    try:
        size = os.stat(extended(path)).st_size
        if size == 0:
            return result
        with open(extended(path), "rb") as handle:
            if suffix == ".flac":
                result = _read_flac(handle)
            elif suffix == ".wav":
                result = _read_wav(handle)
                if not result.genre and not result.artist:  # an ID3 tag glued to the start
                    handle.seek(0)
                    result = _read_id3v2(handle)
            elif suffix in (".mp3", ".aac"):
                handle.seek(0)
                v2 = _read_id3v2(handle)
                result = v2
                if is_unknown_genre(v2.genre) or not v2.artist:
                    v1 = _read_id3v1(handle, size)
                    result = _merge(v2, v1)
    except (OSError, ValueError, struct.error):
        result = Tags()
    if is_unknown_genre(result.genre) or not result.artist:
        result = _merge(result, _read_mutagen(path))
    return result
