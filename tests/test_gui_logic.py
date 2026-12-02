"""The window logic (message handling, progress, status line) tested without a display.

tkinter is replaced by small stand-ins, so this also runs on machines without Tk.
"""
import importlib
import sys
import threading
import types
import unittest


class Recorder:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        return lambda *args, **kwargs: self.calls.append((name, args, kwargs))


class Var:
    def __init__(self, value=""):
        self.value = value

    def set(self, value):
        self.value = value

    def get(self):
        return self.value


def load_gui():
    stubs = {}
    for name in ("tkinter", "tkinter.ttk", "tkinter.filedialog", "tkinter.messagebox", "tkinter.scrolledtext"):
        stubs[name] = types.ModuleType(name)
    tk = stubs["tkinter"]
    tk.Tk = type("Tk", (), {})
    tk.TclError = Exception
    tk.StringVar = tk.BooleanVar = Var
    tk.ttk, tk.filedialog, tk.messagebox = stubs["tkinter.ttk"], stubs["tkinter.filedialog"], stubs["tkinter.messagebox"]
    stubs["tkinter.scrolledtext"].ScrolledText = object
    saved = {name: sys.modules.get(name) for name in list(stubs) + ["scenesorter.gui"]}
    sys.modules.update(stubs)
    sys.modules.pop("scenesorter.gui", None)
    try:
        return importlib.import_module("scenesorter.gui")
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


class GuiLogicTests(unittest.TestCase):
    def setUp(self):
        self.gui = load_gui()
        app = self.gui.App.__new__(self.gui.App)
        app.messages = __import__("queue").Queue()
        app.progress, app.preview_btn, app.run_btn, app.stop_btn = Recorder(), Recorder(), Recorder(), Recorder()
        app.status = Var()
        app.cancel = threading.Event()
        app.scanning = app.closing = False
        app.latest = app.shown = None
        app.logged = []
        app.write = app.logged.append
        app.after_calls = []
        app.after = lambda ms, fn=None: app.after_calls.append(ms)
        self.app = app

    def test_poll_returns_to_the_main_loop_even_when_the_worker_floods_the_queue(self):
        for i in range(1000):
            self.app.messages.put(("log", f"line {i}"))
        self.app.messages.put(("finished", None))
        self.app.poll()
        self.assertEqual(len(self.app.logged), 1)  # one batched write per tick
        self.assertEqual(self.app.logged[0].count("\n"), self.gui.App.LINES_PER_TICK - 1)
        self.assertEqual(self.app.after_calls, [50])  # it scheduled itself again instead of looping on
        self.assertEqual(self.app.messages.qsize(), 1000 + 1 - self.gui.App.LINES_PER_TICK)

    def test_everything_is_shown_in_the_end_and_in_order(self):
        for i in range(1000):
            self.app.messages.put(("log", f"line {i}"))
        self.app.messages.put(("finished", None))
        for _ in range(20):
            self.app.poll()
        text = "\n".join(self.app.logged).split("\n")
        self.assertEqual(text, [f"line {i}" for i in range(1000)])
        self.assertEqual(self.app.status.get(), "Finished.")

    def test_scanning_then_moving_updates_status_and_bar(self):
        self.app.latest = (3, 0, "Searching releases... 3 found: Artist-Album-WEB-2012-GRP")
        self.app.poll()
        self.assertEqual(self.app.status.get(), "Searching releases... 3 found: Artist-Album-WEB-2012-GRP")
        self.assertIn(("start", (15,), {}), self.app.progress.calls)
        self.app.latest = (10, 40, "Copying 01.mp3")
        self.app.poll()
        self.assertEqual(self.app.status.get(), "25%  (10/40)   |   Copying 01.mp3")
        self.assertIn(("configure", (), {"maximum": 40, "value": 10}), self.app.progress.calls)

    def test_only_the_newest_report_is_shown(self):
        self.app.latest = (1, 10, "Moving A")
        self.app.latest = (7, 10, "Moving G")
        self.app.poll()
        self.assertEqual(self.app.status.get(), "70%  (7/10)   |   Moving G")

    def test_worker_passes_the_lines_of_the_core_through_in_order(self):
        gui = self.gui
        app = self.app
        app.worker = None

        def fake_run(config, cancel, progress, dry_run, log):
            log("Found 2 release(s).")
            progress(0, 4, "Planning letters: A")
            log("[1/2] A  ->  moved to MP3-ALPHABETICAL/A")
            log("[2/2] B  ->  skipped, the target already exists")
            progress(4, 4, "Finished B")
            return [], type("R", (), {"errors": [], "stopped": False, "done": 1, "skipped_exists": 1, "failed": 0})()

        config = type("C", (), {"source": "X:\\Music"})()
        original = gui.run
        gui.run = fake_run
        try:
            app.work(config, dry_run=False)
        finally:
            gui.run = original
        queued = []
        while not app.messages.empty():
            queued.append(app.messages.get())
        logs = [p for k, p in queued if k == "log"]
        self.assertEqual(logs[1:5], ["Found 2 release(s).", "[1/2] A  ->  moved to MP3-ALPHABETICAL/A",
                                     "[2/2] B  ->  skipped, the target already exists",
                                     "Done: 1, skipped (target exists): 1, failed: 0"])
        self.assertTrue(logs[0].startswith("Searching for releases in"))
        self.assertEqual(queued[-1][0], "finished")
        self.assertEqual(app.latest, (4, 4, "Finished B"))


if __name__ == "__main__":
    unittest.main()
