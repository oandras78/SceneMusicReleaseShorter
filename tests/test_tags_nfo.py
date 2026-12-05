import tempfile
import unittest
from pathlib import Path

from scenesorter.nfo import find_genre, genre_from_text
from scenesorter.tags import is_unknown_genre, normalize_genre, read_tags
from helpers import flac, id3v1, id3v2


class TagTests(unittest.TestCase):
    def read(self, name, data):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / name
            path.write_bytes(data)
            return read_tags(path)

    def test_id3v23(self):
        tags = self.read("a.mp3", id3v2("Trance", "Daft Punk", 3) + b"\x00" * 50)
        self.assertEqual((tags.genre, tags.artist), ("Trance", "Daft Punk"))

    def test_id3v24_utf8(self):
        tags = self.read("a.mp3", id3v2("Árvíztűrő", "Beyoncé", 4, utf8=True) + b"\x00" * 50)
        self.assertEqual((tags.genre, tags.artist), ("Árvíztűrő", "Beyoncé"))

    def test_id3v22(self):
        tags = self.read("a.mp3", id3v2("House", "Artist", 2) + b"\x00" * 50)
        self.assertEqual((tags.genre, tags.artist), ("House", "Artist"))

    def test_numeric_genre(self):
        self.assertEqual(normalize_genre("(17)"), "Rock")
        self.assertEqual(normalize_genre("(17)Hard Rock"), "Hard Rock")
        self.assertEqual(normalize_genre("31"), "Trance")
        self.assertEqual(normalize_genre("(255)"), "")

    def test_id3v1_fallback(self):
        data = b"\x00" * 300 + id3v1("Old Artist", 31)
        tags = self.read("a.mp3", data)
        self.assertEqual((tags.genre, tags.artist), ("Trance", "Old Artist"))

    def test_flac(self):
        tags = self.read("a.flac", flac("Drum & Bass", "Pendulum"))
        self.assertEqual((tags.genre, tags.artist), ("Drum & Bass", "Pendulum"))

    def test_zero_byte_and_garbage_do_not_raise(self):
        self.assertEqual(self.read("a.mp3", b"").genre, "")
        self.assertEqual(self.read("a.flac", b"").genre, "")
        self.assertEqual(self.read("a.mp3", b"ID3\x03\x00\x00\x7f\x7f\x7f\x7f" + b"x" * 5).genre, "")
        self.assertEqual(self.read("a.flac", b"fLaC\x84\x00\x00\x05abc").genre, "")
        self.assertEqual(self.read("a.mp3", bytes(range(256)) * 10).artist, "")

    def test_unknown_genres(self):
        for value in ("", "Unknown", "other", "N/A", "None", "(255)"):
            self.assertTrue(is_unknown_genre(value), value)
        self.assertFalse(is_unknown_genre("Trance"))


class NfoTests(unittest.TestCase):
    def test_formats(self):
        cases = {
            "Genre ........: Trance        \xb3": "Trance",
            "genre: Hip-Hop/Rap\r\n": "Hip-Hop/Rap",
            "GENRE....: Drum & Bass |\n": "Drum & Bass",
            "Genre   : House   \n": "House",
            "Genre.:.Dance Pop█": "Dance Pop",
        }
        for text, expected in cases.items():
            self.assertEqual(genre_from_text(text), expected, text)

    def test_not_a_genre_line(self):
        self.assertIsNone(genre_from_text("This genre is cool\n"))
        self.assertIsNone(genre_from_text("Genre ..... : n/a  x"))
        self.assertIsNone(genre_from_text(""))

    def test_find_in_release_subfolder(self):
        with tempfile.TemporaryDirectory() as tmp:
            sub = Path(tmp) / "CD1"
            sub.mkdir()
            (sub / "x.nfo").write_bytes(b"Genre : Techno\r\n")
            (Path(tmp) / "empty.nfo").write_bytes(b"")
            self.assertEqual(find_genre(Path(tmp)), "Techno")


if __name__ == "__main__":
    unittest.main()


