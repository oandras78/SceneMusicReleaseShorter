import contextlib
import errno
import io
import os
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from scenesorter import core
from scenesorter.cli import main as cli_main
from scenesorter.core import Config, clean_name, run
from helpers import flac, id3v2, make_release

SCENE = "Artist_Name-Some_Album_Title-WEB-2012-GRP"


def names(path):
    return sorted(p.name for p in Path(path).iterdir())


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "music"
        self.root.mkdir()
        self.addCleanup(self._tmp.cleanup)

    def sort(self, *modes, symlink=False, dry_run=False, **kw):
        config = Config(source=self.root, modes=list(modes), symlink=symlink, **kw)
        return run(config, dry_run=dry_run)


class DetectionTests(Base):
    def test_names_with_spaces_or_short_are_not_releases(self):
        make_release(self.root, "Some Folder With Spaces-2012-GRP")
        make_release(self.root, "short-2012")
        plans, _ = self.sort("flat", dry_run=True)
        self.assertEqual(len(plans[0].items), 0)

    def test_zero_byte_only_release_is_ignored(self):
        make_release(self.root, SCENE, {"01.mp3": 0, "02.flac": 0})
        plans, _ = self.sort("flat", dry_run=True)
        self.assertEqual(len(plans[0].items), 0)

    def test_zero_byte_file_next_to_real_file_does_not_matter(self):
        make_release(self.root, SCENE, {"01.mp3": 0, "02.mp3": 50})
        plans, result = self.sort("flat")
        self.assertEqual(result.done, 1)

    def test_nested_release_is_not_counted_twice(self):
        outer = make_release(self.root, SCENE)
        make_release(outer, "Inner_Folder_With_Long_Name-2011-GRP2")
        plans, _ = self.sort("flat", dry_run=True)
        self.assertEqual([i.release.name for i in plans[0].items], [SCENE])

    def test_cd_subfolders(self):
        make_release(self.root, SCENE, subdir="CD1")
        make_release(self.root, SCENE, subdir="CD2")
        plans, _ = self.sort("flat", dry_run=True)
        self.assertEqual(len(plans[0].items), 1)

    def test_releases_deep_in_the_tree(self):
        deep = self.root / "a" / "b" / "c"
        make_release(deep, SCENE)
        plans, _ = self.sort("flat", dry_run=True)
        self.assertEqual(len(plans[0].items), 1)


