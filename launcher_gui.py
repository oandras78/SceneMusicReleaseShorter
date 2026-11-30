"""Entry point for the windowed exe (PyInstaller needs a plain script, not a package module).

Also runs from a source checkout: python launcher_gui.py
"""
import os
import sys

_SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "src")
if os.path.isdir(_SRC):  # running from a source checkout without "pip install"
    sys.path.insert(0, _SRC)

from scenesorter.gui import main  # noqa: E402

raise SystemExit(main())
