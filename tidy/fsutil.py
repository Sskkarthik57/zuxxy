import os


def human_size(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def unique_path(folder, name):
    base, ext = os.path.splitext(name)
    if os.path.isdir(os.path.join(folder, name)):
        base, ext = name, ""
    cand = os.path.join(folder, name)
    i = 1
    while os.path.exists(cand):
        cand = os.path.join(folder, f"{base} ({i}){ext}")
        i += 1
    return cand


def _read_info_file(path):
    """Parse a Recycle Bin $I file -> (deleted_filetime, original_path)."""
    with open(path, "rb") as f:
        data = f.read()
    version = int.from_bytes(data[0:8], "little")
    filetime = int.from_bytes(data[16:24], "little")
    if version >= 2:
        length = int.from_bytes(data[24:28], "little")
        original = data[28:28 + length * 2].decode("utf-16-le", "ignore")
    else:
        original = data[24:24 + 520].decode("utf-16-le", "ignore")
    return filetime, original.split("\x00")[0]


def restore_from_recycle_bin(original):
    """Put a recycled item back where it was. Returns the restored path or None."""
    drive = os.path.splitdrive(os.path.abspath(original))[0]
    bin_root = drive + "\\$Recycle.Bin"
    target_key = os.path.normcase(os.path.normpath(original))
    best = None
    try:
        sids = os.listdir(bin_root)
    except OSError:
        return None
    for sid in sids:
        folder = os.path.join(bin_root, sid)
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for name in names:
            if not name.startswith("$I"):
                continue
            try:
                ft, orig = _read_info_file(os.path.join(folder, name))
            except OSError:
                continue
            if os.path.normcase(os.path.normpath(orig)) == target_key and (best is None or ft > best[0]):
                best = (ft, os.path.join(folder, name), os.path.join(folder, "$R" + name[2:]))
    if not best or not os.path.exists(best[2]):
        return None
    parent = os.path.dirname(original)
    os.makedirs(parent, exist_ok=True)
    dest = original if not os.path.exists(original) else unique_path(parent, os.path.basename(original))
    os.rename(best[2], dest)
    try:
        os.remove(best[1])
    except OSError:
        pass
    return dest