class ModeTests(Base):
    def test_letters(self):
        for name in ("Alpha_Release_Name-Album-2012-GRP", "alpha_other_release-Album-2013-GRP",
                     "1990s_Collection_Mix-Album-1999-GRP", "VA-Some_Compilation-2012-GRP",
                     "#weird_leading_character-2012-GRP"):
            make_release(self.root, name)
        self.sort("letters")
        self.assertEqual(names(self.root / "MP3-ALPHABETICAL"), ["#", "0-9", "A", "VA"])
        self.assertEqual(len(names(self.root / "MP3-ALPHABETICAL" / "A")), 2)

    def test_year_includes_both_ends(self):
        for year in (2013, 2012, 2006, 2000, 1999):
            make_release(self.root, f"Artist_Name-Album_Title-WEB-{year}-GRP")
        self.sort("year", year_start=2012, year_stop=2000)
        self.assertEqual(names(self.root / "MP3-YEAR"), ["2000", "2006", "2012"])
        self.assertTrue((self.root / "Artist_Name-Album_Title-WEB-2013-GRP").exists())

    def test_year_range_given_in_wrong_order(self):
        make_release(self.root, "Artist_Name-Album_Title-WEB-2005-GRP")
        _, result = self.sort("year", year_start=2000, year_stop=2012)
        self.assertEqual(result.done, 1)

    def test_foreign_includes_ro(self):
        for tag in core.FOREIGN_TAGS:
            make_release(self.root, f"Artist_Name-Album_Title-{tag}-2012-GRP")
        make_release(self.root, "Artist_Name-No_Doubt_Album-2012-GRP")
        self.sort("foreign")
        self.assertEqual(names(self.root / "MP3-FOREIGN"), sorted(core.FOREIGN_TAGS))
        self.assertIn("RO", names(self.root / "MP3-FOREIGN"))

    def test_type_first_match_only_one_folder(self):
        make_release(self.root, "Artist_Name-Album_Title-LIVE-WEB-2012-GRP")
        plans, _ = self.sort("type", dry_run=True)
        self.assertEqual(len(plans[0].items), 1)

    def test_type_not_taken_from_artist_name(self):
        make_release(self.root, "Live-Some_Album_Title-2012-GRP")
        plans, _ = self.sort("type", dry_run=True)
        self.assertEqual((len(plans[0].items), plans[0].unmatched), (0, 1))

    def test_group(self):
        make_release(self.root, "Artist_Name-Album_Title-2012-ENTiTLED")
        make_release(self.root, "Artist_Name-Other_Album_Title-2012-ENTiTLED")
        self.sort("group")
        self.assertEqual(len(names(self.root / "MP3-GROUP" / "ENTiTLED")), 2)

    def test_genre_from_tag_nfo_and_fallback(self):
        make_release(self.root, "Artist_One-Album_Title-WEB-2012-GRP",
                     {"01.mp3": id3v2("Trance", "Artist One") + b"\x00" * 40})
        make_release(self.root, "Artist_Two-Album_Title-WEB-2012-GRP",
                     {"01.flac": flac(None, "Artist Two")}, nfo="Genre ....: House        \xb3\r\n")
        make_release(self.root, "Artist_Three-Album_Title-WEB-2012-GRP", {"01.mp3": 80})
        plans, result = self.sort("genre")
        self.assertEqual(names(self.root / "MP3-GENRE"), ["House", "Trance"])
        self.assertEqual(len(plans[0].warnings), 1)
        self.assertTrue((self.root / "Artist_Three-Album_Title-WEB-2012-GRP").exists())

    def test_unknown_tag_genre_uses_nfo(self):
        make_release(self.root, "Artist_One-Album_Title-WEB-2012-GRP",
                     {"01.mp3": id3v2("Other", "Artist One") + b"\x00" * 40}, nfo="Genre: Techno\r\n")
        self.sort("genre")
        self.assertEqual(names(self.root / "MP3-GENRE"), ["Techno"])

    def test_genre_fallback_folder(self):
        make_release(self.root, SCENE, {"01.mp3": 80})
        self.sort("genre", genre_fallback="Unknown")
        self.assertEqual(names(self.root / "MP3-GENRE"), ["Unknown"])

    def test_genre_case_is_merged(self):
        make_release(self.root, "Artist_One-Album_Title-WEB-2012-GRP", {"01.flac": flac("trance", "A")})
        make_release(self.root, "Artist_Two-Album_Title-WEB-2012-GRP", {"01.flac": flac("Trance", "B")})
        self.sort("genre")
        self.assertEqual(len(names(self.root / "MP3-GENRE")), 1)

    def test_genre_taken_from_a_later_tagged_file(self):
        make_release(self.root, SCENE, {"01.mp3": 80, "02.mp3": id3v2("Jazz", "X") + b"\x00" * 40})
        self.sort("genre")
        self.assertEqual(names(self.root / "MP3-GENRE"), ["Jazz"])

    def test_artist_from_tag_and_from_name(self):
        make_release(self.root, "Artist_One-Album_Title-WEB-2012-GRP",
                     {"01.flac": flac("Pop", "Tag Artist")})
        make_release(self.root, "Name_Artist-Album_Title-WEB-2012-GRP", {"01.mp3": 80})
        self.sort("artist")
        self.assertEqual(names(self.root / "MP3-ARTIST"), ["Name.Artist", "Tag.Artist"])

    def test_flat(self):
        make_release(self.root / "x", SCENE)
        make_release(self.root / "y", "Other_Artist-Other_Album-2012-GRP")
        self.sort("flat")
        self.assertEqual(len(names(self.root / "MP3-UNSORTED")), 2)


