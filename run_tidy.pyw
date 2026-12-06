"""Launch Zuxxy (no console window when run with pythonw.exe)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from tidy.app import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
