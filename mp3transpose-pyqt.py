#!/usr/bin/env python3

#   File: mp3transpose-pyqt.py
#   Type: Python 3 script
#   Bulk pitch-shift (transpose) MP3 files by semitones through a PyQt6 GUI.

#   Copyright (C) 2026 fkol-k4 (fkolyvas@gmail.com)

#   This program is free software; you can redistribute it and/or modify
#   it under the terms of the GNU General Public License as published by
#   the Free Software Foundation version 2.

#   This program is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#   GNU General Public License for more details.

#   You should have received a copy of the GNU General Public License along
#   with this program; if not, write to the Free Software Foundation, Inc.,
#   51 Franklin Street, Fifth Floor, Boston, MA 02110-1301 USA.

"""
MP3 Transposer - bulk pitch-shift MP3 files by a number of semitones.

Pipeline per file (highest quality available on Debian):
  1. ffmpeg      : decode MP3 -> 32-bit float WAV (no quality loss)
  2. rubberband  : pitch shift with the R3 "finer" engine (tempo unchanged)
  3. ffmpeg/LAME : encode back to MP3 at the source bitrate, best encoder
                   quality (-q 0), same sample rate, tags + cover art copied

Debian 13 packages:  sudo apt install python3-pyqt6 ffmpeg rubberband-cli
"""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from PyQt6.QtCore import QObject, QRunnable, Qt, QThreadPool, pyqtSignal
from PyQt6.QtGui import QAction, QIcon
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QFileDialog, QGroupBox,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow, QMessageBox,
    QPlainTextEdit, QProgressBar, QPushButton, QSpinBox, QSplitter,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

APP_NAME = "MP3 Transposer"
OUTPUT_RE = re.compile(r"-\d+(up|down)$")   # names this app produces

# Valid MP3 bitrates (kbit/s)
MPEG1_RATES = [32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320]
MPEG2_RATES = [8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160]


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def output_name(src: Path, semitones: int) -> str:
    direction = "up" if semitones > 0 else "down"
    return f"{src.stem}-{abs(semitones)}{direction}{src.suffix}"


