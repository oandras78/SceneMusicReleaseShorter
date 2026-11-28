"""Build tiny fake releases for the tests."""
import struct
from pathlib import Path


def synchsafe(n: int) -> bytes:
    return bytes([(n >> 21) & 0x7F, (n >> 14) & 0x7F, (n >> 7) & 0x7F, n & 0x7F])


def id3v2(genre=None, artist=None, version=3, utf8=False) -> bytes:
    frames = b""
    items = [("TCON", genre), ("TPE1", artist)]
    for frame_id, value in items:
        if value is None:
            continue
        if version == 2:
            frame_id = {"TCON": "TCO", "TPE1": "TP1"}[frame_id]
        text = (b"\x03" + value.encode("utf-8")) if utf8 else (b"\x00" + value.encode("latin-1"))
        if version == 2:
            frames += frame_id.encode() + len(text).to_bytes(3, "big") + text
        else:
            size = synchsafe(len(text)) if version == 4 else struct.pack(">I", len(text))
            frames += frame_id.encode() + size + b"\x00\x00" + text
    frames += b"\x00" * 20  # padding
    return b"ID3" + bytes([version, 0, 0]) + synchsafe(len(frames)) + frames


def id3v1(artist="", genre_index=255) -> bytes:
    block = b"TAG" + b"\x00" * 30 + artist.encode("latin-1").ljust(30, b"\x00") + b"\x00" * 30
    block += b"\x00" * 4 + b"\x00" * 30 + bytes([genre_index])
    assert len(block) == 128
    return block


def flac(genre=None, artist=None) -> bytes:
    vendor = b"test"
    comments = []
    if genre is not None:
        comments.append(b"GENRE=" + genre.encode())
    if artist is not None:
        comments.append(b"artist=" + artist.encode())
    body = struct.pack("<I", len(vendor)) + vendor + struct.pack("<I", len(comments))
    for comment in comments:
        body += struct.pack("<I", len(comment)) + comment
    streaminfo = b"\x00" * 34
    out = b"fLaC" + bytes([0x00]) + len(streaminfo).to_bytes(3, "big") + streaminfo
    out += bytes([0x84]) + len(body).to_bytes(3, "big") + body  # last block, VORBIS_COMMENT
    return out + b"\x00" * 100


def make_release(root: Path, name: str, files=None, nfo: str = None, subdir: str = None) -> Path:
    """files: {"01.mp3": bytes_or_int}. int = that many filler bytes."""
    release = Path(root) / name
    base = release / subdir if subdir else release
    base.mkdir(parents=True, exist_ok=True)
    for filename, content in (files or {"01-track.mp3": 64}).items():
        data = content if isinstance(content, bytes) else b"\x00" * content
        (base / filename).write_bytes(data)
    if nfo is not None:
        (release / "release.nfo").write_bytes(nfo.encode("cp437", errors="replace"))
    return release
