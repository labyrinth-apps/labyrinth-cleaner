"""What Labyrinth Cleaner remembers: every clean, and one scan a day.

Spec: docs/superpowers/specs/2026-12-25-history-and-growth-design.md.

- `cleans.jsonl` is appended to as a clean goes (start, each item, end), so a crash leaves
  what happened up to then. `scans.jsonl` holds one snapshot per local day.
- History never decides what is deleted and never gets in a clean's way: nothing here raises
  into its callers, and a lock is waited for at most LOCK_WAIT seconds.
- A clean holds a flock on `running-<id>.lock` while it runs. The system drops it when the
  process dies, which tells an interrupted clean from a running one.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import secrets
import stat
import tempfile
import time
from datetime import date

import devclean_core as core

VERSION = 1
CLEANS, SCANS, WRITE_LOCK = "cleans.jsonl", "scans.jsonl", "write.lock"
RUNNING_PREFIX, RUNNING_SUFFIX = "running-", ".lock"
TMP_PREFIX = ".scans-"
LOCK_WAIT = 1.0
ITEM_DAYS, TOTAL_DAYS = 90, 730
CLEAR_BUSY = "A clean is running. Try again when it has finished."
CLEAR_FAILED = "Couldn't clear history."
# What a broken or newer file can throw at the readers.
_BAD = (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError)


def history_dir(home: str) -> str:
    return os.path.join(os.path.dirname(core.settings_path(home)), "History")


def outcome_status(kind: str, ok: bool, msg: str) -> str:
    """How an item's (ok, message) reads to the user: done, trashed, refused or failed."""
    if ok:
        return "trashed" if kind in core.TRASH_KINDS else "done"
    return "refused" if msg.startswith("REFUSED: ") else "failed"


def local_day(t: float) -> date:
    return date.fromtimestamp(t)


