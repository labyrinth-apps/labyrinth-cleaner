"""Turns a devclean ScanResult into what the web UI shows: rows, groups, disk map, headline.

Pure functions over core data, except `measure_extras`, which runs `du`.
"""

from __future__ import annotations

import os
import re
import time
from concurrent.futures import ThreadPoolExecutor

import devclean_core as core

GROUP_OF = {core.SAFE: "safe", core.OPTIN: "time", core.CAUTION: "check", core.REVIEW: "review",
            core.PROTECTED: "kept"}
GROUP_ORDER = {"safe": 0, "time": 1, "check": 2, "review": 3, "apps": 3.5, "brew": 3.6, "kept": 4}

SEGMENTS = [
    ("sim", "Simulators"),
    ("android", "Android"),
    ("xcode", "Xcode"),
    ("web", "node_modules"),
    ("caches", "Caches & builds"),
    ("appcache", "App caches"),
    ("browsers", "Browsers"),
    ("models", "AI models"),
    ("docker", "Docker"),
    ("downloads", "Downloads (reviewable)"),
    ("trash", "Trash"),
    ("apps", "Applications"),
    ("homebrew", "Homebrew"),
    ("other", "System, apps & other files"),
    ("free", "Free"),
]
MEASURED = ("sim", "android", "xcode", "web", "caches", "appcache", "browsers", "models", "docker", "downloads", "trash", "apps", "homebrew")
# Segments sized from their scan items (Android is sized from extras only).
ITEM_SIZED = ("sim", "xcode", "web", "caches", "appcache", "browsers", "models", "docker", "downloads", "trash")
SMALL_BYTES = 20 * 1024 * 1024
ARTIFACT_ORDER = {name: i for i, name in enumerate(core.FLUTTER_ARTIFACTS + core.WEB_ARTIFACTS)}


def _artifact_index(it: core.Item) -> int:
    return ARTIFACT_ORDER.get(os.path.basename(it.path or ""), len(ARTIFACT_ORDER))


def segment_of(it: core.Item) -> str:
    if it.category == "AI models":
        return "models"
    if it.category == "Applications":
        return "apps"
    if it.category == "Homebrew":
        return "homebrew"
    if it.category == "Simulator" or it.kind == "simdevice":
        return "sim"
    if it.category == "Android":          # emulators and NDK
        return "android"
    if it.category == "Temp":             # /private/tmp is outside home: the unmeasured rest
        return "other"
    if it.category in ("CocoaPods", "Python"):
        return "caches"
    if it.key == "derived-data" or it.key.startswith("archive:") or it.category == "DeviceSupport":
        return "xcode"
    if it.category == "Web":
        return "web"
    if it.category == "App cache":
        return "appcache"
    if it.category == "Browser":
        return "browsers"
    if it.category == "Docker":
        return "docker"
    if it.category == "Downloads":
        return "downloads"
    if it.kind == "empty-trash":
        return "trash"
    # The whole ~/Downloads info row and iOS backups are personal files, not caches.
    if it.key == "downloads" or it.category == "iOS backups":
        return "other"
    return "caches"           # fixed caches, Gradle, Flutter builds, logs


def _tilde(path, home: str) -> str:
    if not path:
        return ""
    if path == home:
        return "~"
    if path.startswith(home + os.sep):
        return "~" + path[len(home):]
    return path


def _cost_rank(tag: str) -> int:
    """NO COST < ~1 MIN < ~2 MIN < ... < downloads."""
    if tag.endswith(" DL"):
        return 1000
    m = re.match(r"~(\d+) MIN", tag)
    return int(m.group(1)) if m else 0


def _row(rid, group, members, label, path):
    sizes = [m.size for m in members if m.size is not None]
    mtimes = [m.mtime for m in members if m.mtime is not None]
    # The row shows its most expensive member's cost; ties go to node_modules/build.
    lead = min(members, key=lambda m: (-_cost_rank(m.cost_tag), _artifact_index(m)))
    stale_days = max((m.stale_days for m in members if m.stale_days is not None), default=None)
    offer = all(m.offerable for m in members)
    warnings = list(dict.fromkeys(m.warning for m in members if m.warning))
    return {
        "id": rid,
        "group": group,
        "segment": segment_of(lead),
        "category": lead.category,
        "label": label,
        "path": path,
        "keys": [m.key for m in members] if offer else [],
        "size": sum(sizes) if sizes else None,
        "mtime": max(mtimes) if mtimes else None,
        "version": lead.meta.get("version") if lead.category in ("Applications", "Homebrew", "Browser") else None,
        "upper_bound": bool(lead.meta.get("upper_bound")),
        # Another row that deletes this one too (an emulator's wipe data covers its snapshots).
        "covered_by": lead.meta.get("covered_by"),
        # Bytes this one uses together with others (Ollama copies): removing it alone keeps them.
        "shared": lead.meta.get("shared", 0),
        "cost_tag": lead.cost_tag,
        "cost": lead.cost,
        "stale": core.stale_label(stale_days) if group == "time" else None,
        "warning": " ".join(warnings),
        "deletes": lead.deletes,
        "restore": lead.restore,
        "kind": lead.kind,
        "preselect": False,          # the page never ticks anything for the user
        "members": [{"key": m.key, "label": m.label, "size": m.size, "deletes": m.deletes,
                     "upper_bound": bool(m.meta.get("upper_bound")),
                     "covered_by": m.meta.get("covered_by")}
                    for m in members],
    }


def _project_name(project: str) -> str:
    """The project's folder name; for an `ios` or `android` folder (Pods, a project .gradle)
    the folder above it, the app it belongs to."""
    parts = project.split(os.sep)
    if len(parts) > 1 and parts[-1] in ("ios", "android"):
        return parts[-2]
    return parts[-1]


