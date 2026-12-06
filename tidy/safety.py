"""Guard rails: the robot may read anywhere, but never modify system/app folders or special root folders."""
import os

from .config import APP_DIR, DATA_DIR
from .winpaths import HOME, KNOWN, drive_roots


class SafetyError(Exception):
    pass


def _n(p):
    return os.path.normcase(os.path.normpath(os.path.abspath(p)))


def _within(p, root):
    root = root.rstrip("\\")
    return p == root or p.startswith(root + "\\")


def _protected_trees():
    env = os.environ
    sysdrive = env.get("SystemDrive", "C:")
    trees = [
        env.get("windir", sysdrive + "\\Windows"),
        env.get("ProgramFiles", sysdrive + "\\Program Files"),
        env.get("ProgramFiles(x86)", sysdrive + "\\Program Files (x86)"),
        env.get("ProgramW6432", sysdrive + "\\Program Files"),
        env.get("ProgramData", sysdrive + "\\ProgramData"),
        sysdrive + "\\Recovery",
        sysdrive + "\\PerfLogs",
        env.get("APPDATA", os.path.join(HOME, "AppData", "Roaming")),
        env.get("LOCALAPPDATA", os.path.join(HOME, "AppData", "Local")),
        os.path.join(HOME, "AppData"),
        str(APP_DIR),
        str(DATA_DIR),
    ]
    return [_n(t) for t in trees if t]


_TREES = _protected_trees()
_SPECIAL_NAMES = ["Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos", "OneDrive",
                  "Favorites", "Contacts", "Links", "Saved Games", "Searches", "3D Objects"]
_EXACT = {_n(p) for p in list(KNOWN.values()) + [os.path.join(HOME, s) for s in _SPECIAL_NAMES]
          + [os.path.dirname(HOME), os.path.join(os.path.dirname(HOME), "Public")]}
_BAD_PARTS = {"$recycle.bin", "system volume information", "$windows.~bt", "$windows.~ws"}


def _check_tree(p, original):
    for t in _TREES:
        if _within(p, t):
            raise SafetyError(f"'{original}' is inside a protected system/app folder, so I won't change it.")
    if any(part in _BAD_PARTS for part in p.split("\\")):
        raise SafetyError(f"'{original}' is a protected system location.")


def check_modify(path):
    """The item itself will be renamed / moved / deleted."""
    p = _n(path)
    _check_tree(p, path)
    if p in _EXACT or p in {_n(r) for r in drive_roots()} or len(p) <= 3:
        raise SafetyError(f"'{path}' is a special system folder. I can work inside it, but I won't move, rename or delete it.")


def check_destination(path):
    """Something will be created / placed inside this folder."""
    _check_tree(_n(path), path)
