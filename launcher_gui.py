"""Entry point for the windowed exe (PyInstaller needs a plain script, not a package module)."""
from scenesorter.gui import main

raise SystemExit(main())