def _is_number(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _lines(path: str) -> list:
    """The readable objects of this version in a JSON lines file; anything else is skipped."""
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError:
        return []
    out = []
    for line in raw.split(b"\n"):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("v") == VERSION:
            out.append(d)
    return out


class CleanRecord:
    """The record of one running clean. `ok` turns False once a write failed; after that
    nothing more is tried, so a stuck lock can delay a clean only once."""

    def __init__(self, history: "History", clean_id: str):
        self.id, self.ok = clean_id, False
        self._history, self._fd = history, None

    def _write(self, **event) -> None:
        if self.ok:
            self.ok = self._history._append(dict(event, id=self.id))

    def outcome(self, key: str, status: str, message: str = "") -> None:
        self._write(ev="item", key=key, status=status, message=message)

    def end(self, free_after: int) -> None:
        self._write(ev="end", t=self._history.clock(), free_after=free_after)
        self._release()

    def abandon(self) -> None:
        """Give up on the record: it reads as interrupted, and nothing waits for it."""
        self.ok = False
        self._release()

    def _release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is not None:
            with contextlib.suppress(OSError):
                os.unlink(self._history._running_path(self.id))
            with contextlib.suppress(OSError):
                os.close(fd)


class History:
    def __init__(self, home: str, clock=time.time):
        self.dir, self.clock = history_dir(home), clock

    # -------------------------------------------------------------- files

    def _path(self, name: str) -> str:
        return os.path.join(self.dir, name)

    def _running_path(self, clean_id: str) -> str:
        return self._path(RUNNING_PREFIX + clean_id + RUNNING_SUFFIX)

    def _usable(self) -> bool:
        """The folder is a real folder: a symlink would send writes and deletes elsewhere."""
        try:
            return stat.S_ISDIR(os.lstat(self.dir).st_mode)
        except OSError:
            return False

    @contextlib.contextmanager
    def _locked(self, create: bool = True):
        """Holds the write lock. Raises OSError when the folder is unusable or the lock is busy."""
        if create:
            os.makedirs(self.dir, mode=0o700, exist_ok=True)
        if not self._usable():
            raise OSError("history folder is not a folder")
        fd = os.open(self._path(WRITE_LOCK), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            deadline = time.monotonic() + LOCK_WAIT
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.02)
            yield
        finally:
            os.close(fd)

    def _append(self, event: dict) -> bool:
        try:
            data = json.dumps(dict(event, v=VERSION)).encode() + b"\n"
            with self._locked():
                fd = os.open(self._path(CLEANS),
                             os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "r+b", buffering=0) as f:
                    size = f.seek(0, os.SEEK_END)
                    if size:
                        f.seek(size - 1)
                        if f.read(1) != b"\n":      # a crash cut the last line short
                            data = b"\n" + data
                    return f.write(data) == len(data)
        except Exception:
            return False

    # -------------------------------------------------------------- cleans

    def begin_clean(self, source: str, items: list, free_before: int) -> CleanRecord:
        rec = CleanRecord(self, secrets.token_hex(8))
        try:
            os.makedirs(self.dir, mode=0o700, exist_ok=True)
            if not self._usable():
                return rec
            # Locked before the start line exists: a reader never sees it as interrupted.
            rec._fd = os.open(self._running_path(rec.id),
                              os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            fcntl.flock(rec._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            rec.ok = self._append({
                "ev": "start", "id": rec.id, "t": self.clock(), "source": source,
                "free_before": free_before,
                "items": [{"key": i.key, "category": i.category, "label": i.label, "path": i.path,
                           "deletes": i.deletes, "kind": i.kind, "size": i.size,
                           "upper_bound": bool(i.meta.get("upper_bound"))} for i in items]})
        except Exception:              # a clean must go on whatever happens here
            rec.ok = False
        if not rec.ok:
            rec._release()
        return rec

    def settle(self, clean_id: str, free_after: int) -> bool:
        """The free space the scan after a clean measured: macOS can release space late."""
        return self._append({"ev": "settle", "id": clean_id, "free_after": free_after})

    def _is_running(self, clean_id: str) -> bool:
        try:
            fd = os.open(self._running_path(clean_id), os.O_RDONLY | os.O_NOFOLLOW)
        except OSError:
            return False
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return False
        except OSError:
            return True
        finally:
            os.close(fd)

    def cleans(self) -> list:
        if not self._usable():
            return []
        found = {}
        for e in _lines(self._path(CLEANS)):
            try:
                self._apply(found, e)
            except _BAD:
                continue
        out = list(found.values())
        for c in out:
            if c["state"] is None:
                c["state"] = "running" if self._is_running(c["id"]) else "interrupted"
        out.reverse()                                    # stable: later lines first on a tie
        out.sort(key=lambda c: c["t"], reverse=True)
        return out

    @staticmethod
    def _apply(found: dict, e: dict) -> None:
        cid, ev = e["id"], e["ev"]
        if ev == "start":
            if not (isinstance(cid, str) and _is_number(e["t"]) and _is_number(e["free_before"])):
                return
            items = [{"key": i["key"], "category": i.get("category"), "label": str(i.get("label")),
                      "path": i.get("path"), "deletes": i.get("deletes") or "", "kind": i.get("kind"),
                      "size": i.get("size"), "upper_bound": bool(i.get("upper_bound")),
                      "status": None, "message": ""} for i in e["items"]]
            found[cid] = {"id": cid, "t": e["t"], "ended": None, "source": e.get("source"),
                          "state": None, "free_before": e["free_before"], "free_after": None,
                          "freed": None, "items": items}
            return
        c = found[cid]
        if ev == "item":
            for i in c["items"]:
                if i["key"] == e["key"]:
                    i["status"], i["message"] = e["status"], str(e.get("message") or "")
        elif ev in ("end", "settle") and _is_number(e["free_after"]):
            if ev == "end":
                c["state"], c["ended"] = "done", e.get("t")
            if c["state"] == "done":
                c["free_after"] = e["free_after"]
                c["freed"] = max(0, c["free_after"] - c["free_before"])

    # -------------------------------------------------------------- scans

    def scans(self) -> list:
        if not self._usable():
            return []
        out = [s for s in _lines(self._path(SCANS))
               if all(_is_number(s.get(k)) for k in ("t", "total", "free"))
               and isinstance(s.get("items"), (list, type(None)))]
        return sorted(out, key=lambda s: s["t"])

    def save_scan(self, snap: dict) -> bool:
        """Keep `snap` as its day's scan and thin out old ones."""
        tmp = None
        try:
            today = local_day(snap["t"])
            with self._locked():
                old = [s for s in self.scans() if local_day(s["t"]) != today]
                before = [s for s in old if s["t"] < snap["t"]]
                kept = []
                for s in old:
                    age = (today - local_day(s["t"])).days
                    if age > TOTAL_DAYS:
                        continue
                    # The last scan before today keeps its items at any age: after months away
                    # it is the only one to compare with.
                    if age > ITEM_DAYS and s is not before[-1]:
                        s = dict(s, items=None)
                    kept.append(s)
                fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=TMP_PREFIX)     # mode 0600
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    for s in sorted(kept + [snap], key=lambda s: s["t"]):
                        f.write(json.dumps(s) + "\n")
                os.replace(tmp, self._path(SCANS))
            return True
        except Exception:
            if tmp is not None:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
            return False

    # -------------------------------------------------------------- clear

    def clear(self) -> tuple:
        """(ok, error). Removes only this module's own files, never the folder."""
        if not os.path.lexists(self.dir):
            return True, ""
        try:
            with self._locked(create=False):
                names = os.listdir(self.dir)
                running = [n for n in names
                           if n.startswith(RUNNING_PREFIX) and n.endswith(RUNNING_SUFFIX)]
                if any(self._is_running(n[len(RUNNING_PREFIX):-len(RUNNING_SUFFIX)]) for n in running):
                    return False, CLEAR_BUSY
                for n in names:
                    if n in (CLEANS, SCANS) or n in running or n.startswith(TMP_PREFIX):
                        os.unlink(self._path(n))
            return True, ""
        except Exception:
            return False, CLEAR_FAILED
