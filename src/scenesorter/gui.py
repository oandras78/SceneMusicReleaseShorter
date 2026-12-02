"""Small tkinter window around the core. All work runs in a background thread."""
from __future__ import annotations

import os
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from . import __version__
from .core import MODES, Config, run

MODE_LABELS = {
    "letters": "By letter (A, B, C ... 0-9)",
    "flat": "All into one folder (no sort)",
    "type": "By type (WEB, SAT, DAB ...)",
    "group": "By release group",
    "year": "By year",
    "genre": "By genre (tag, then nfo)",
    "artist": "By artist",
    "foreign": "Foreign releases (-DK-, -SE- ...)",
}


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(f"Scene Mp3 Sorter {__version__}")
        self.geometry("760x640")
        self._set_icon()
        self.messages: "queue.Queue" = queue.Queue()
        self.cancel = threading.Event()
        self.worker = None
        self.closing = False
        self.scanning = False
        self.latest = None   # newest progress report of the worker, shown by poll() (older ones may be skipped)
        self.shown = None
        self.protocol("WM_DELETE_WINDOW", self.on_close)

        self.source = tk.StringVar()
        self.dest = tk.StringVar()
        self.symlink = tk.BooleanVar(value=False)
        self.year_start = tk.StringVar()
        self.year_stop = tk.StringVar()
        self.modes = {mode: tk.BooleanVar(value=False) for mode in MODES}

        frame = ttk.Frame(self, padding=10)
        frame.pack(fill="both", expand=True)
        self._row(frame, "Source folder", self.source, self.pick_source)
        self._row(frame, "Output folder (optional)", self.dest, self.pick_dest)

        box = ttk.LabelFrame(frame, text="Sort by", padding=8)
        box.pack(fill="x", pady=8)
        for index, mode in enumerate(MODES):
            ttk.Checkbutton(box, text=MODE_LABELS[mode], variable=self.modes[mode]).grid(
                row=index // 2, column=index % 2, sticky="w", padx=6, pady=1)

        opts = ttk.Frame(frame)
        opts.pack(fill="x")
        ttk.Checkbutton(opts, text="Create symbolic links (do not move)", variable=self.symlink).pack(side="left")
        ttk.Label(opts, text="   Years:").pack(side="left")
        ttk.Entry(opts, textvariable=self.year_start, width=6).pack(side="left")
        ttk.Label(opts, text="to").pack(side="left", padx=3)
        ttk.Entry(opts, textvariable=self.year_stop, width=6).pack(side="left")

        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=8)
        self.preview_btn = ttk.Button(buttons, text="Preview", command=lambda: self.start(dry_run=True))
        self.run_btn = ttk.Button(buttons, text="Run", command=lambda: self.start(dry_run=False))
        self.stop_btn = ttk.Button(buttons, text="Stop", command=self.cancel.set, state="disabled")
        for button in (self.preview_btn, self.run_btn, self.stop_btn):
            button.pack(side="left", padx=(0, 6))

        self.progress = ttk.Progressbar(frame, mode="determinate")
        self.progress.pack(fill="x")
        self.status = tk.StringVar(value="Ready.")
        ttk.Label(frame, textvariable=self.status, anchor="w").pack(fill="x", pady=(4, 0))  # what it is doing now
        self.log = ScrolledText(frame, height=16, state="disabled")
        self.log.pack(fill="both", expand=True, pady=(8, 0))
        self.after(50, self.poll)

    def _set_icon(self) -> None:
        """Window/taskbar icon: from the exe bundle, or from assets/ when run from source."""
        base = getattr(sys, "_MEIPASS", None)
        candidates = [os.path.join(base, "assets", "icon.ico")] if base else []
        candidates.append(os.path.join(os.path.dirname(__file__), "..", "..", "assets", "icon.ico"))
        for path in candidates:
            if os.name == "nt" and os.path.exists(path):
                try:
                    self.iconbitmap(default=path)
                except tk.TclError:
                    pass
                return

    def _row(self, parent, label, var, command) -> None:
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=2)
        ttk.Label(row, text=label, width=24).pack(side="left")
        ttk.Entry(row, textvariable=var).pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="Browse...", command=command).pack(side="left", padx=(6, 0))

    @staticmethod
    def native(path: str) -> str:
        """The folder dialog and typed paths may use / ; show them the way the OS writes them (\\ on Windows)."""
        path = path.strip()
        return os.path.normpath(path) if path else ""

    def pick_source(self) -> None:
        path = filedialog.askdirectory()
        if path:
            self.source.set(self.native(path))

    def pick_dest(self) -> None:
        path = filedialog.askdirectory()
        if path:
            self.dest.set(self.native(path))

    def write(self, text: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def snapshot(self) -> Config:
        """Read every setting on the UI thread; the worker only sees this copy."""
        self.source.set(self.native(self.source.get()))
        if not self.source.get():
            raise ValueError("Choose the source folder first.")
        self.dest.set(self.native(self.dest.get()))
        config = Config(
            source=Path(self.source.get()),
            modes=[mode for mode, var in self.modes.items() if var.get()],
            symlink=self.symlink.get(),
            dest=Path(self.dest.get()) if self.dest.get() else None,
        )
        first, second = self.year_start.get().strip(), self.year_stop.get().strip()
        if first or second:
            try:
                years = [int(first), int(second or first)]
            except ValueError:
                raise ValueError("The years must be numbers, for example 2012 and 2000.")
            if any(not 1900 <= year <= 2100 for year in years):
                raise ValueError("The years must be between 1900 and 2100.")
            config.year_start, config.year_stop = max(years), min(years)
        config.validate()
        return config

    def start(self, dry_run: bool) -> None:
        if self.worker and self.worker.is_alive():
            return
        try:
            config = self.snapshot()
        except ValueError as exc:
            messagebox.showerror("Cannot start", str(exc))
            return
        if not dry_run and not config.symlink and not messagebox.askyesno(
                "Move releases", "The release folders will be MOVED. Continue?"):
            return
        self.cancel.clear()
        self.progress.stop()
        self.progress.configure(mode="determinate", maximum=1, value=0)
        self.scanning = False
        self.status.set("Starting...")
        self.latest = self.shown = None
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        for button in (self.preview_btn, self.run_btn):
            button.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.worker = threading.Thread(target=self.work, args=(config, dry_run))  # not a daemon: never killed mid-copy
        self.worker.start()

    def work(self, config: Config, dry_run: bool) -> None:
        def progress(done: int, total: int, message: str) -> None:
            # Only the newest report matters for the bar and the status line; replacing it is cheap
            # and cannot flood the window thread. One log line per release is queued separately.
            self.latest = (done, total, message)
            if total and message.startswith(("Moving ", "Linking ")):
                self.messages.put(("log", f"[{done + 1}/{total}] {message}"))

        self.messages.put(("log", f"Scanning {config.source} ..."))
        try:
            plans, result = run(config, self.cancel, progress, dry_run)
            for plan in plans:
                self.messages.put(("log", f"[{plan.mode}] {len(plan.items)} release(s), "
                                          f"{plan.unmatched} without matching info"))
                for warning in plan.warnings:
                    self.messages.put(("log", f"! {warning}"))
                if dry_run:
                    for item in plan.items[:200]:
                        self.messages.put(("log", f"  {item.release.name}  ->  {item.target.parent.name}"))
                    if len(plan.items) > 200:
                        self.messages.put(("log", f"  ... and {len(plan.items) - 200} more"))
            for error in result.errors:
                self.messages.put(("log", f"! {error}"))
            if dry_run:
                if result.stopped:
                    self.messages.put(("log", "Preview stopped, it is incomplete. Nothing was changed."))
                else:
                    self.messages.put(("log", "Preview only, nothing was changed."))
            else:
                prefix = "STOPPED. " if result.stopped else ""
                self.messages.put(("log", f"{prefix}Done: {result.done}, skipped (target exists): "
                                          f"{result.skipped_exists}, failed: {result.failed}"))
        except Exception as exc:  # show it instead of dying silently
            self.messages.put(("log", f"! {exc}"))
        self.messages.put(("finished", None))

    def on_close(self) -> None:
        """Closing the window while a job runs asks it to stop and exits once it is safe."""
        if self.worker and self.worker.is_alive():
            if not messagebox.askyesno("Scene Mp3 Sorter",
                                       "A job is still running. Stop it and close the window?"):
                return
            self.closing = True
            self.cancel.set()
            self.stop_btn.configure(state="disabled")
            self.write("Stopping, the window closes when the current file is finished...")
            return
        self.destroy()

    LINES_PER_TICK = 300

    def poll(self) -> None:
        """Runs every 50 ms on the window thread.

        It never loops until the queue is empty: the worker can produce messages as fast as they are
        consumed, and a loop that never returns to the Tk main loop means nothing is repainted
        until the job is over. A bounded number of lines per tick keeps the window alive.
        """
        lines, finished = [], False
        try:
            for _ in range(self.LINES_PER_TICK):
                kind, payload = self.messages.get_nowait()
                if kind == "log":
                    lines.append(payload)
                elif kind == "finished":
                    finished = True
                    break
        except queue.Empty:
            pass
        try:
            if lines:
                self.write("\n".join(lines))
            latest = self.latest
            if latest is not None and latest is not self.shown:
                self.shown = latest
                self.show_progress(*latest)
            if finished and self.finish():
                return  # the window was closed
        except Exception as exc:  # a display problem must never stop the updates
            try:
                self.write(f"! display error: {exc}")
            except Exception:
                pass
        self.after(50, self.poll)

    def show_progress(self, done: int, total: int, message: str) -> None:
        if total:  # moving or linking: a real percentage and the release being handled
            self.status.set(f"{done} of {total} finished   |   {message}")
            if self.scanning:
                self.progress.stop()
                self.progress.configure(mode="determinate")
                self.scanning = False
                self.write(f"Scan finished: {total} release(s) to handle.")
            self.progress.configure(maximum=total, value=done)
        else:  # scanning: the total is not known yet, so the bar just moves
            self.status.set(message)
            if not self.scanning:
                self.scanning = True
                self.progress.configure(mode="indeterminate")
                self.progress.start(15)

    def finish(self) -> bool:
        """The worker is done. Returns True when the window was closed."""
        for button in (self.preview_btn, self.run_btn):
            button.configure(state="normal")
        self.stop_btn.configure(state="disabled")
        self.progress.stop()
        stopped = self.cancel.is_set()
        self.progress.configure(mode="determinate", maximum=1, value=0 if stopped else 1)
        self.scanning = False
        self.status.set("Stopped." if stopped else "Finished.")
        if self.closing:
            self.destroy()
            return True
        return False


def main() -> int:
    App().mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