class SafetyTests(Base):
    def test_rerun_does_not_touch_own_output(self):
        make_release(self.root, SCENE)
        self.sort("letters")
        plans, result = self.sort("flat", dry_run=True)  # sorted release lives in MP3-ALPHABETICAL
        self.assertEqual(len(plans[0].items), 0)
        plans, result = self.sort("letters")
        self.assertEqual((result.done, len(plans[0].items)), (0, 0))

    def test_whole_tree_with_existing_output_folders(self):
        make_release(self.root / "MP3-GENRE" / "Trance", SCENE)
        make_release(self.root, "Other_Artist-Other_Album-2012-GRP")
        plans, _ = self.sort("letters", dry_run=True)
        self.assertEqual([i.release.name for i in plans[0].items], ["Other_Artist-Other_Album-2012-GRP"])

    def test_target_exists_is_skipped_not_overwritten(self):
        make_release(self.root, SCENE)
        make_release(self.root / "MP3-ALPHABETICAL" / "A", SCENE, {"keep.mp3": 7})
        _, result = self.sort("letters")
        self.assertEqual((result.done, result.skipped_exists), (0, 1))
        self.assertTrue((self.root / SCENE / "01-track.mp3").exists())
        self.assertTrue((self.root / "MP3-ALPHABETICAL" / "A" / SCENE / "keep.mp3").exists())

    def test_dry_run_changes_nothing(self):
        make_release(self.root, SCENE)
        plans, result = self.sort("letters", dry_run=True)
        self.assertEqual(len(plans[0].items), 1)
        self.assertEqual(names(self.root), [SCENE])

    @unittest.skipIf(os.name == "nt", "symlinks need privileges on Windows")
    def test_symlink_mode_and_multiple_modes(self):
        make_release(self.root, SCENE)
        _, result = self.sort("letters", "year", "group", symlink=True)
        self.assertEqual(result.done, 3)
        link = self.root / "MP3-YEAR" / "2012" / SCENE
        self.assertTrue(link.is_symlink())
        self.assertTrue((self.root / SCENE / "01-track.mp3").exists())  # originals stay in place

    @unittest.skipIf(os.name == "nt", "symlinks need privileges on Windows")
    def test_symlink_loop_does_not_hang_and_links_are_not_followed(self):
        make_release(self.root, SCENE)
        os.symlink(self.root, self.root / "loop", target_is_directory=True)
        os.symlink(self.root, self.root / "Loop_Link_To_The_Root_Folder-2012-GRP", target_is_directory=True)
        plans, _ = self.sort("flat", dry_run=True)
        self.assertEqual([i.release.name for i in plans[0].items], [SCENE])

    def test_multiple_modes_with_move_are_refused(self):
        make_release(self.root, SCENE)
        with self.assertRaises(ValueError):
            self.sort("letters", "year")

    def test_bad_source(self):
        with self.assertRaises(ValueError):
            run(Config(source=self.root / "missing", modes=["flat"]))

    def test_disk_full_before_start_changes_nothing(self):
        make_release(self.root, SCENE)
        usage = mock.Mock(free=1024)
        with mock.patch.object(core.shutil, "disk_usage", return_value=usage):
            _, result = self.sort("letters")
        self.assertTrue(result.stopped)
        self.assertIn("Not enough free space", result.errors[0])
        self.assertEqual(names(self.root), [SCENE])

    def test_disk_full_during_move_stops_cleanly(self):
        for i in range(3):
            make_release(self.root, f"Artist_Number{i}-Album_Title-WEB-2012-GRP")
        calls = []

        def fail(*args, **kwargs):
            calls.append(args)
            raise OSError(errno.ENOSPC, "No space left on device")

        with mock.patch.object(core.os, "rename", side_effect=fail):
            _, result = self.sort("letters")
        self.assertTrue(result.stopped)
        self.assertEqual(len(calls), 1)  # stopped at the first failure
        self.assertTrue(any("STOPPED" in e for e in result.errors))
        self.assertEqual(len([n for n in names(self.root) if n.startswith("Artist_")]), 3)

    def test_cross_device_move_without_enough_space_fails_only_that_release(self):
        make_release(self.root, SCENE, {"01.mp3": 5000})
        usage = mock.Mock(free=core.MIN_FREE_BYTES + 10)
        with mock.patch.object(core, "_same_device", return_value=False), \
                mock.patch.object(core.shutil, "disk_usage", return_value=usage):
            _, result = self.sort("letters")
        self.assertEqual(result.failed, 1)
        self.assertTrue((self.root / SCENE / "01.mp3").exists())
        self.assertFalse((self.root / "MP3-ALPHABETICAL" / "A" / SCENE).exists())

    def test_interrupted_copy_is_cleaned_up_and_source_kept(self):
        make_release(self.root, SCENE, {"01.mp3": 100})

        def broken_copytree(src, dst, **kwargs):
            os.makedirs(dst, exist_ok=True)
            (Path(dst) / "partial.mp3").write_bytes(b"x")
            raise OSError(errno.EIO, "I/O error")

        with mock.patch.object(core, "_same_device", return_value=False), \
                mock.patch.object(core.shutil, "copytree", side_effect=broken_copytree):
            _, result = self.sort("letters")
        self.assertEqual(result.failed, 1)
        self.assertTrue((self.root / SCENE / "01.mp3").exists())
        out = self.root / "MP3-ALPHABETICAL" / "A"
        self.assertEqual(list(out.iterdir()) if out.exists() else [], [])  # no partial folder either

    def test_ctrl_c_during_copy_cleans_up(self):
        make_release(self.root, SCENE, {"01.mp3": 100})

        def interrupted(src, dst, **kwargs):
            os.makedirs(dst, exist_ok=True)
            raise KeyboardInterrupt()

        with mock.patch.object(core, "_same_device", return_value=False), \
                mock.patch.object(core.shutil, "copytree", side_effect=interrupted):
            _, result = self.sort("letters")
        self.assertTrue(result.stopped)
        self.assertTrue(any("Ctrl+C" in e for e in result.errors))
        self.assertTrue(any("Cut off while handling" in e for e in result.errors))
        self.assertTrue((self.root / SCENE / "01.mp3").exists())
        out = self.root / "MP3-ALPHABETICAL" / "A"
        self.assertEqual(list(out.iterdir()) if out.exists() else [], [])

    def test_cross_device_move_copies_then_removes_source(self):
        make_release(self.root, SCENE, {"01.mp3": 100})
        (self.root / SCENE / "CD2").mkdir()
        (self.root / SCENE / "CD2" / "02.mp3").write_bytes(b"x" * 100)
        with mock.patch.object(core, "_same_device", return_value=False):
            _, result = self.sort("letters")
        self.assertEqual(result.done, 1)
        moved = self.root / "MP3-ALPHABETICAL" / "A" / SCENE
        self.assertTrue((moved / "CD2" / "02.mp3").exists())
        self.assertFalse((self.root / SCENE).exists())

    def test_finished_copy_is_kept_when_source_cannot_be_removed(self):
        make_release(self.root, SCENE, {"01.mp3": 100})
        real_rmtree = core.shutil.rmtree

        def rmtree(path, *args, **kwargs):
            if Path(path).name == SCENE:
                if kwargs.get("ignore_errors"):
                    return
                raise OSError(errno.EACCES, "denied")
            return real_rmtree(path, *args, **kwargs)

        with mock.patch.object(core, "_same_device", return_value=False), \
                mock.patch.object(core.shutil, "rmtree", side_effect=rmtree):
            _, result = self.sort("letters")
        self.assertTrue((self.root / "MP3-ALPHABETICAL" / "A" / SCENE / "01.mp3").exists())
        self.assertTrue(any("could not be fully removed" in e for e in result.errors))

    def test_stop_during_copy_leaves_source_complete(self):
        make_release(self.root, SCENE, {"01.mp3": 100, "02.mp3": 100})
        cancel = threading.Event()
        real_copy2 = core.shutil.copy2

        def copy_then_stop(src, dst, **kwargs):
            cancel.set()
            return real_copy2(src, dst, **kwargs)

        with mock.patch.object(core, "_same_device", return_value=False), \
                mock.patch.object(core.shutil, "copy2", side_effect=copy_then_stop):
            _, result = run(Config(source=self.root, modes=["letters"]), cancel=cancel)
        self.assertTrue(result.stopped)
        self.assertTrue((self.root / SCENE / "02.mp3").exists())
        out = self.root / "MP3-ALPHABETICAL" / "A"
        self.assertEqual(list(out.iterdir()) if out.exists() else [], [])

    def test_cancel(self):
        make_release(self.root, SCENE)
        cancel = threading.Event()
        cancel.set()
        _, result = run(Config(source=self.root, modes=["letters"]), cancel=cancel)
        self.assertTrue(result.stopped)
        self.assertEqual(names(self.root), [SCENE])

    def test_permission_error_on_one_release_does_not_stop_others(self):
        make_release(self.root, "Artist_Number1-Album_Title-WEB-2012-GRP")
        make_release(self.root, "Artist_Number2-Album_Title-WEB-2012-GRP")
        real = os.rename
        state = {"n": 0}

        def flaky(src, dst):
            state["n"] += 1
            if state["n"] == 1:
                raise PermissionError(errno.EACCES, "Access denied")
            return real(src, dst)

        with mock.patch.object(core.os, "rename", side_effect=flaky):
            _, result = self.sort("letters")
        self.assertEqual((result.done, result.failed), (1, 1))


