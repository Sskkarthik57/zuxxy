"""Windows path helpers: real user folder locations (OneDrive aware), drives, path resolving."""
import ctypes
import os
import re
import string
import uuid
from ctypes import wintypes


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]


_FOLDER_IDS = {
    "Desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
    "Documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
    "Downloads": "374DE290-123F-4565-9164-39C4925E467B",
    "Pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB",
    "Music": "4BD8D571-6D19-48D3-BE97-422220080E43",
    "Videos": "18989B1D-99B5-455B-841C-AB7C74E4DDFC",
}


def _known_folder(gid):
    try:
        u = uuid.UUID(gid)
        g = _GUID(u.time_low, u.time_mid, u.time_hi_version, (ctypes.c_ubyte * 8)(*u.bytes[8:]))
        buf = ctypes.c_wchar_p()
        fn = ctypes.windll.shell32.SHGetKnownFolderPath
        fn.argtypes = [ctypes.POINTER(_GUID), wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_wchar_p)]
        fn.restype = ctypes.c_long
        if fn(ctypes.byref(g), 0, None, ctypes.byref(buf)) != 0:
            return None
        value = buf.value
        ctypes.windll.ole32.CoTaskMemFree(buf)
        return value
    except Exception:
        return None


HOME = os.path.expanduser("~")
KNOWN = {"Home": HOME}
for _name, _gid in _FOLDER_IDS.items():
    KNOWN[_name] = _known_folder(_gid) or os.path.join(HOME, _name)
_od = os.environ.get("OneDrive") or os.environ.get("OneDriveConsumer")
if _od and os.path.isdir(_od):
    KNOWN["OneDrive"] = _od

EVERYWHERE_WORDS = {"everywhere", "all", "all drives", "computer", "my computer", "this pc", "pc",
                    "entire computer", "whole computer", "system", "laptop", "whole laptop", "*", "\\"}

DRIVE_REMOVABLE, DRIVE_FIXED, DRIVE_REMOTE = 2, 3, 4


def drive_roots():
    roots = []
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    for i, letter in enumerate(string.ascii_uppercase):
        if mask & (1 << i):
            root = f"{letter}:\\"
            if ctypes.windll.kernel32.GetDriveTypeW(root) in (DRIVE_REMOVABLE, DRIVE_FIXED):
                roots.append(root)
    return roots


def drive_type(path):
    root = os.path.splitdrive(os.path.abspath(path))[0] + "\\"
    return ctypes.windll.kernel32.GetDriveTypeW(root)


def has_recycle_bin(path):
    return drive_type(path) == DRIVE_FIXED


_OTHER_USER_ALIAS = re.compile(
    r"^[a-z]:\\users\\[^\\]+\\(?:onedrive\\)?(desktop|documents|downloads|pictures|music|videos)(\\.*)?$", re.I)


def resolve_path(p):
    """Turn whatever the model gave us ('Downloads', '~/x', 'C:/Users/User/Desktop') into a real absolute path."""
    if p is None or str(p).strip() == "":
        return HOME
    p = str(p).strip().strip('"').strip("'")
    p = os.path.expandvars(os.path.expanduser(p)).replace("/", "\\")
    if re.fullmatch(r"[A-Za-z]:", p):
        p += "\\"
    if not os.path.isabs(p):
        first, _, rest = p.partition("\\")
        key = first.lower().strip()
        if key.startswith("my "):
            key = key[3:]
        for name, path in KNOWN.items():
            if name.lower() == key:
                p = os.path.join(path, rest) if rest else path
                break
        else:
            p = os.path.join(HOME, p)
    p = os.path.normpath(p)
    if not os.path.exists(p):
        m = _OTHER_USER_ALIAS.match(p)
        if m:
            fixed = KNOWN[m.group(1).title()] + (m.group(2) or "")
            if os.path.exists(fixed) or os.path.exists(os.path.dirname(fixed)):
                p = os.path.normpath(fixed)
    return p
