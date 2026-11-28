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
