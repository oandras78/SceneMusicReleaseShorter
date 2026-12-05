# Scene Mp3 Sorter

Sort your scene music collection (mp3, flac and more) into tidy folders, fast.
Works on Windows, Linux and macOS. Command line and a small window (tkinter).

Scene releases have names like `Artist_Name-Album_Title-WEB-2012-GROUP`. The sorter
reads those names (and, for genre and artist, the audio tags and the `.nfo` file)
and either **moves** the release folders or creates **symbolic links** to them,
so you can keep one real collection and browse it by year, genre, artist, type ...

> Inspired by *Ultimate Scene Mp3 Sorter* (NIGHTRiDER, 2012). This is a new,
> independent implementation written from scratch.

## Sort modes

| Mode      | Output folder       | What it uses |
|-----------|---------------------|--------------|
| `letters` | `MP3-ALPHABETICAL`  | first letter of the name (`0-9`, `#` for the rest, `VA` for `VA-...` releases) |
| `flat`    | `MP3-UNSORTED`      | collects releases from anywhere in the tree into one folder |
| `type`    | `MP3-TYPE`          | `WEB`, `DAB`, `SAT`, `LIVE`, `FM`, `STREAM`, `EP`, `SBD`, `CABLE`, `VLS`, `DVBS`, `BOOTLEG`, `VINYL`, `CDS`, `CDM`, `CDR`, `DVD`, `MCD` |
| `group`   | `MP3-GROUP`         | release group (the part after the last `-`) |
| `year`    | `MP3-YEAR`          | the year in the name; optional range, both ends included |
| `genre`   | `MP3-GENRE`         | genre tag of the audio files; if missing or "Unknown", the `Genre` line of the `.nfo` |
| `artist`  | `MP3-ARTIST`        | artist tag; if missing, the artist part of the release name |
| `foreign` | `MP3-FOREIGN`       | country tags `-SE- -DE- -PL- -NO- -DK- -FI- -NL- -FR- -CZ- -ES- -RU- -RO-` |

## Supported formats / Támogatott formátumok

Recognized audio files: `.mp3 .flac .wav .m4a .mp4 .ogg .oga .opus .wma .ape .wv .aac`.
Release detection and sorting work with all of them.

Genre and artist are read from:

- **MP3:** ID3v1 and ID3v2.2-2.4 tags.
- **FLAC:** Vorbis comment block (a FLAC file with an ID3 tag in front is handled too).
- **WAV and AAC:** an ID3 tag, if the file has one.
- **Other formats** (m4a, ogg, opus, wma, ape, wv): read with the optional `mutagen` package
  (`pip install mutagen`). `build.bat` bundles it into the exe.

Fallback: if a file has no tag, the genre is taken from the `.nfo` file. This works for every
format when the genre fallback is on (`--genre-fallback` on the command line; the window's
"By genre (tag, then nfo)" mode always does this).

*Magyarul:* Felismert hangfájlok: `.mp3 .flac .wav .m4a .mp4 .ogg .oga .opus .wma .ape .wv .aac`.
A kiadás-mappa felismerése és a rendezés mindegyikkel megy.

- **MP3:** ID3v1 és ID3v2.2-2.4 címkékből.
- **FLAC:** Vorbis comment blokkból (az elején ID3 címkét tartalmazó FLAC-ot is kezeli).
- **WAV és AAC:** ID3 címkét keres a fájlban, ha van benne.
- **Többi formátum** (m4a, ogg, opus, wma, ape, wv): a `mutagen` csomag olvassa őket, ha telepítve
  van. A `build.bat` beleteszi az exe-be.
- **Tartalék:** ha egy fájlban nincs címke, a műfajt az NFO fájlból veszi (`--genre-fallback`).

## Install

```
pip install .            # or:  pip install ".[tags]"  for the extra formats
```

or run it straight from the source folder: `python -m scenesorter ...` (set `PYTHONPATH=src`).

## Windows exe

Install Python 3.9+ from python.org once (tick "Add python.exe to PATH" and "tcl/tk and IDLE"), then double-click **`build.bat`**.
It creates `dist\SceneMp3Sorter.exe` (the window version, runs without Python). `build.bat cli` builds the command line
`dist\scenesorter.exe` instead, `build.bat all` builds both. The first run downloads PyInstaller (about a minute),
later runs are much faster. If it is still slow, exclude the folder from Windows Defender real-time scanning while building.