class NameTests(unittest.TestCase):
    def test_clean_name(self):
        self.assertEqual(clean_name("AC/DC"), "AC-DC")
        self.assertEqual(clean_name("Daft Punk"), "Daft.Punk")
        self.assertEqual(clean_name("Trailing dot. "), "Trailing.dot")
        self.assertEqual(clean_name("CON"), "_CON")
        self.assertEqual(clean_name("nul.txt"), "_nul.txt")
        self.assertEqual(clean_name('a<b>c:d"e|f?g*h'), "a-b-c-d-e-f-g-h")
        self.assertEqual(len(clean_name("x" * 300)), 100)
        self.assertEqual(clean_name("  "), "")


class CliTests(Base):
    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli_main([str(a) for a in args])
        return code, out.getvalue()

    def test_preview_then_apply(self):
        make_release(self.root, SCENE)
        code, text = self.run_cli(self.root, "-m", "letters")
        self.assertEqual(code, 0)
        self.assertIn("Preview only", text)
        self.assertEqual(names(self.root), [SCENE])
        code, text = self.run_cli(self.root, "-m", "letters", "--apply")
        self.assertEqual(code, 0)
        self.assertIn("Done: 1", text)
        self.assertEqual(names(self.root), ["MP3-ALPHABETICAL"])

    def test_years_option_and_errors(self):
        make_release(self.root, "Artist_Name-Album_Title-WEB-2000-GRP")
        code, text = self.run_cli(self.root, "-m", "year", "-y", "2012-2000", "--apply")
        self.assertEqual(code, 0)
        self.assertIn("Done: 1", text)
        with self.assertRaises(SystemExit):
            self.run_cli(self.root, "-m", "year", "-y", "abc")
        code, _ = self.run_cli(self.root, "-m", "letters", "-m", "year", "--apply")
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()