def build_rows(items: list, home: str) -> list:
    rows, projects = [], {}
    for it in items:
        if it.category == "Applications":
            group = "apps"
        elif it.key.startswith("brew:pkg:") or it.key == "brew:other-account":
            group = "brew"
        else:
            group = GROUP_OF[it.tier]
        if it.project and it.meta.get("project_dir"):
            projects.setdefault((group, it.meta["project_dir"]), []).append(it)
        else:
            rows.append(_row(it.key, group, [it], it.label, _tilde(it.path, home)))
    # One row per project folder and group: two roots can each hold a project named "app".
    for (group, project_dir), members in projects.items():
        members.sort(key=_artifact_index)
        names = " + ".join(os.path.basename(m.path) for m in members)
        label = f"{_project_name(members[0].project)} · {names}"
        rid = f"{group}:{os.path.relpath(project_dir, home)}"
        rows.append(_row(rid, group, members, label, _tilde(project_dir, home)))
    rows.sort(key=lambda r: (GROUP_ORDER[r["group"]], -(r["size"] or 0), r["label"]))
    _sort_brew_families(rows)
    return rows


def _sort_brew_families(rows: list) -> None:
    """Versions of one tool sit next to each other (ffmpeg, ffmpeg@6, ffmpeg@8): families by
    their largest row, then base name, then newest version first. In place; brew rows are
    contiguous after the group sort."""
    brew = [r for r in rows if r["group"] == "brew"]
    if not brew:
        return

    def base(r):
        return r["label"].split("@")[0]
    largest = {}
    for r in brew:
        largest[base(r)] = max(largest.get(base(r), 0), r["size"] or 0)
    brew.sort(key=lambda r: core.version_key(r["version"] or ""), reverse=True)
    brew.sort(key=lambda r: (-largest[base(r)], base(r)))
    start = rows.index(next(r for r in rows if r["group"] == "brew"))
    rows[start:start + len(brew)] = brew


def measure_extras(cfg: core.Config, measure=core.du_bytes) -> dict:
    paths = {
        "sim_devices": cfg.sim_devices_dir,
        "android_sdk": cfg.android_sdk,
        "android_avd": cfg.avd_dir,
    }

    def one(p):
        return (measure(p) or 0) if os.path.isdir(p) else 0

    with ThreadPoolExecutor(max_workers=4) as ex:
        sizes = list(ex.map(one, paths.values()))
    return dict(zip(paths, sizes))


def disk_map(res: core.ScanResult, extras: dict) -> list:
    size = dict.fromkeys(MEASURED, 0)
    reclaim = {sid: 0 for sid, _ in SEGMENTS}
    covered = core.covered_keys(res.offerable)
    for it in res.items:
        seg = segment_of(it)
        # "Other" holds personal files that are never offered as a total (Downloads, iOS
        # backups); only the temp root, outside home, adds its reclaim there.
        if it.offerable and it.key not in covered and (seg != "other" or it.category == "Temp"):
            reclaim[seg] += core.counted_size(it)
        # Simulator data folders are measured whole in extras["sim_devices"].
        # Docker has no separate total: its segment is the sum of its items.
        if (seg in ITEM_SIZED and it.kind != "simctl-unavailable"
                and not it.key.startswith(("simdevice:", "ollama:"))):
            size[seg] += it.size or 0
    size["models"] += res.ollama_bytes       # each stored file once: its rows leave out shared ones
    size["apps"] = res.app_bytes
    size["homebrew"] = res.homebrew_bytes
    size["sim"] += extras.get("sim_devices", 0)
    size["android"] = extras.get("android_sdk", 0) + extras.get("android_avd", 0)
    used = res.total_bytes - res.free_bytes
    size["other"] = max(0, used - sum(size[s] for s in MEASURED))
    size["free"] = res.free_bytes
    reclaim["free"] = 0
    return [{"id": sid, "label": label, "bytes": size[sid], "reclaimable": reclaim[sid]}
            for sid, label in SEGMENTS]


def auto_project_folders(cfg: core.Config) -> list:
    """The default project folders (~/Developer, ~/Projects, ...) that pass the project-root
    check, spelled as Config stores them."""
    found = []
    for d in core.DEFAULT_PROJECT_DIRS:
        try:
            r = core.check_project_root(cfg.home, cfg.p(d))
        except ValueError:
            continue
        if r.casefold() not in {f.casefold() for f in found}:
            found.append(r)
    return found


def scan_payload(res: core.ScanResult, cfg: core.Config, scan_id: str, duration_s: float,
                 extras: dict) -> dict:
    return {
        "scan_id": scan_id,
        "scanned_at": time.time(),
        "duration_s": duration_s,
        "home": cfg.home,
        "disk": {"total": res.total_bytes, "free": res.free_bytes,
                 "used": res.total_bytes - res.free_bytes},
        # Trash moves (review tier) free nothing until the Trash is emptied, so the
        # headline leaves them out; "with no cost" counts only NO COST safe items.
        "headline": {
            "reclaimable": core.counted_total(
                [i for i in res.offerable
                 if i.tier != core.REVIEW and not i.key.startswith("brew:pkg:")]),
            "no_cost": core.counted_total(
                [i for i in res.offerable if i.tier == core.SAFE and i.cost_tag == "NO COST"]),
        },
        "segments": disk_map(res, extras),
        "rows": build_rows(res.items, cfg.home),
        "warnings": list(res.warnings),
        "xcode_running": res.xcode_running,
        "small_bytes": SMALL_BYTES,
        "project_folders": list(cfg.project_roots),
        "auto_project_folders": auto_project_folders(cfg),
        "trash_helper": core.trash_helper() is not None,
    }
