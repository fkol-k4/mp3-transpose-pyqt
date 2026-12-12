# mp3-transpose-pyqt

A small PyQt6 desktop app for transposing (pitch-shifting) many MP3 files at once
by a chosen number of semitones, up or down, without changing their tempo.
Written for Debian 13 (Trixie), and should work on any Linux distribution that has
Python 3, PyQt6, FFmpeg and Rubber Band.

## Features

- Transpose many MP3s in one go: pick files, add a whole folder (optionally with
  subfolders), or drag and drop them onto the list.
- Shift from **−24 to +24 semitones**. Only the pitch changes; tempo and length stay the same.
- Output files keep the original name plus the change, e.g. `song.mp3` becomes
  `song-3up.mp3` (3 semitones up) or `song-2down.mp3` (2 semitones down).
- Output goes to the same folder as each source file by default; you can pick another folder.
  Originals are never modified.
- Best quality available from open-source tools:
  - Pitch shifting with [Rubber Band](https://breakfastquay.com/rubberband/)'s
    high-quality **R3 ("finer")** engine, on 32-bit float audio.
  - Encoding with LAME at its highest quality setting (`-q 0`).
  - **Same bitrate and sample rate** as the original file. VBR files are encoded as
    CBR at their average bitrate.
  - ID3 tags (title, artist, album, …) and cover art are copied to the new file.
- Optional **Preserve formants**, for more natural-sounding voices after large shifts.
- Optional **Centre focus** for stereo files (keeps centre-panned vocals clearer).
- Several files can be processed in parallel, with per-file status, a progress bar
  and a Cancel button.
- Existing output files are skipped unless **Overwrite existing output files** is ticked.
  When adding a folder, files the app already produced (`-3up`, `-2down`, …) are ignored.

## Requirements

```bash
sudo apt install python3-pyqt6 ffmpeg rubberband-cli
```

## Installation

Clone the repository and run the installer. It installs the packages above, copies
the app to `~/.local/bin/mp3-transposer` and adds **MP3 Transposer** to your
applications menu:

```bash
git clone https://github.com/fkol-k4/mp3-transpose-pyqt.git
cd mp3-transpose-pyqt
sh install.sh
```

Or run it straight from the folder without installing:

```bash
chmod +x mp3-transpose-pyqt.py
./mp3-transpose-pyqt.py
```

You can also pass files or folders on the command line:
`./mp3-transpose-pyqt.py ~/Music/Songs`.

## Usage

1. Click **Add files…** or **Add folder…** (or drag MP3s / folders onto the list).
2. Set the **Pitch shift** in semitones. Positive values go up, negative go down.
   The example next to it shows how output files will be named.
3. Optionally tick **Preserve formants**, **Save to folder** or **Overwrite existing output files**.
4. Click **Transpose**.

## How it works

For each file the app runs:

1. `ffmpeg` decodes the MP3 to a temporary 32-bit float WAV file.
2. `rubberband -3 -p <semitones>` shifts the pitch with the R3 engine.
3. `ffmpeg` (libmp3lame) encodes the result back to MP3 at the original bitrate and
   sample rate, copying the tags and cover art from the source file.

The output is first written to a `.part` file and renamed only when encoding
succeeds, so a failed or cancelled job never leaves a half-written MP3 behind.

## License

Copyright (C) 2026 fkol-k4.
Released under the GNU General Public License version 2. See [LICENSE](LICENSE).