class TraversalTests(unittest.TestCase):
    def test_audio_files_depth_is_capped_and_stop_works(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            for i in range(30):
                path = path / f"d{i}"
            path.mkdir(parents=True)
            (path / "deep.mp3").write_bytes(b"x" * 10)
            self.assertEqual(core.audio_files(Path(tmp)), [])  # deeper than MAX_DEPTH
            cancel = threading.Event()
            cancel.set()
            with self.assertRaises(core.Cancelled):
                core.audio_files(Path(tmp), cancel=cancel)

    @unittest.skipIf(os.name == "nt", "needs POSIX symlinks")
    def test_symlink_loop_is_not_followed(self):
        with tempfile.TemporaryDirectory() as tmp:
            release = Path(tmp) / SCENE
            release.mkdir()
            (release / "01.mp3").write_bytes(b"x" * 10)
            os.symlink(release, release / "LOOP", target_is_directory=True)
            self.assertEqual(len(core.audio_files(release)), 1)
            self.assertEqual(core.directory_size(release), 10)

    def test_nfo_limit_is_enforced_inside_one_folder(self):
        from scenesorter import nfo
        with tempfile.TemporaryDirectory() as tmp:
            for i in range(50):
                (Path(tmp) / f"{i:02d}.nfo").write_text("x")
            self.assertEqual(len(nfo._find_nfos(Path(tmp))), nfo.MAX_NFO_FILES)


class ScanAndKeyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "src"
        self.root.mkdir()

    def test_separate_destination_inside_source_is_not_scanned(self):
        make_release(self.root, SCENE)
        dest = self.root / "CustomOutput"
        make_release(dest, "Other_Artist-Other_Album-WEB-2011-GRP")
        found = [p.name for p in core.scan_releases(Config(source=self.root, modes=["letters"], dest=dest))]
        self.assertEqual(found, [SCENE])

    def test_accented_first_letter_sorts_with_base_letter(self):
        self.assertEqual(core.key_letters("Édesanyam-Album_Cime-WEB-2012-GRP"), "E")
        self.assertEqual(core.key_letters("Örökké-Album_Cime-WEB-2012-GRP"), "O")

    def test_year_prefers_own_segment_over_title_year(self):
        config = Config(source=self.root, modes=["year"])
        self.assertEqual(core.key_year("Band-Best_Of_1999_Remaster-WEB-2012-GRP", config), "2012")
        self.assertEqual(core.key_year("Band-Best_Of_1999-GRP12345", config), "1999")

    def test_genre_is_what_most_files_agree_on(self):
        make_release(self.root, SCENE, {"01.mp3": id3v2("Rock", "A"), "02.mp3": id3v2("Trance", "A"),
                                        "03.mp3": id3v2("Trance", "A")})
        plans, _ = run(Config(source=self.root, modes=["genre"]), dry_run=True)
        self.assertEqual(plans[0].items[0].target.parent.name, "Trance")

    def test_various_artists_fallback(self):
        make_release(self.root, "VA-Mixed_Album-WEB-2012-GRP")
        plans, _ = run(Config(source=self.root, modes=["artist"]), dry_run=True)
        self.assertEqual(plans[0].items[0].target.parent.name, "Various.Artists")

    def test_empty_folders_are_removed_after_a_failed_move(self):
        make_release(self.root, SCENE)
        with mock.patch.object(core, "_move", side_effect=OSError(errno.EIO, "I/O error")):
            plans, result = run(Config(source=self.root, modes=["letters"]))
        self.assertEqual(result.failed, 1)
        self.assertFalse((self.root / "MP3-ALPHABETICAL").exists())

    def test_stop_report_names_what_was_not_processed(self):
        for i in range(3):
            make_release(self.root, f"Artist_Number{i}-Album_Title-WEB-2012-GRP")
        cancel = threading.Event()
        real = core._apply
        calls = []

        def apply_then_stop(*args, **kwargs):
            calls.append(1)
            real(*args, **kwargs)
            cancel.set()

        with mock.patch.object(core, "_apply", side_effect=apply_then_stop):
            _, result = run(Config(source=self.root, modes=["letters"]), cancel=cancel)
        self.assertEqual(len(calls), 1)
        self.assertTrue(any("Last release finished" in e for e in result.errors))
        self.assertTrue(any("2 release(s) were not processed" in e for e in result.errors))

    def test_two_partial_folders_never_share_a_name(self):
        make_release(self.root, SCENE, {"01.mp3": 100})
        names_seen = []
        real = core.tempfile.mkdtemp

        def spy(**kwargs):
            path = real(**kwargs)
            names_seen.append(path)
            return path

        with mock.patch.object(core, "_same_device", return_value=False), \
                mock.patch.object(core.tempfile, "mkdtemp", side_effect=spy):
            run(Config(source=self.root, modes=["letters"]))
        self.assertEqual(len(names_seen), 1)
        self.assertTrue(Path(names_seen[0]).name.endswith(".partial"))
        self.assertNotEqual(Path(names_seen[0]).name, f".{SCENE}.partial")  # random part, no fixed name

    def test_undeletable_half_copy_is_reported(self):
        make_release(self.root, SCENE, {"01.mp3": 100})

        def broken_copytree(src, dst, **kwargs):
            (Path(dst) / "x.mp3").write_bytes(b"x")
            raise OSError(errno.EIO, "I/O error")

        with mock.patch.object(core, "_same_device", return_value=False), \
                mock.patch.object(core.shutil, "copytree", side_effect=broken_copytree), \
                mock.patch.object(core.shutil, "rmtree"):  # cleanup "fails" silently
            _, result = run(Config(source=self.root, modes=["letters"]))
        self.assertTrue(any("half copy could not be deleted" in e for e in result.errors))


class StartupAndNestingTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "src"
        self.root.mkdir()

    def test_cli_launcher_runs_from_a_source_checkout(self):
        import subprocess
        import sys
        project = Path(__file__).resolve().parent.parent
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        done = subprocess.run([sys.executable, str(project / "launcher_cli.py"), "--version"],
                              cwd=self._tmp.name, env=env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("scenesorter", done.stdout)

    def test_destination_inside_a_release_is_refused(self):
        make_release(self.root, SCENE)
        with self.assertRaises(ValueError):
            run(Config(source=self.root, modes=["letters"], dest=self.root / SCENE / "Output"), dry_run=True)
        self.assertEqual(names(self.root), [SCENE])

    def test_progress_reports_finished_items(self):
        for i in range(3):
            make_release(self.root, f"Artist_Number{i}-Album_Title-WEB-2012-GRP")
        seen = []
        run(Config(source=self.root, modes=["letters"]), progress=lambda d, t, m: seen.append((d, t)) if t else None)
        self.assertEqual(seen[0], (0, 6))      # one bar for everything: 3 releases planned + 3 moved
        self.assertEqual(seen[-1], (6, 6))     # 100% only after the last one is done
        done = [d for d, _ in seen]
        self.assertEqual(done, sorted(done))   # never goes backwards

    def test_ctrl_c_while_planning_is_reported(self):
        make_release(self.root, SCENE)
        with mock.patch.object(core, "build_plan", side_effect=KeyboardInterrupt()):
            _, result = run(Config(source=self.root, modes=["letters"]))
        self.assertTrue(result.stopped)
        self.assertTrue(any("while scanning" in e for e in result.errors))
        self.assertEqual(names(self.root), [SCENE])


class CliStopTests(unittest.TestCase):
    def test_interrupted_preview_is_not_reported_as_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_release(Path(tmp), SCENE)
            err = io.StringIO()
            with mock.patch.object(core, "build_plan", side_effect=KeyboardInterrupt()), \
                    contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                code = cli_main([tmp, "-m", "letters"])
        self.assertEqual(code, 130)
        self.assertIn("incomplete", err.getvalue())


class LateStopAndPathTests(unittest.TestCase):
    def test_stop_after_the_last_file_is_copied_keeps_the_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_release(root, SCENE, {"01.mp3": 100})
            cancel = threading.Event()
            real_copytree = core.shutil.copytree

            def copy_then_stop(*args, **kwargs):
                result = real_copytree(*args, **kwargs)
                cancel.set()  # Stop arrives right when the copy has finished
                return result

            with mock.patch.object(core, "_same_device", return_value=False), \
                    mock.patch.object(core.shutil, "copytree", side_effect=copy_then_stop):
                _, result = run(Config(source=root, modes=["letters"]), cancel=cancel)
            self.assertTrue(result.stopped)
            self.assertTrue((root / SCENE / "01.mp3").exists())
            out = root / "MP3-ALPHABETICAL" / "A"
            self.assertEqual(list(out.iterdir()) if out.exists() else [], [])

    def test_extended_path_uses_the_absolute_length(self):
        from scenesorter import fsutil
        with mock.patch.object(fsutil.os, "name", "nt"), \
                mock.patch.object(fsutil.os.path, "abspath", return_value="C:\\" + "a" * 250), \
                mock.patch.object(fsutil.os, "fspath", return_value="short"):
            self.assertTrue(fsutil.extended("short").startswith("\\\\?\\C:\\"))
        with mock.patch.object(fsutil.os, "name", "nt"), \
                mock.patch.object(fsutil.os.path, "abspath", return_value="C:\\short"):
            self.assertEqual(fsutil.extended("short"), "short")


class ProgressMessageTests(unittest.TestCase):
    def test_every_release_announces_what_it_is_doing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i in range(2):
                make_release(root, f"Artist_Number{i}-Album_Title-WEB-2012-GRP")
            seen = []
            run(Config(source=root, modes=["letters"]), progress=lambda d, t, m: seen.append((d, t, m)))
        scanning = [m for d, t, m in seen if t == 0]
        self.assertEqual(len(scanning), 2)
        self.assertTrue(all(m.startswith("Searching releases") and "Artist_Number" in m for m in scanning))
        moving = [(d, t, m) for d, t, m in seen if m.startswith("Moving ")]
        self.assertEqual([(d, t) for d, t, _ in moving], [(2, 4), (3, 4)])  # after 2 planning steps
        self.assertIn("Artist_Number0", moving[0][2])

    def test_symlink_mode_says_linking(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_release(root, SCENE)
            seen = []
            run(Config(source=root, modes=["letters"], symlink=True), progress=lambda d, t, m: seen.append(m))
        self.assertTrue(any(m.startswith("Linking ") for m in seen))

    def test_copy_between_drives_reports_the_file_being_copied(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_release(root, SCENE, {"01.mp3": 100})
            seen = []
            with mock.patch.object(core, "_same_device", return_value=False):
                run(Config(source=root, modes=["letters"]), progress=lambda d, t, m: seen.append(m))
        self.assertTrue(any(m == "Copying 01.mp3" for m in seen))


class GarbageGenreTests(unittest.TestCase):
    def test_garbage_tag_falls_back_to_the_nfo_genre(self):
        import struct
        body = b"\x00" + "þÿ".encode("latin-1")  # the genre the old reader produced from a BOM
        frame = b"TCON" + struct.pack(">I", len(body)) + b"\x00\x00" + body
        tag = b"ID3" + bytes([3, 0, 0]) + bytes([0, 0, 0, len(frame)]) + frame
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            release = root / SCENE
            release.mkdir()
            (release / "01.mp3").write_bytes(tag + b"\x00" * 100)
            (release / "info.nfo").write_text("Genre ....: Trance\n")
            plans, _ = run(Config(source=root, modes=["genre"], genre_fallback=True), dry_run=True)
        self.assertEqual(plans[0].items[0].target.parent.name, "Trance")


class SizeAndPruneTests(unittest.TestCase):
    def test_directory_size_counts_files_deeper_than_the_scan_depth(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            for i in range(25):
                path = path / f"d{i}"
            path.mkdir(parents=True)
            (path / "deep.bin").write_bytes(b"x" * 1000)
            (Path(tmp) / "top.bin").write_bytes(b"x" * 10)
            self.assertEqual(core.directory_size(Path(tmp)), 1010)

    def test_free_space_check_covers_deep_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_release(root, SCENE, {"01.mp3": 100})
            deep = root / SCENE
            for i in range(20):
                deep = deep / f"d{i}"
            deep.mkdir(parents=True)
            (deep / "big.bin").write_bytes(b"x" * 5000)
            usage = shutil.disk_usage(tmp)
            tight = core.MIN_FREE_BYTES + 1000  # enough for the 100 byte mp3, not for the deep 5000 bytes
            fake = type(usage)(usage.total, usage.used, tight)
            with mock.patch.object(core, "_same_device", return_value=False), \
                    mock.patch.object(core.shutil, "disk_usage", return_value=fake):
                _, result = run(Config(source=root, modes=["letters"]))
            self.assertEqual(result.failed, 1)
            self.assertTrue((root / SCENE / "01.mp3").exists())

    def test_existing_empty_folders_survive_a_failed_move(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_release(root, SCENE)
            existing = root / "MP3-ALPHABETICAL" / "A"
            existing.mkdir(parents=True)
            with mock.patch.object(core, "_move", side_effect=OSError(errno.EIO, "I/O error")):
                _, result = run(Config(source=root, modes=["letters"]))
            self.assertEqual(result.failed, 1)
            self.assertTrue(existing.is_dir())  # it was there before, so it is left alone

    def test_only_the_missing_part_is_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_release(root, SCENE)
            base = root / "MP3-ALPHABETICAL"
            base.mkdir()  # exists already, "A" below it does not
            with mock.patch.object(core, "_move", side_effect=OSError(errno.EIO, "I/O error")):
                run(Config(source=root, modes=["letters"]))
            self.assertTrue(base.is_dir())
            self.assertFalse((base / "A").exists())


class UnreadableAndRaceTests(unittest.TestCase):
    def test_unreadable_folder_makes_the_size_check_fail_not_shrink(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_release(root, SCENE, {"01.mp3": 100})
            sub = root / SCENE / "CD2"
            sub.mkdir()
            (sub / "02.mp3").write_bytes(b"x" * 100)
            real_scandir = os.scandir

            def scandir(path):
                if Path(path).name == "CD2":
                    raise PermissionError(errno.EACCES, "Permission denied")
                return real_scandir(path)

            with mock.patch.object(core, "_same_device", return_value=False), \
                    mock.patch.object(core.os, "scandir", side_effect=scandir):
                _, result = run(Config(source=root, modes=["letters"]))
            self.assertEqual(result.failed, 1)
            self.assertTrue(any("could not be measured" in e for e in result.errors))
            self.assertTrue((root / SCENE / "01.mp3").exists())

    @unittest.skipIf(os.name == "nt", "POSIX rename semantics")
    def test_existing_empty_target_is_not_replaced_by_the_move(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_release(root, SCENE, {"01.mp3": 100})
            target = root / "OUT" / SCENE
            target.mkdir(parents=True)  # created by "another process" after the earlier check
            with self.assertRaises(FileExistsError):
                core._move(root / SCENE, target)
            self.assertTrue((root / SCENE / "01.mp3").exists())
            self.assertEqual(list(target.iterdir()), [])

    def test_target_created_after_the_check_counts_as_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_release(root, SCENE, {"01.mp3": 100})
            with mock.patch.object(core, "_move", side_effect=FileExistsError(errno.EEXIST, "exists")):
                _, result = run(Config(source=root, modes=["letters"]))
            self.assertEqual((result.skipped_exists, result.failed), (1, 0))

    @unittest.skipIf(os.name == "nt", "POSIX rename semantics")
    def test_rename_no_replace_moves_when_target_is_free(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a").mkdir()
            (root / "a" / "f.txt").write_text("x")
            core._rename_no_replace(root / "a", root / "b")
            self.assertTrue((root / "b" / "f.txt").exists())
            self.assertFalse((root / "a").exists())


class LiveLogTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_every_release_gets_a_line_with_its_outcome(self):
        for i in range(3):
            make_release(self.root, f"Artist_Number{i}-Album_Title-WEB-2012-GRP")
        lines = []
        run(Config(source=self.root, modes=["letters"]), log=lines.append)
        self.assertEqual(lines[0], "Found 3 release(s).")
        moved = [line for line in lines if "moved to" in line]
        self.assertEqual(len(moved), 3)
        self.assertTrue(moved[0].startswith("[1/3] Artist_Number0-Album_Title-WEB-2012-GRP  ->  moved to MP3-ALPHABETICAL"))
        self.assertTrue(moved[2].startswith("[3/3] "))

    def test_skipped_and_failed_releases_are_named_in_the_log(self):
        make_release(self.root, "Artist_Number0-Album_Title-WEB-2012-GRP")
        make_release(self.root, "Artist_Number1-Album_Title-WEB-2012-GRP")
        existing = self.root / "MP3-ALPHABETICAL" / "A" / "Artist_Number0-Album_Title-WEB-2012-GRP"
        existing.mkdir(parents=True)
        real_move = core._move

        def move(source, target, *args, **kwargs):
            if source.name.startswith("Artist_Number1"):
                raise OSError(errno.EIO, "I/O error")
            return real_move(source, target, *args, **kwargs)

        lines = []
        with mock.patch.object(core, "_move", side_effect=move):
            run(Config(source=self.root, modes=["letters"]), log=lines.append)
        text = "\n".join(lines)
        self.assertIn("Number0-Album_Title-WEB-2012-GRP  ->  skipped, the target already exists", text)
        self.assertIn("Number1-Album_Title-WEB-2012-GRP  ->  FAILED:", text)
        self.assertIn("I/O error", text)

    def test_preview_logs_the_planned_target_of_each_release_live(self):
        make_release(self.root, "Artist_Number0-Album_Title-WEB-2012-GRP")
        lines = []
        run(Config(source=self.root, modes=["year"]), dry_run=True, log=lines.append)
        self.assertTrue(any(line.endswith("->  MP3-YEAR" + os.sep + "2012") for line in lines), lines)

    def test_bar_covers_all_modes(self):
        for i in range(2):
            make_release(self.root, f"Artist_Number{i}-Album_Title-WEB-2012-GRP")
        seen = []
        run(Config(source=self.root, modes=["letters", "year"], symlink=True), progress=lambda d, t, m: seen.append((d, t)) if t else None)
        self.assertEqual({t for _, t in seen}, {8})  # 2 modes x (2 planned + 2 moved)
        self.assertEqual(seen[-1], (8, 8))
        done = [d for d, _ in seen]
        self.assertEqual(done, sorted(done))

    def test_preview_bar_has_one_step_per_release_and_mode(self):
        for i in range(4):
            make_release(self.root, f"Artist_Number{i}-Album_Title-WEB-2012-GRP")
        seen = []
        run(Config(source=self.root, modes=["letters"]), dry_run=True,
            progress=lambda d, t, m: seen.append((d, t)) if t else None)
        self.assertEqual(seen[0], (0, 4))
        self.assertEqual(seen[-1], (4, 4))