Manual command (after `pip install pyinstaller`):

```
pyinstaller --onefile --windowed --name SceneMp3Sorter --paths src launcher_gui.py
```

On GitHub, the *build-windows-exe* workflow builds them too: run it from the Actions tab, or push a tag like `v2.28`
and the exes are attached to the release.

## Use

The command line only **previews** unless you add `--apply`:

```
scenesorter D:\Music -m year -y 2012-2000            # preview
scenesorter D:\Music -m year -y 2012-2000 --apply    # move the releases
scenesorter D:\Music -m genre -m artist -m year --symlink --apply   # several views at once, as links
scenesorter D:\Music -m genre --genre-fallback Unknown --apply     # put releases without genre in "Unknown"
scenesorter D:\Music -m letters -d E:\Sorted --apply               # create the MP3-* folders elsewhere
```

Window: `scenesorter-gui` (or `python -m scenesorter.gui`). Tick the modes, press **Preview**, then **Run**.

Options: `-m/--mode` (repeat for more), `-s/--symlink`, `-d/--dest`, `-y/--years START-STOP`,
`--genre-fallback NAME`, `--apply`, `-v`.

Moving works with one mode at a time (the release leaves its place). With `--symlink` you can combine any modes.

## Safe by design

* Preview first; nothing changes without `--apply` (or the Run button).
* A release is a folder whose name has no spaces, is at least 16 characters long and contains audio. Releases are never entered, so CD1/CD2 folders are not counted as separate releases.
* **0 byte files are ignored.** A release with only empty audio files is not a release.
* Free space is checked before the run. If a move to another drive needs more room than is free, that release is skipped untouched; if the disk fills up, the run stops cleanly. Between drives a release is copied under a temporary name and renamed into place only when the copy is complete, so an error, the Stop button or Ctrl+C never leaves a half copy that looks finished, and the original stays. The original is deleted only after a complete copy; if that deletion fails you get a message and the finished copy is kept. Closing the window during a run asks the job to stop first.
* Symbolic links and Windows junctions are never followed, and folders deeper than 16 levels inside a release are ignored, so a folder loop cannot hang the scan.
* Existing target folders are never overwritten (they are counted as "skipped").
* The program's own `MP3-*` folders and all symlinks / junctions are skipped while scanning, so you can sort a whole drive and run again without loops or double work.
* A damaged tag or an unreadable folder never stops the run.
* The window runs the work in a background thread on a copy of your settings; **Stop** ends it at the next safe point.
* Folder names made from tags are cleaned for Windows (forbidden characters, trailing dots, `CON`/`NUL`..., length).

## Notes

* Symbolic links need an NTFS drive on Windows, and either an administrator console or Developer Mode (Settings > For developers). macOS and Linux need nothing special.
* Same-drive moves are instant renames; moving to another drive copies the data.
* Folder names are written with dots instead of spaces (`Daft.Punk`), and the same genre/artist in different letter case ends up in one folder.
* Genre mode takes the genre most of the first five files agree on. Year mode prefers a year that stands alone between dashes (`-2012-`) over a year inside the title. Accented first letters sort with their base letter (`E` for `É`).
* The free-space check is made before a copy starts; if the disk fills up later, the copy is stopped and cleaned up. Every cross-drive copy goes into a uniquely named `.<name>.<random>.partial` folder first. A `.partial` folder that stays behind (power cut, killed process) is never mistaken for a release and can be deleted by hand.
* Known limits: the country list for foreign mode is fixed (`SE DE PL NO DK FI NL FR CZ ES RU RO`); a release group name with a hyphen in it is not recognized; ID3 frames that are compressed or encrypted are skipped. Paths close to the Windows 260 character limit use the `\\?\` form, which has not been tried on a real Windows system yet.
* From a source checkout you can also start the programs without installing anything: `python launcher_cli.py --help` and `python launcher_gui.py`.
* The destination folder must not be inside a release folder; the program stops with a message before it changes anything.

The icon is in `assets/` (`python tools/make_icon.py` redraws it, needs Pillow).

## Development

```
python -m unittest discover -s tests -v     # with PYTHONPATH=src:tests
```

Pure Python 3.9+, no required dependencies. The core (`scenesorter/core.py`) has no GUI or terminal code.
The tkinter window (`gui.py`) is a thin layer around it.

## License

MIT, see `LICENSE`.
