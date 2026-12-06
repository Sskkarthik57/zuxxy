"""Undo journal. Every change Tidy makes is recorded per request so it can be reversed."""
import json
import os
import shutil
import threading
import time

from send2trash import send2trash

from .config import JOURNAL_FILE
from .fsutil import restore_from_recycle_bin, unique_path

MAX_BATCHES = 30


class Journal:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.current = None
        try:
            self.batches = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            self.batches = []

    def _save(self):
        try:
            self.path.write_text(json.dumps(self.batches[-MAX_BATCHES:], indent=1), encoding="utf-8")
        except OSError:
            pass

    def begin(self, label):
        with self.lock:
            self.current = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "label": label[:120], "ops": []}

    def record(self, op):
        with self.lock:
            if self.current is None:
                self.current = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "label": "action", "ops": []}
            self.current["ops"].append(op)

    def commit(self):
        with self.lock:
            if self.current and self.current["ops"]:
                self.batches.append(self.current)
                self.batches = self.batches[-MAX_BATCHES:]
                self._save()
            self.current = None

    def undo_last(self):
        with self.lock:
            if self.current and self.current["ops"]:
                batch = {"label": self.current["label"], "ops": list(self.current["ops"])}
                self.current["ops"] = []
            elif self.batches:
                batch = self.batches.pop()
            else:
                return "Nothing to undo - I haven't changed anything yet."
        done, failed = [], []
        for op in reversed(batch["ops"]):
            try:
                kind = op["op"]
                if kind == "move":
                    src, dst = op["src"], op["dst"]
                    if not os.path.exists(dst):
                        failed.append(f"{os.path.basename(dst)} is no longer at {os.path.dirname(dst)}")
                        continue
                    parent = os.path.dirname(src)
                    os.makedirs(parent, exist_ok=True)
                    target = src if not os.path.exists(src) else unique_path(parent, os.path.basename(src))
                    shutil.move(dst, target)
                    done.append(f"put back {os.path.basename(target)}")
                elif kind == "create" and op.get("kind") == "dir":
                    p = op["path"]
                    if os.path.isdir(p):
                        for root, dirs, files in os.walk(p, topdown=False):
                            if not os.listdir(root):
                                os.rmdir(root)
                        if os.path.exists(p):
                            failed.append(f"kept folder {os.path.basename(p)} because it isn't empty")
                        else:
                            done.append(f"removed folder {os.path.basename(p)}")
                elif kind in ("create", "copy"):
                    p = op["path"]
                    if os.path.exists(p):
                        send2trash(p)
                        done.append(f"removed {os.path.basename(p)}")
                elif kind == "trash":
                    restored = restore_from_recycle_bin(op["path"])
                    if restored:
                        done.append(f"restored {os.path.basename(restored)} from the Recycle Bin")
                    else:
                        failed.append(f"couldn't find {os.path.basename(op['path'])} in the Recycle Bin")
            except Exception as ex:  # keep going with the rest
                failed.append(f"{op.get('op')} failed: {ex}")
        with self.lock:
            self._save()
        msg = f"Undid \"{batch['label']}\": " + (", ".join(done[:8]) if done else "nothing could be undone")
        if len(done) > 8:
            msg += f" (+{len(done) - 8} more)"
        if failed:
            msg += ". Problems: " + "; ".join(failed[:5])
        return msg


JOURNAL = Journal(JOURNAL_FILE)