class FlacEdgeCaseTests(unittest.TestCase):
    def _read(self, data: bytes):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.flac"
            path.write_bytes(data)
            return read_tags(path)

    def test_flac_with_id3v2_in_front(self):
        data = id3v2(genre="Rock", artist="Wrong") + flac(genre="Trance", artist="Right")
        tags = self._read(data)
        self.assertEqual((tags.genre, tags.artist), ("Trance", "Right"))

    def test_repeated_empty_genre_uses_next_value(self):
        import struct
        comments = [b"GENRE=", b"GENRE=Trance", b"ARTIST=Someone"]
        body = struct.pack("<I", 4) + b"test" + struct.pack("<I", len(comments))
        for comment in comments:
            body += struct.pack("<I", len(comment)) + comment
        data = b"fLaC" + b"\x00" + (34).to_bytes(3, "big") + b"\x00" * 34
        data += bytes([0x84]) + len(body).to_bytes(3, "big") + body
        tags = self._read(data)
        self.assertEqual((tags.genre, tags.artist), ("Trance", "Someone"))


def _riff(chunks: bytes) -> bytes:
    import struct
    return b"RIFF" + struct.pack("<I", 4 + len(chunks)) + b"WAVE" + chunks


def _chunk(chunk_id: bytes, payload: bytes) -> bytes:
    import struct
    pad = b"\x00" if len(payload) & 1 else b""
    return chunk_id + struct.pack("<I", len(payload)) + payload + pad


class WavAndMergeTests(unittest.TestCase):
    def _read(self, name, data):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / name
            path.write_bytes(data)
            return read_tags(path)

    def test_wav_riff_info(self):
        info = b"INFO" + _chunk(b"IART", b"Some Artist\x00") + _chunk(b"IGNR", b"Trance\x00")
        data = _riff(_chunk(b"fmt ", b"\x00" * 16) + _chunk(b"LIST", info) + _chunk(b"data", b"\x00" * 10))
        tags = self._read("a.wav", data)
        self.assertEqual((tags.genre, tags.artist), ("Trance", "Some Artist"))

    def test_wav_with_id3_chunk(self):
        data = _riff(_chunk(b"fmt ", b"\x00" * 16) + _chunk(b"data", b"\x00" * 10)
                     + _chunk(b"id3 ", id3v2("House", "DJ X")))
        tags = self._read("a.wav", data)
        self.assertEqual((tags.genre, tags.artist), ("House", "DJ X"))

    def test_id3v2_artist_only_genre_comes_from_id3v1(self):
        tags = self._read("a.mp3", id3v2(None, "Band") + b"\x00" * 100 + id3v1("", 31))
        self.assertEqual((tags.genre, tags.artist), ("Trance", "Band"))

    def test_multi_value_genre_uses_first_known_value(self):
        # ID3v2.4 text frame with two NUL separated values, the first one empty-ish "Other"
        tags = self._read("a.mp3", id3v2("Other\x00Techno", "Band", version=4, utf8=True) + b"\x00" * 50)
        self.assertEqual(tags.genre, "Techno")

    def test_damaged_frame_size_keeps_earlier_frames(self):
        import struct
        good = b"TPE1" + struct.pack(">I", 6) + b"\x00\x00" + b"\x00Artist"[:6]
        bad = b"TCON" + struct.pack(">I", 99999) + b"\x00\x00" + b"\x00Rock"
        body = good + bad
        data = b"ID3" + bytes([3, 0, 0]) + bytes([0, 0, (len(body) >> 7) & 0x7F, len(body) & 0x7F]) + body
        tags = self._read("a.mp3", data)
        self.assertEqual(tags.artist, "Artis")
        self.assertEqual(tags.genre, "")

    def test_compressed_frame_is_skipped_not_misread(self):
        import struct
        frame = b"TCON" + struct.pack(">I", 6) + b"\x00\x80" + b"\x00Rock!!"
        body = frame + b"\x00" * 10
        data = b"ID3" + bytes([3, 0, 0]) + bytes([0, 0, 0, len(body)]) + body
        self.assertEqual(self._read("a.mp3", data).genre, "")


