"""Entry point for running from source (`python main.py`) and for PyInstaller."""

import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    from lumina.app import main

    sys.exit(main())