def probe(path: Path) -> dict:
    """Return bitrate (bps), sample rate, channels, duration, VBR flag."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json",
         "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True, check=True).stdout
    data = json.loads(out)
    audio = next(s for s in data["streams"] if s["codec_type"] == "audio")
    fmt = data.get("format", {})
    bitrate = int(audio.get("bit_rate") or fmt.get("bit_rate") or 0)
    return {
        "bitrate": bitrate,
        "sample_rate": int(audio.get("sample_rate", 44100)),
        "channels": int(audio.get("channels", 2)),
        "duration": float(fmt.get("duration", 0) or 0),
        "vbr": is_vbr(path),
    }


def is_vbr(path: Path) -> bool:
    """Detect VBR via the Xing/VBRI header (a LAME CBR file says 'Info')."""
    try:
        with open(path, "rb") as f:
            head = f.read(256 * 1024)
    except OSError:
        return False
    # Skip ID3v2 tag if present
    if head[:3] == b"ID3" and len(head) >= 10:
        size = ((head[6] & 0x7F) << 21) | ((head[7] & 0x7F) << 14) | \
               ((head[8] & 0x7F) << 7) | (head[9] & 0x7F)
        start = 10 + size
        if start < len(head):
            head = head[start:start + 4096]
        else:
            with open(path, "rb") as f:
                f.seek(start)
                head = f.read(4096)
    else:
        head = head[:4096]
    return b"Xing" in head or b"VBRI" in head


def snap_bitrate(bps: int, sample_rate: int) -> int:
    """Snap to the nearest legal MP3 bitrate, in kbit/s."""
    kbps = max(1, round(bps / 1000))
    table = MPEG1_RATES if sample_rate >= 32000 else MPEG2_RATES
    return min(table, key=lambda r: abs(r - kbps))


def human_kbps(info: dict) -> str:
    k = snap_bitrate(info["bitrate"], info["sample_rate"])
    return f"{'~' if info['vbr'] else ''}{k} kbps{' VBR' if info['vbr'] else ''}"


def missing_tools() -> list:
    return [t for t in ("ffmpeg", "ffprobe", "rubberband") if not shutil.which(t)]


# --------------------------------------------------------------------------
# Worker
# --------------------------------------------------------------------------
class JobSignals(QObject):
    status = pyqtSignal(int, str)          # row, text
    finished = pyqtSignal(int, bool, str)  # row, ok, message


class TransposeJob(QRunnable):
    def __init__(self, row, src: Path, dest: Path, semitones: int,
                 formant: bool, centre_focus: bool, cancel_event, registry):
        super().__init__()
        self.row, self.src, self.dest = row, src, dest
        self.semitones = semitones
        self.formant, self.centre_focus = formant, centre_focus
        self.cancel = cancel_event
        self.registry = registry  # shared set of running Popen objects
        self.signals = JobSignals()

    def _run(self, cmd):
        if self.cancel.is_set():
            raise RuntimeError("Cancelled")
        p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                             stderr=subprocess.PIPE, text=True,
                             start_new_session=True)
        self.registry.add(p)
        try:
            _, err = p.communicate()
        finally:
            self.registry.discard(p)
        if self.cancel.is_set():
            raise RuntimeError("Cancelled")
        if p.returncode != 0:
            tail = "\n".join((err or "").strip().splitlines()[-5:])
            raise RuntimeError(f"{Path(cmd[0]).name} failed:\n{tail}")

    def run(self):
        emit = self.signals.status.emit
        try:
            info = probe(self.src)
            with tempfile.TemporaryDirectory(prefix="mp3transpose-") as tmp:
                wav_in = os.path.join(tmp, "in.wav")
                wav_out = os.path.join(tmp, "out.wav")
                part = self.dest.with_name(self.dest.name + ".part")

                emit(self.row, "Decoding…")
                self._run(["ffmpeg", "-nostdin", "-v", "error", "-y",
                           "-i", str(self.src), "-map", "0:a:0",
                           "-c:a", "pcm_f32le", wav_in])

                emit(self.row, f"Shifting {self.semitones:+d} st…")
                rb = ["rubberband", "-q", "-3", "-p", str(self.semitones)]
                if self.formant:
                    rb.append("-F")
                if self.centre_focus and info["channels"] == 2:
                    rb.append("--centre-focus")
                self._run(rb + [wav_in, wav_out])

                emit(self.row, "Encoding…")
                kbps = snap_bitrate(info["bitrate"], info["sample_rate"])
                enc = ["ffmpeg", "-nostdin", "-v", "error", "-y",
                       "-i", wav_out, "-i", str(self.src),
                       "-map", "0:a:0", "-map", "1:v?",        # audio + cover art
                       "-map_metadata", "1",                    # copy all tags
                       "-c:a", "libmp3lame", "-b:a", f"{kbps}k",
                       "-compression_level", "0",               # LAME -q 0
                       "-ar", str(info["sample_rate"]),
                       "-ac", str(info["channels"])]
                enc += ["-c:v", "copy", "-id3v2_version", "3",
                        "-write_id3v1", "1", "-f", "mp3", str(part)]
                try:
                    self._run(enc)
                    os.replace(part, self.dest)
                finally:
                    if part.exists():
                        part.unlink()

            # VBR sources are encoded as CBR at their average bitrate
            # (LAME's ABR mode undershoots the target noticeably).
            self.signals.finished.emit(self.row, True, f"Done ({kbps} kbps CBR)")
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            self.signals.finished.emit(
                self.row, False, "Cancelled" if msg == "Cancelled" else msg)


# --------------------------------------------------------------------------
# GUI
# --------------------------------------------------------------------------
class FileTable(QTableWidget):
    """File list that accepts dropped files and folders."""
    dropped = pyqtSignal(list)

    def __init__(self):
        super().__init__(0, 3)
        self.setHorizontalHeaderLabels(["File", "Bitrate", "Status"])
        h = self.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        h.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        self.setColumnWidth(2, 220)
        self.verticalHeader().setVisible(False)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DropOnly)

    def dragEnterEvent(self, e):
        e.acceptProposedAction() if e.mimeData().hasUrls() else e.ignore()

    def dragMoveEvent(self, e):
        e.acceptProposedAction() if e.mimeData().hasUrls() else e.ignore()

    def dropEvent(self, e):
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if paths:
            self.dropped.emit(paths)
            e.acceptProposedAction()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(860, 600)
        self.files: list[Path] = []
        self.pool = QThreadPool()
        self.cancel_event = threading.Event()
        self.running_procs: set = set()
        self.pending = 0
        self.ok_count = self.fail_count = 0
        self._build_ui()

    # ---- UI --------------------------------------------------------------
    def _build_ui(self):
        central = QWidget()
        root = QVBoxLayout(central)

        # File buttons
        row = QHBoxLayout()
        self.btn_add_files = QPushButton(QIcon.fromTheme("document-open"), "Add files…")
        self.btn_add_folder = QPushButton(QIcon.fromTheme("folder-open"), "Add folder…")
        self.chk_recursive = QCheckBox("Include subfolders")
        self.btn_remove = QPushButton(QIcon.fromTheme("list-remove"), "Remove selected")
        self.btn_clear = QPushButton(QIcon.fromTheme("edit-clear"), "Clear")
        for w in (self.btn_add_files, self.btn_add_folder, self.chk_recursive):
            row.addWidget(w)
        row.addStretch()
        row.addWidget(self.btn_remove)
        row.addWidget(self.btn_clear)
        root.addLayout(row)

        self.table = FileTable()
        self.table.dropped.connect(self.add_paths)
        log_box = QPlainTextEdit(readOnly=True)
        log_box.setMaximumBlockCount(2000)
        self.log = log_box
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.table)
        split.addWidget(self.log)
        split.setSizes([400, 120])
        root.addWidget(split, 1)

        # Settings
        box = QGroupBox("Settings")
        g = QVBoxLayout(box)

        r1 = QHBoxLayout()
        r1.addWidget(QLabel("Pitch shift:"))
        self.spin = QSpinBox()
        self.spin.setRange(-24, 24)
        self.spin.setValue(2)
        self.spin.setSuffix(" semitones")
        self.spin.setMinimumWidth(140)
        self.spin.valueChanged.connect(self._update_example)
        r1.addWidget(self.spin)
        self.lbl_example = QLabel()
        self.lbl_example.setStyleSheet("color: gray;")
        r1.addWidget(self.lbl_example)
        r1.addStretch()
        r1.addWidget(QLabel("Parallel jobs:"))
        self.spin_jobs = QSpinBox()
        self.spin_jobs.setRange(1, max(1, os.cpu_count() or 1))
        self.spin_jobs.setValue(max(1, min(4, (os.cpu_count() or 2) // 2)))
        r1.addWidget(self.spin_jobs)
        g.addLayout(r1)

        r2 = QHBoxLayout()
        self.chk_formant = QCheckBox("Preserve formants (more natural voices)")
        self.chk_formant.setToolTip(
            "Keeps the vocal timbre natural (less 'chipmunk' / 'giant' effect).")
        self.chk_centre = QCheckBox("Centre focus (stereo)")
        self.chk_centre.setToolTip(
            "Improves focus of centre-panned material such as lead vocals.")
        self.chk_centre.setChecked(True)
        self.chk_overwrite = QCheckBox("Overwrite existing output files")
        for w in (self.chk_formant, self.chk_centre, self.chk_overwrite):
            r2.addWidget(w)
        r2.addStretch()
        g.addLayout(r2)

        r3 = QHBoxLayout()
        self.chk_outdir = QCheckBox("Save to folder:")
        self.out_edit = QLineEdit()
        self.out_edit.setPlaceholderText("(same folder as each source file)")
        self.out_edit.setEnabled(False)
        self.btn_outdir = QPushButton("Browse…")
        self.btn_outdir.setEnabled(False)
        self.chk_outdir.toggled.connect(self.out_edit.setEnabled)
        self.chk_outdir.toggled.connect(self.btn_outdir.setEnabled)
        r3.addWidget(self.chk_outdir)
        r3.addWidget(self.out_edit, 1)
        r3.addWidget(self.btn_outdir)
        g.addLayout(r3)
        root.addWidget(box)

        # Run row
        r4 = QHBoxLayout()
        self.progress = QProgressBar()
        self.progress.setFormat("%v / %m")
        self.btn_start = QPushButton(QIcon.fromTheme("media-playback-start"), "Transpose")
        self.btn_start.setMinimumWidth(130)
        self.btn_cancel = QPushButton(QIcon.fromTheme("process-stop"), "Cancel")
        self.btn_cancel.setEnabled(False)
        r4.addWidget(self.progress, 1)
        r4.addWidget(self.btn_start)
        r4.addWidget(self.btn_cancel)
        root.addLayout(r4)

        self.setCentralWidget(central)

        self.btn_add_files.clicked.connect(self.pick_files)
        self.btn_add_folder.clicked.connect(self.pick_folder)
        self.btn_remove.clicked.connect(self.remove_selected)
        self.btn_clear.clicked.connect(self.clear_files)
        self.btn_outdir.clicked.connect(self.pick_outdir)
        self.btn_start.clicked.connect(self.start)
        self.btn_cancel.clicked.connect(self.cancel)

        quit_act = QAction("Quit", self, shortcut="Ctrl+Q", triggered=self.close)
        self.addAction(quit_act)

        self._update_example()
        self.statusBar().showMessage("Add MP3 files or a folder (drag & drop works too).")

    def _update_example(self):
        n = self.spin.value()
        if n == 0:
            self.lbl_example.setText("choose a non-zero shift")
        else:
            self.lbl_example.setText("→ " + output_name(Path("song.mp3"), n))

    # ---- File list -----------------------------------------------------
    def pick_files(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Select MP3 files", str(Path.home()), "MP3 files (*.mp3 *.MP3)")
        self.add_paths(paths)

    def pick_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Select folder", str(Path.home()))
        if d:
            self.add_paths([d])

    def pick_outdir(self):
        d = QFileDialog.getExistingDirectory(self, "Output folder", str(Path.home()))
        if d:
            self.out_edit.setText(d)

    def add_paths(self, paths):
        new = []
        for p in map(Path, paths):
            if p.is_dir():
                it = p.rglob("*") if self.chk_recursive.isChecked() else p.iterdir()
                found = sorted(f for f in it if f.is_file() and f.suffix.lower() == ".mp3")
                # Don't pick up files this app already produced
                skipped = [f for f in found if OUTPUT_RE.search(f.stem)]
                if skipped:
                    self.log.appendPlainText(
                        f"Ignored {len(skipped)} already-transposed file(s) in {p.name}")
                new += [f for f in found if not OUTPUT_RE.search(f.stem)]
            elif p.is_file() and p.suffix.lower() == ".mp3":
                new.append(p)
        known = set(self.files)
        added = 0
        for f in new:
            f = f.resolve()
            if f in known:
                continue
            known.add(f)
            self.files.append(f)
            r = self.table.rowCount()
            self.table.insertRow(r)
            item = QTableWidgetItem(f.name)
            item.setToolTip(str(f))
            self.table.setItem(r, 0, item)
            try:
                br = human_kbps(probe(f))
            except Exception:  # noqa: BLE001
                br = "?"
            self.table.setItem(r, 1, QTableWidgetItem(br))
            self.table.setItem(r, 2, QTableWidgetItem("Ready"))
            added += 1
        self.statusBar().showMessage(f"{len(self.files)} file(s) in list"
                                     + (f" — {added} added" if added else ""))

    def remove_selected(self):
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        for r in rows:
            self.table.removeRow(r)
            del self.files[r]
        self.statusBar().showMessage(f"{len(self.files)} file(s) in list")

    def clear_files(self):
        self.table.setRowCount(0)
        self.files.clear()
        self.statusBar().showMessage("List cleared")

    # ---- Processing ----------------------------------------------------
    def _set_busy(self, busy: bool):
        for w in (self.btn_add_files, self.btn_add_folder, self.btn_remove,
                  self.btn_clear, self.btn_start, self.spin, self.spin_jobs,
                  self.chk_formant, self.chk_centre, self.chk_overwrite,
                  self.chk_outdir, self.chk_recursive):
            w.setEnabled(not busy)
        self.out_edit.setEnabled(not busy and self.chk_outdir.isChecked())
        self.btn_outdir.setEnabled(not busy and self.chk_outdir.isChecked())
        self.btn_cancel.setEnabled(busy)
        self.table.setAcceptDrops(not busy)

    def start(self):
        missing = missing_tools()
        if missing:
            QMessageBox.critical(
                self, APP_NAME,
                "Missing program(s): " + ", ".join(missing) +
                "\n\nInstall with:\n  sudo apt install ffmpeg rubberband-cli")
            return
        n = self.spin.value()
        if n == 0:
            QMessageBox.information(self, APP_NAME, "Choose a non-zero pitch shift.")
            return
        if not self.files:
            QMessageBox.information(self, APP_NAME, "Add some MP3 files first.")
            return
        outdir = None
        if self.chk_outdir.isChecked():
            if not self.out_edit.text().strip():
                QMessageBox.information(self, APP_NAME, "Choose an output folder.")
                return
            outdir = Path(self.out_edit.text().strip()).expanduser()
            outdir.mkdir(parents=True, exist_ok=True)

        self.cancel_event.clear()
        self.pool.setMaxThreadCount(self.spin_jobs.value())
        self.ok_count = self.fail_count = 0
        self.pending = 0
        jobs = []
        for row, src in enumerate(self.files):
            dest = (outdir or src.parent) / output_name(src, n)
            if dest.exists() and not self.chk_overwrite.isChecked():
                self._set_status(row, "Skipped (output exists)")
                self.log.appendPlainText(f"SKIP  {src.name}: {dest.name} already exists")
                continue
            job = TransposeJob(row, src, dest, n, self.chk_formant.isChecked(),
                               self.chk_centre.isChecked(), self.cancel_event,
                               self.running_procs)
            job.signals.status.connect(self._set_status)
            job.signals.finished.connect(self._job_done)
            self._set_status(row, "Queued")
            jobs.append(job)

        if not jobs:
            self.statusBar().showMessage("Nothing to do.")
            return
        self.pending = len(jobs)
        self.progress.setRange(0, len(jobs))
        self.progress.setValue(0)
        self._set_busy(True)
        self.log.appendPlainText(f"--- Transposing {len(jobs)} file(s) by {n:+d} semitones ---")
        self.statusBar().showMessage("Working…")
        for j in jobs:
            self.pool.start(j)

    def cancel(self):
        self.cancel_event.set()
        self.pool.clear()  # drop queued jobs
        for p in list(self.running_procs):
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
        # Mark queued rows that will never start
        for r in range(self.table.rowCount()):
            if self.table.item(r, 2).text() == "Queued":
                self._job_done(r, False, "Cancelled")
        self.statusBar().showMessage("Cancelling…")

    def _set_status(self, row, text):
        if row < self.table.rowCount():
            self.table.item(row, 2).setText(text)

    def _job_done(self, row, ok, msg):
        if self.pending <= 0:
            return
        self.pending -= 1
        name = self.files[row].name if row < len(self.files) else "?"
        if ok:
            self.ok_count += 1
            self._set_status(row, "✔ " + msg)
            self.log.appendPlainText(f"OK    {name}: {msg}")
        else:
            self.fail_count += 1
            short = msg.splitlines()[0] if msg else "Error"
            self._set_status(row, "✘ " + short)
            if msg != "Cancelled":
                self.log.appendPlainText(f"FAIL  {name}: {msg}")
        self.progress.setValue(self.progress.maximum() - self.pending)
        if self.pending == 0:
            self._set_busy(False)
            summary = f"Finished: {self.ok_count} done, {self.fail_count} failed/cancelled."
            self.statusBar().showMessage(summary)
            self.log.appendPlainText(summary)

    def closeEvent(self, e):
        if self.pending > 0:
            if QMessageBox.question(self, APP_NAME, "Jobs are running. Cancel and quit?") \
                    != QMessageBox.StandardButton.Yes:
                e.ignore()
                return
            self.cancel()
            self.pool.waitForDone(5000)
        e.accept()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName("mp3transpose-pyqt")
    w = MainWindow()
    w.show()
    if len(sys.argv) > 1:
        w.add_paths(sys.argv[1:])
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