class WavBoundsTests(unittest.TestCase):
    def _read(self, data):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.wav"
            path.write_bytes(data)
            return read_tags(path)

    def test_chunks_after_the_riff_block_are_ignored(self):
        info = b"INFO" + _chunk(b"IGNR", b"Trance\x00")
        inside = _riff(_chunk(b"data", b"\x00" * 10))
        outside = _chunk(b"LIST", info)  # appended after the declared end of the RIFF block
        tags = self._read(inside + outside)
        self.assertEqual(tags.genre, "")

    def test_oversized_info_subchunk_is_not_misread(self):
        import struct
        good = _chunk(b"IART", b"Artist\x00\x00")
        bad = b"IGNR" + struct.pack("<I", 5000) + b"Trance\x00"
        data = _riff(_chunk(b"LIST", b"INFO" + good + bad))
        tags = self._read(data)
        self.assertEqual((tags.genre, tags.artist), ("", "Artist"))


class ByteOrderMarkTests(unittest.TestCase):
    def _mp3(self, genre_frame_body, version=3):
        import struct
        frame = b"TCON" + struct.pack(">I", len(genre_frame_body)) + b"\x00\x00" + genre_frame_body
        data = b"ID3" + bytes([version, 0, 0]) + bytes([0, 0, (len(frame) >> 7) & 0x7F, len(frame) & 0x7F]) + frame
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.mp3"
            path.write_bytes(data + b"\x00" * 50)
            return read_tags(path)

    def test_utf16_bom_with_latin1_encoding_byte(self):
        # encoding byte 0 (latin-1) but the text is UTF-16BE with a BOM: used to give the genre "þÿ"
        body = b"\x00" + b"\xfe\xff" + "Trance".encode("utf-16-be")
        self.assertEqual(self._mp3(body).genre, "Trance")

    def test_utf16_le_bom(self):
        body = b"\x01" + b"\xff\xfe" + "House".encode("utf-16-le")
        self.assertEqual(self._mp3(body).genre, "House")

    def test_utf16be_encoding_with_bom(self):
        body = b"\x02" + b"\xfe\xff" + "Techno".encode("utf-16-be")
        self.assertEqual(self._mp3(body, version=4).genre, "Techno")

    def test_garbage_genre_counts_as_unknown(self):
        from scenesorter.tags import is_unknown_genre
        self.assertTrue(is_unknown_genre("þÿ"))
        self.assertTrue(is_unknown_genre("???"))
        self.assertFalse(is_unknown_genre("Drum & Bass"))


class WavPaddingTests(unittest.TestCase):
    def test_pad_byte_outside_the_riff_block_is_not_read(self):
        import struct
        # odd sized last chunk whose pad byte is NOT counted in the RIFF size: must still be read
        info = b"INFO" + b"IGNR" + struct.pack("<I", 7) + b"Trance\x00"   # 7 bytes, odd
        chunk = b"LIST" + struct.pack("<I", len(info)) + info             # len(info) = 19, odd, no pad written
        data = b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WAVE" + chunk
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.wav"
            path.write_bytes(data)
            self.assertEqual(read_tags(path).genre, "Trance")


class StrayByteTests(unittest.TestCase):
    """Real file: Kazdoura-Markab (Habibi Funk 037): UTF-16 text followed by an odd extra byte."""

    def test_utf16_text_with_a_stray_trailing_byte(self):
        from scenesorter.tags import _decode_values
        self.assertEqual(_decode_values(b"\x01\xfe\xff\x00K\x00a\x00z\x00d\x00o\x00u\x00r\x00a\x00\x00\x00"), ["Kazdoura"])
        self.assertEqual(_decode_values(b"\x01\xfe\xff\x00A\x00l\x00t\x00e\x00r\x00n\x00a\x00t\x00i\x00v\x00e\x00\x00\x00"),
                         ["Alternative"])

    def test_whole_file_gives_genre_and_artist(self):
        import struct
        def frame(fid, text):
            body = b"\x01\xfe\xff" + text.encode("utf-16-be") + b"\x00\x00\x00"  # odd length
            return fid + struct.pack(">I", len(body)) + b"\x00\x00" + body
        tag = frame(b"TCON", "Alternative") + frame(b"TPE1", "Kazdoura")
        data = b"ID3" + bytes([3, 0, 0]) + bytes([0, 0, (len(tag) >> 7) & 0x7F, len(tag) & 0x7F]) + tag + b"\x00" * 40
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "01.mp3"
            path.write_bytes(data)
            tags = read_tags(path)
        self.assertEqual((tags.genre, tags.artist), ("Alternative", "Kazdoura"))
