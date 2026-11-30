"""Entry point for the console exe; also runs from a source checkout: python launcher_cli.py --help"""
import os
import sys

_SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "src")
if os.path.isdir(_SRC):  # running from a source checkout without "pip install"
    sys.path.insert(0, _SRC)

from scenesorter.cli import main  # noqa: E402

raise SystemExit(main())
