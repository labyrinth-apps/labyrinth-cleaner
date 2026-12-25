"""What grew since an earlier scan: turns a scan into a small snapshot and compares two.

Spec: docs/superpowers/specs/2026-12-25-history-and-growth-design.md. Pure functions, except
`fingerprint`, which reads this app's own scanner files. A row here says "this grew", so
anything that can look bigger without using more disk is left to "Everything else".
"""

from __future__ import annotations

import functools
import glob
import hashlib
import os

import devclean_core as core
from devclean_history import VERSION, _is_number, local_day

MIN_GROWTH = 500_000_000
MAX_ROWS = 5
BASELINE_DAYS = 7
SAME_SIZE = 0.1                     # a gone item this close to a new one: renamed or replaced
SAME_DISK = 0.01                    # another total size means another disk

# Compared by their disk-map segment: single apps and packages come and go in the list.
# Ollama's models share files: one row can jump when a copy of it goes. Its total isn't a block
# of the map, so it leads to the block its rows are in.
SEGMENT_TOTALS = {"apps": ("Applications", "Applications", "apps"),
                  "homebrew": ("Homebrew", "Homebrew", "homebrew"),
                  "ollama": ("Ollama", "Ollama models", "models")}
# Downloads has its own total row; the Trash grows when this app moves files there.
SKIP_CATEGORIES = frozenset({"Downloads", "Applications", "Homebrew", "Trash"})
# Docker says what is reclaimable, which rises when a container stops. Simulators become
# unavailable when their runtime is deleted.
SKIP_KEYS = frozenset({"docker:images", "docker:containers", "simctl-unavailable"})
# Listed only once they are old enough, so a first appearance isn't growth.
AGED_CATEGORIES = frozenset({"Logs", "Temp"})
# Not part of what decides which items a scan finds.
NOT_SCANNER = frozenset({"devclean_ui.py", "devclean_report.py", "devclean_menubar.py",
                         "devclean_history.py", "devclean_growth.py"})


@functools.lru_cache(maxsize=None)
def fingerprint() -> str:
    """Changes whenever the scanner's code does: an update may list things it didn't before."""
    h = hashlib.sha256()
    here = os.path.dirname(os.path.abspath(__file__))
    for path in sorted(glob.glob(os.path.join(glob.escape(here), "devclean_*.py"))):
        name = os.path.basename(path)
        if name not in NOT_SCANNER:
            with open(path, "rb") as f:
                data = f.read()
            h.update(f"{name}:{len(data)}:".encode() + data)
    return h.hexdigest()[:16]


def snapshot(res: core.ScanResult, cfg: core.Config, segments: list, now: float) -> dict:
    keys = {i.key for i in res.items}
    items, unmeasured = [], set(res.unmeasured)
    for i in res.items:
        if i.size is None or i.meta.get("upper_bound") or i.meta.get("covered_by") in keys:
            unmeasured.add(i.key)       # or it would look new once it has a size
        else:
            items.append({"k": i.key, "c": i.category, "l": i.label, "s": i.size, "p": i.path})
    return {"v": VERSION, "t": now, "fp": fingerprint(), "total": res.total_bytes,
            "free": res.free_bytes, "segments": {**{s["id"]: s["bytes"] for s in segments}, "ollama": res.ollama_bytes},
            "roots": list(cfg.project_roots), "unmeasured": sorted(unmeasured), "items": items}


def _baseline(current: dict, scans: list, now: float):
    today = local_day(now)
    found = [(age, s) for s in scans
             if s.get("items") is not None and (age := (today - local_day(s["t"])).days) >= 1
             and abs(s["total"] - current["total"]) <= SAME_DISK * current["total"]]
    if not found:
        return None
    week = [f for f in found if f[0] >= BASELINE_DAYS]
    return (min(week, key=lambda f: now - f[1]["t"]) if week
            else max(found, key=lambda f: now - f[1]["t"]))[1]


def _by_key(snap: dict) -> dict:
    return {i["k"]: i for i in snap["items"]
            if isinstance(i, dict) and isinstance(i.get("k"), str) and _is_number(i.get("s"))}


def _in_new_folder(path, current: dict, old: dict) -> bool:
    """True when `path` is in a project folder the older scan didn't look at."""
    def inside(snap):
        return any(core.is_within(path, r) for r in snap.get("roots") or [])
    return bool(path) and inside(current) and not inside(old)


def compare(current: dict, scans: list, cleans: list, now: float) -> dict:
    old = _baseline(current, scans, now)
    if old is None:
        return {"state": "waiting"}
    unmeasured = set(current.get("unmeasured") or []) | set(old.get("unmeasured") or [])
    prefixes = tuple(u for u in unmeasured if u.endswith(":"))
    same_scanner = current.get("fp") == old.get("fp")
    before, rows = _by_key(old), []

    def add(key, label, delta, new=False):
        if delta >= MIN_GROWTH:
            rows.append({"key": key, "label": label, "delta": delta, "new": new})

    now_items = _by_key(current)
    gone = [i for k, i in before.items() if k not in now_items]

    def moved_from(i):
        """Takes the closest item that disappeared, of the same category and about this size: a
        renamed project or a replaced version didn't fill the disk."""
        near = [g for g in gone if g.get("c") == i.get("c")
                and abs(g["s"] - i["s"]) <= SAME_SIZE * i["s"]]
        if not near:
            return None
        best = min(near, key=lambda g: abs(g["s"] - i["s"]))
        gone.remove(best)
        return best

    # Closest pairs first would need a matching; smallest first keeps it simple and stable.
    for key, i in sorted(now_items.items(), key=lambda kv: (kv[1]["s"], kv[0])):
        cat = i.get("c")
        if (cat in SKIP_CATEGORIES or key in SKIP_KEYS or cat in unmeasured or key in unmeasured
                or key.startswith(("ollama:", *prefixes))):
            continue
        if key in before:
            add(key, i.get("l"), i["s"] - before[key]["s"])
        elif (same_scanner and cat not in AGED_CATEGORIES
              and not _in_new_folder(i.get("p"), current, old)):
            old_item = moved_from(i) if i["s"] >= MIN_GROWTH else None
            if old_item is None:
                add(key, i.get("l"), i["s"], new=True)
            else:
                add(key, i.get("l"), i["s"] - old_item["s"])
    for seg, (category, label, block) in SEGMENT_TOTALS.items():
        a, b = (s.get("segments", {}).get(seg) for s in (old, current))
        if category not in unmeasured and _is_number(a) and _is_number(b):
            add("segment:" + block, label, b - a)

    rows.sort(key=lambda r: (-r["delta"], r["key"]))
    rows = rows[:MAX_ROWS]
    used = (current["total"] - current["free"]) - (old["total"] - old["free"])
    return {"state": "ok", "since": old["t"], "free_delta": current["free"] - old["free"],
            "freed": sum(c["freed"] or 0 for c in cleans if c["state"] == "done" and c["t"] > old["t"]),
            "rows": rows, "other": used - sum(r["delta"] for r in rows)}
