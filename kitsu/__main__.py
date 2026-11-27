import sys

try:
    import edge_tts  # noqa: F401 - preload before PySide6/shiboken6 import hook
except Exception:
    pass

from kitsu.main_ui import main

if __name__ == "__main__":
    sys.exit(main())
