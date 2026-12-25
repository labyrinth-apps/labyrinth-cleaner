"""Developer-tool space the rest of the app doesn't cover. So far: Android emulators and
leftover temp folders.

Every row this module makes has a key prefix listed in TEXTS (cost and restore text) and
RESCAN (the fresh scan the gate runs before deleting). `owns`, `cost`, `restore` and
`rescan` look the prefix up, so a new area adds its prefixes there and nothing else here.

Android emulators (AVDs). `~/.android/avd` stays a protected folder. The one exception is
narrow (`avd_allowed`): the names in AVD_WIPE_NAMES, directly inside a real `<name>.avd`
folder that sits directly in a real `~/.android/avd`. Two rows per emulator, both "Check
first":

- `avdsnap:<name>`: its `snapshots` folder (Quick Boot state), when not empty;
- `avdwipe:<name>`: what Android Studio's Wipe Data removes, as one `rm -rf` of the names
  that exist. The snapshot row is inside it (`covered_by`): ticking both deletes once.

Both are held back while that emulator runs, and when the app can't tell (fail closed):
`ps` fails, or a running emulator's name is not one any folder here answers to.

Leftover temp folders (`tmp:<entry name>`, "Check first"): the top-level entries of
cfg.tmp_root (/private/tmp on the real home) that are the user's own, not a symlink, and
where nothing inside changed for TMP_MIN_AGE. The walk (`tmp_check`) also refuses an entry
holding a socket, a FIFO or another filesystem: something may still use it. When the walk
can't finish (an error, more than TMP_MAX_ENTRIES) the entry isn't offered. The temp root is
the only place outside home the gate accepts (`tmp_allowed`): its direct children only.

NDK versions (`ndk:<version>`, `ndk:ndk-bundle`), Dart and Flutter (`pubcache`, `dartserver`,
`fvm:<version>`) and argos-translate (`argos-models`, `argos-cache`) are in the sections of
those names below. A PinFinder rides on the project walk and reads the NDK and fvm pins the
projects state; `allowed_path` is the gate's list of exactly their targets.

Imports devclean_core at load; the core imports this module only on first use.
"""

import json
import os
import re
import stat
import time
from typing import Optional

import devclean_core as core
from devclean_core import CAUTION, PROTECTED, Item

ANDROID = "Android"
TEMP = "Temp"
FLUTTER = "Flutter"

# What Wipe Data removes from an emulator's folder, by exact name (never a glob). Confirmed
# 2026-12-07 against the sources:
# - Android Studio's Wipe Data (AvdManagerConnection.wipeUserData) deletes every entry of the
#   .avd folder except the ones made when the AVD was created (AvdManager
#   .isFoundationalAvdFile: config.ini, sdcard.img, user-settings.ini, boot.prop,
#   environments, environment.ini). Every name below is such an entry.
# - The emulator makes each again when it is missing: userdata-qemu.img from the system
#   image's userdata.img, an empty cache.img, encryptionkey.img from the system image, the
#   .qcow2 overlays over each of them (also on -wipe-data), and snapshots on the next save.
# `sdcard.img` (Wipe Data keeps it), the .ini files and the folder itself are never in it.
AVD_WIPE_NAMES = ("userdata-qemu.img", "userdata-qemu.img.qcow2", "cache.img", "cache.img.qcow2",
                  "encryptionkey.img", "encryptionkey.img.qcow2", "snapshots")
AVD_SNAPSHOTS = "snapshots"

SNAPSHOT_COST = "The emulator starts from a cold boot next time. Its apps and data stay."
WIPE_COST = ("Like a factory reset: installed apps, logins and files on the emulator are gone. "
             "It stays in Android Studio and boots as a new phone.")
SNAPSHOT_RESTORE = "Nothing to restore: the emulator saves a new snapshot when you close it."
WIPE_RESTORE = "Can't be undone. The emulator sets itself up as a new phone on its next start."
RUNNING_NOTE = "Running: close the emulator first."
RUNNING_UNKNOWN_NOTE = "Couldn't tell whether this emulator is running."
OUTSIDE_NOTE = "Its settings point outside ~/.android/avd, so it isn't offered."
UNEXPECTED_NOTE = "Something in its folder isn't what the emulator makes (a link, or a different type)."
COVERED_MESSAGE = "Included in {label}"
COVER_FAILED_MESSAGE = "Not deleted: {label} didn't go through"

TMP_MIN_AGE = 2 * 86400         # nothing inside changed for this long
TMP_MAX_ENTRIES = 50_000        # a bigger entry isn't walked to the end, so it isn't offered
TMP_SCAN_DEADLINE = 10          # seconds for the whole temp scan; the rest isn't offered
TMP_DEADLINE_WARNING = ("Stopped checking leftover temp folders after 10 seconds; "
                        "some were not checked.")
TMP_COST = "Leftover files from tools and scripts. Something that is still using it may fail."
TMP_RESTORE = "Can't be restored. The tool that made it creates it again if it needs it."

NDK_COST = "A project that needs this NDK downloads it again on its next build."
NDK_RESTORE = "Download it again in Android Studio \u203a SDK Manager, or the next build does."
FVM_COST = "The Flutter SDK has to be installed again before a project that uses it builds."
FVM_GLOBAL_NOTE = "your global Flutter (`fvm global`)"
FVM_GLOBAL_WARNING = "`flutter` on your PATH stops working until you run `fvm global` again."
PUB_COST = "Packages download again on the next `flutter pub get`."
DARTSERVER_COST = "The editor rebuilds it, slower the first time."
ARGOS_MODELS_COST = "Offline translation stops working until the language packages are installed again."
NDK_NEWEST_WARNING = "The newest NDK. It downloads again on the next build that needs it."
FLUTTER_NDK_WARNING = "A Flutter project may use this NDK."


def _download(it: Item) -> str:
    """Cost tag of a row that downloads again: its size, known only after the scan measured it."""
    return f"{core.human(it.size)} DL"


def _fvm_restore(it: Item) -> str:
    return f"Run `fvm install {it.key[len('fvm:'):]}`."


# key prefix -> (cost tag, cost text, restore text). The tag and the restore text may be a
# function of the row (a size, a version); cost() and restore() call it.
TEXTS = {
    "avdsnap:": ("~1 MIN", SNAPSHOT_COST, SNAPSHOT_RESTORE),
    "avdwipe:": ("RESET", WIPE_COST, WIPE_RESTORE),
    "tmp:": ("CHECK", TMP_COST, TMP_RESTORE),
    "ndk:": (_download, NDK_COST, NDK_RESTORE),
    "pubcache": (_download, PUB_COST, "Run `flutter pub get`."),
    "dartserver": ("SLOWER", DARTSERVER_COST, "Rebuilt by the editor."),
    "fvm:": (_download, FVM_COST, _fvm_restore),
    "argos-models": (_download, ARGOS_MODELS_COST,
                     "Install the language packages again in the tool that uses them."),
    "argos-cache": ("NO COST", "Downloaded again when it is needed.", "Downloaded again on demand."),
}


def _prefix(key: str) -> Optional[str]:
    return next((p for p in TEXTS if key.startswith(p)), None)


def owns(it: Item) -> bool:
    """True for every row this module makes."""
    return _prefix(it.key) is not None


def cost(it: Item) -> tuple:
    tag, text, _ = TEXTS[_prefix(it.key)]
    return (tag(it) if callable(tag) else tag), text


def restore(it: Item) -> str:
    text = TEXTS[_prefix(it.key)][2]
    return text(it) if callable(text) else text


# ---------------------------------------------------------------- running emulators

def _is_emulator_program(token: str) -> bool:
    base = os.path.basename(token)
    return base.startswith("qemu-system") or base == "emulator"


def parse_running_avds(text: str) -> set:
    """The emulator names in `ps -o command=` output: `-avd <name>` or `@<name>` after a
    program whose basename starts with `qemu-system` or is `emulator`. The program may sit in
    a folder with a space in its name, so any word may be it: matching too much only holds
    more rows back."""
    names = set()
    for line in text.splitlines():
        words = line.split()
        start = next((i + 1 for i, w in enumerate(words) if _is_emulator_program(w)), None)
        if start is None:
            continue
        args = words[start:]
        for i, a in enumerate(args):
            if a == "-avd" and i + 1 < len(args):
                names.add(args[i + 1])
            elif a.startswith("@") and len(a) > 1:
                names.add(a[1:])
    return names


# ---------------------------------------------------------------- emulators

def _real_dir(path: str) -> bool:
    return os.path.isdir(path) and not os.path.islink(path)


def _avd_root(cfg) -> Optional[str]:
    """~/.android/avd when it and every folder above it are real (no symlink), else None."""
    root = cfg.avd_dir
    return root if os.path.realpath(root) == root and _real_dir(root) else None


def _emulators(root: str) -> tuple:
    """({folder: set of names}, outside names). The folders are the real `<x>.avd` folders
    directly in root; their names are the folder's stem and the stem of every .ini that
    points at it (`-avd` takes the .ini's name). Names whose .ini points anywhere else are
    returned apart: a folder with such a name is not offered."""
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        return {}, set()
    folders = {}
    for n in entries:
        p = os.path.join(root, n)
        if n.endswith(".avd") and n != ".avd" and _real_dir(p):
            folders[p] = {n[:-4]}
    outside = set()
    for n in entries:
        p = os.path.join(root, n)
        if not n.endswith(".ini") or n == ".ini" or not os.path.isfile(p) or os.path.islink(p):
            continue
        name = n[:-4]
        try:
            target = core._read_ini(p).get("path")
        except OSError:
            target = None
        if target and not os.path.isabs(target):
            outside.add(name)
            continue
        folder = os.path.realpath(target) if target else os.path.join(root, name + ".avd")
        if folder in folders:
            folders[folder].add(name)
        elif target:
            outside.add(name)
    return folders, outside


def _wipe_entries(folder: str) -> tuple:
    """(paths, ok): the AVD_WIPE_NAMES that exist in `folder`, sorted, and False when one of
    them is a symlink or not the type the emulator makes (snapshots a folder, the rest files)."""
    paths, ok = [], True
    for n in sorted(AVD_WIPE_NAMES):
        p = os.path.join(folder, n)
        if not os.path.lexists(p):
            continue
        paths.append(p)
        if os.path.islink(p) or not (os.path.isdir(p) if n == AVD_SNAPSHOTS else os.path.isfile(p)):
            ok = False
    return paths, ok


def _not_empty(path: str) -> bool:
    try:
        with os.scandir(path) as it:
            return any(True for _ in it)
    except OSError:
        return False


def _size(path: str) -> Optional[int]:
    return core.du_bytes(path) if os.path.isdir(path) else core._file_bytes(path)


def _hold(it: Item, note: str) -> Item:
    it.tier, it.kind, it.preselect, it.argv, it.note = PROTECTED, "info", False, None, note
    return it


def scan_avds(cfg, env, sizes: bool = True) -> list:
    """Two rows per emulator folder: its snapshots and its wipe data. Sizes are measured
    here (`sizes=False` for the gate's rescan), before a row may become info, so the scan's
    own sizing never measures a whole emulator folder."""
    root = _avd_root(cfg)
    if root is None:
        return []
    folders, outside = _emulators(root)
    if not folders:
        return []
    try:
        running = {n.casefold() for n in env.running_avds()}
        unknown = False
    except Exception:
        running, unknown = set(), True
    # A running name that no folder here answers to (no .ini, or an .ini pointing elsewhere:
    # the emulator may fall back to its path.rel) could be any of them: hold them all.
    mapped = {n.casefold() for names in folders.values() for n in names}
    if running - mapped:
        unknown = True
    outside = {n.casefold() for n in outside}
    items = []
    for folder in sorted(folders):
        name = os.path.basename(folder)[:-4]
        names = {n.casefold() for n in folders[folder]}
        held = (RUNNING_UNKNOWN_NOTE if unknown else RUNNING_NOTE if names & running
                else OUTSIDE_NOTE if names & outside else None)
        measured = {}

        def size_of(p):
            if sizes and p not in measured:
                measured[p] = _size(p)
            return measured.get(p)

        snap = os.path.join(folder, AVD_SNAPSHOTS)
        snap_item = None
        if _real_dir(snap) and _not_empty(snap):
            snap_item = Item(key=f"avdsnap:{name}", category=ANDROID, label=f"{name}: snapshots",
                             tier=CAUTION, path=snap, size=size_of(snap),
                             note="Quick Boot state", meta={"covered_by": f"avdwipe:{name}"})
            items.append(_hold(snap_item, held) if held else snap_item)
        paths, ok = _wipe_entries(folder)
        if not paths:
            continue
        size = None
        if sizes:
            size = sum((size_of(p) or 0) for p in paths if not os.path.islink(p))
        wipe = Item(key=f"avdwipe:{name}", category=ANDROID, label=f"{name}: wipe data",
                    tier=CAUTION, kind="paths", path=folder, argv=["rm", "-rf", "--", *paths],
                    size=size, note="its data, cache and snapshots; the SD card and settings stay")
        note = held or (None if ok else UNEXPECTED_NOTE)
        items.append(_hold(wipe, note) if note else wipe)
    return items


def avd_allowed(real: str, cfg) -> bool:
    """The gate's exception inside the protected ~/.android/avd: one of AVD_WIPE_NAMES,
    directly in a `<name>.avd` folder directly in ~/.android/avd, of the type the emulator
    makes. Nothing on the way may be a symlink (validate_path checks it too); the avd folder
    must be real as well, so a symlinked ~/.android or ~/.android/avd never lets a
    path elsewhere (say ~/Downloads) through. Exact names: a case variant fails closed."""
    root = cfg.avd_dir
    if os.path.realpath(root) != root or os.path.islink(real) or os.path.realpath(real) != real:
        return False
    parent, base = os.path.dirname(real), os.path.basename(real)
    stem = os.path.basename(parent)
    if base not in AVD_WIPE_NAMES or os.path.dirname(parent) != root:
        return False
    if not stem.endswith(".avd") or stem == ".avd" or not _real_dir(parent):
        return False
    return os.path.isdir(real) if base == AVD_SNAPSHOTS else os.path.isfile(real)


# ---------------------------------------------------------------- leftover temp folders

def _tmp_root(cfg) -> Optional[str]:
    """cfg.tmp_root when it is an absolute, real folder (no symlink on the way: its realpath
    is itself) that is neither / nor holds home; else None. Scan and gate both use it."""
    root = cfg.tmp_root
    if not root or not os.path.isabs(root) or os.path.realpath(root) != root:
        return None
    if root == os.sep or core.within_ci(cfg.home, root) or not _real_dir(root):
        return None
    return root


def tmp_check(path: str, root_dev: int, now: float) -> Optional[tuple]:
    """(size, newest mtime) of `path` and everything under it, or None when it may still be
    in use or the walk can't finish: a socket, a FIFO or any other special file, a different
    st_dev than `root_dev` (a mounted disk image), more than TMP_MAX_ENTRIES entries under
    it, an OSError, or an mtime later than `now - TMP_MIN_AGE`. lstat only, never follows a
    symlink (a top-level symlink is refused). Size = the sum of st_blocks * 512, a hard-linked
    file counted once."""
    limit = now - TMP_MIN_AGE
    total, newest, count = 0, 0.0, 0
    linked = set()

    def take(st) -> bool:
        nonlocal total, newest
        mode = st.st_mode
        if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode)):
            return False
        if st.st_dev != root_dev or st.st_mtime > limit:
            return False
        newest = max(newest, st.st_mtime)
        if st.st_nlink > 1 and not stat.S_ISDIR(mode):
            if (st.st_dev, st.st_ino) in linked:
                return True
            linked.add((st.st_dev, st.st_ino))
        total += st.st_blocks * 512
        return True

    try:
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode) or not take(st):
            return None
        stack = [path] if stat.S_ISDIR(st.st_mode) else []
        while stack:
            with os.scandir(stack.pop()) as entries:
                for e in entries:
                    count += 1
                    if count > TMP_MAX_ENTRIES:
                        return None
                    st = e.stat(follow_symlinks=False)
                    if not take(st):
                        return None
                    if stat.S_ISDIR(st.st_mode):
                        stack.append(e.path)
    except OSError:
        return None
    return total, newest


def scan_tmp(cfg, env, now: float, only: Optional[str] = None,
             warnings: Optional[list] = None, clock=None,
             unmeasured: Optional[set] = None) -> list:
    """One "Check first" row per top-level entry of the temp root that is the user's, not a
    symlink, and passes tmp_check. Size and mtime come from that walk (no du afterwards).
    `only`: just the entry with that name (the gate's rescan), still found by listing.
    The whole scan stops after TMP_SCAN_DEADLINE seconds of `clock` (time.monotonic): the
    entries not checked yet aren't offered, and one TMP_DEADLINE_WARNING goes to `warnings`.
    The rescan of one entry has no deadline (it walks that entry only)."""
    root = _tmp_root(cfg)
    if root is None:
        return []
    try:
        root_dev = os.lstat(root).st_dev
        names = sorted(os.listdir(root))
        uid = env.user_uid()
    except Exception:
        return []
    clock = clock or time.monotonic
    start = clock()
    items = []
    for name in names:
        if only is not None and name != only:
            continue
        if only is None and clock() - start > TMP_SCAN_DEADLINE:
            if warnings is not None:
                warnings.append(TMP_DEADLINE_WARNING)
            if unmeasured is not None:
                unmeasured.add(TEMP)
            break
        path = os.path.join(root, name)
        try:
            st = os.lstat(path)
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode) or st.st_uid != uid:
            continue
        found = tmp_check(path, root_dev, now)
        if found is None:
            continue
        size, newest = found
        days = int((now - newest) // 86400)
        items.append(Item(key=f"tmp:{name}", category=TEMP, label=name, tier=CAUTION,
                          path=path, size=size, mtime=newest,
                          note=f"nothing inside changed for {days} days"))
    return items


def tmp_allowed(real: str, cfg) -> bool:
    """The gate's one target outside home: a direct child of the temp root (by realpath, see
    _tmp_root), not a symlink, owned by this user. Never the root itself, nothing deeper."""
    root = _tmp_root(cfg)
    if root is None or os.path.dirname(real) != root or real == root:
        return False
    if os.path.islink(real) or os.path.realpath(real) != real:
        return False
    try:
        return os.lstat(real).st_uid == os.getuid()
    except OSError:
        return False


# ---------------------------------------------------------------- NDK, Dart and Flutter, argos

MAX_READ = 1_000_000                      # bytes read of one project file
NDK_LITERAL_RE = re.compile(r"""ndkVersion\s*=?\s*["']([\d.]+)["']""")
NDK_FLUTTER_RE = re.compile(r"ndkVersion\s*=?\s*flutter\.ndkVersion")
NDK_PROPERTY_RE = re.compile(r"^\s*android\.ndkVersion\s*=\s*([\d.]+)\s*$", re.M)
NDK_ASSIGN_RE = re.compile(r"""\bndkVersion\b(?:\s*:\s*\w+)?\s*=\s*["']([\d.]+)["']""")
NDK_NAME_RE = re.compile(r"^\d[\w.\-]*$")
FVM_VERSION_RE = re.compile(r"^[A-Za-z0-9][\w.\-+@]*$")   # one folder name, never a path
GRADLE_FILES = ("build.gradle", "build.gradle.kts")
ARGOS_MODELS = (".local", "share", "argos-translate", "packages")
ARGOS_CACHE = (".local", "cache", "argos-translate")
PUB_FOLDERS = ("hosted", "git")           # never bin, global_packages or credentials.json


def _read(path: str) -> Optional[str]:
    """The text of a regular file that is not a symlink, else None."""
    try:
        if os.path.islink(path) or not os.path.isfile(path):
            return None
        with open(path, errors="ignore") as f:
            return f.read(MAX_READ)
    except OSError:
        return None


def _real_folder(path: str) -> bool:
    """A folder with no symlink on the way: the only kind the gate accepts."""
    return os.path.realpath(path) == path and os.path.isdir(path)


def _add(table: dict, key: str, label: str) -> None:
    labels = table.setdefault(key, [])
    if label not in labels:
        labels.append(label)


class PinFinder:
    """Reads the NDK and fvm pins of the projects while the project walk runs (`visit` is
    called for every folder, see find_projects). Reads only files the walk lists, plus the
    android/app files of a Flutter project's own folder (the walk may not reach them).

    - ndk_pins: version -> project labels, from a literal `ndkVersion`;
    - flutter_projects: (label, fvm version or None) of projects with `ndkVersion =
      flutter.ndkVersion`; the fvm version is the nearest `.fvmrc` / `.fvm/fvm_config.json`
      in the project's folder or above it, up to the project root;
    - fvm_pins: version -> labels of the projects that pin it."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.ndk_pins = {}
        self.fvm_pins = {}
        self.flutter_projects = []
        self._fvm_dirs = {}           # folder -> the fvm version its own file names
        self._read_files = set()

    @staticmethod
    def _project(root: str, d: str) -> tuple:
        """(label, folder) of the project that holds `d`: android/app and android are the
        project's own subfolders. A project that is the root itself is named by the root."""
        rel = os.path.relpath(d, root)
        parts = [] if rel == "." else rel.split(os.sep)
        if parts[-2:] == ["android", "app"]:
            parts = parts[:-2]
        elif parts[-1:] == ["android"]:
            parts = parts[:-1]
        return (os.sep.join(parts) or os.path.basename(root)), os.path.join(root, *parts)

    def visit(self, root: str, dp: str, dn: list, fn: list) -> None:
        if ".fvmrc" in fn:
            self._fvm(root, dp, os.path.join(dp, ".fvmrc"), "flutter")
        if ".fvm" in dn:
            self._fvm(root, dp, os.path.join(dp, ".fvm", "fvm_config.json"), "flutterSdkVersion")
        for name in fn:
            if name in GRADLE_FILES or name == "gradle.properties":
                self._file(root, dp, os.path.join(dp, name))
        if "pubspec.yaml" in fn and "android" in dn:
            for rel in [("android", "app", n) for n in GRADLE_FILES] + [("android", "gradle.properties")]:
                self._file(root, dp, os.path.join(dp, *rel))

    def _fvm(self, root: str, dp: str, path: str, field: str) -> None:
        text = _read(path)
        try:
            version = json.loads(text)[field] if text else None
        except (ValueError, KeyError, TypeError):
            return
        if isinstance(version, str) and FVM_VERSION_RE.match(version):
            self._fvm_dirs[dp] = version
            _add(self.fvm_pins, version, self._project(root, dp)[0])

    def _file(self, root: str, dp: str, path: str) -> None:
        if path in self._read_files:
            return
        text = _read(path)
        if text is None:
            return
        self._read_files.add(path)
        label, folder = self._project(root, os.path.dirname(path))
        if os.path.basename(path) == "gradle.properties":
            for v in NDK_PROPERTY_RE.findall(text):
                _add(self.ndk_pins, v, label)
            return
        for v in NDK_LITERAL_RE.findall(text):
            _add(self.ndk_pins, v, label)
        if NDK_FLUTTER_RE.search(text) and all(l != label for l, _ in self.flutter_projects):
            version = self._fvm_for(root, folder)
            self.flutter_projects.append((label, version))
            if version:
                _add(self.fvm_pins, version, label)

    def _fvm_for(self, root: str, folder: str) -> Optional[str]:
        d = folder
        while core.is_within(d, root):
            if d in self._fvm_dirs:
                return self._fvm_dirs[d]
            if d == root:
                break
            d = os.path.dirname(d)
        return None


def flutter_ndk(flutter_root: str) -> Optional[str]:
    """The NDK version a Flutter SDK's Gradle plugin picks: the first `ndkVersion = "x.y.z"`
    assignment (Kotlin `val ndkVersion: String = "..."` or Groovy) under
    packages/flutter_tools/gradle/, or None."""
    top = os.path.join(flutter_root, "packages", "flutter_tools", "gradle")
    if not os.path.isdir(top):
        return None
    for dirpath, dirnames, filenames in os.walk(top):
        dirnames.sort()
        for name in sorted(filenames):
            text = _read(os.path.join(dirpath, name))
            m = NDK_ASSIGN_RE.search(text) if text else None
            if m:
                return m.group(1)
    return None


def _flutter_root(cfg, env, fvm: Optional[str]) -> Optional[str]:
    if fvm:
        return os.path.join(cfg.home, "fvm", "versions", fvm)
    try:
        binary = env.find_tool("flutter")
    except Exception:
        return None
    return os.path.dirname(os.path.dirname(os.path.realpath(binary))) if binary else None


def scan_ndk(cfg, env, pins: Optional[PinFinder]) -> list:
    """One "Check first" row per `<sdk>/ndk/<version>` and for `<sdk>/ndk-bundle`. `pins` is
    the project walk's finder; None (the gate's rescan) adds no "used by" and no Flutter
    warning, so a rescan never has more warning than the scan had."""
    sdk = cfg.android_sdk
    ndk_dir = os.path.join(sdk, "ndk")
    names = []
    if _real_folder(ndk_dir):
        try:
            names = [n for n in os.listdir(ndk_dir)
                     if NDK_NAME_RE.match(n) and _real_folder(os.path.join(ndk_dir, n))]
        except OSError:
            names = []
    newest = max(names, key=core.version_key) if names else None
    bundle = os.path.join(sdk, "ndk-bundle")
    if _real_folder(bundle):
        names.append("ndk-bundle")
    if not names:
        return []

    used = {v: set(labels) for v, labels in (pins.ndk_pins if pins else {}).items()}
    unresolved, roots = False, {}
    for label, fvm in (pins.flutter_projects if pins else []):
        if fvm not in roots:
            root = _flutter_root(cfg, env, fvm)
            roots[fvm] = flutter_ndk(root) if root else None
        if roots[fvm]:
            used.setdefault(roots[fvm], set()).add(label)
        else:
            unresolved = True
    items = []
    for name in sorted(names, key=lambda n: (n == "ndk-bundle", core.version_key(n), n)):
        path = bundle if name == "ndk-bundle" else os.path.join(ndk_dir, name)
        projects = sorted(used.get(name, ()))
        warnings = [NDK_NEWEST_WARNING] if name == newest else []
        if projects:
            who, many = core.plural_names(projects)
            warnings.append(f"The {who} project{'s download' if many else ' downloads'} it again "
                            "on the next build.")
        if unresolved:
            warnings.append(FLUTTER_NDK_WARNING)
        note = ("used by " + ", ".join(projects)) if projects else (
            "no project pins it" if pins is not None else "")
        items.append(Item(key=f"ndk:{name}", category=ANDROID, label=f"NDK {name}", tier=CAUTION,
                          path=path, note=note, warning=" ".join(warnings)))
    return items


def scan_dart(cfg, env, pins: Optional[PinFinder]) -> list:
    """The pub package cache (hosted and git only), the Dart analysis cache and each fvm
    Flutter version (the one `fvm global` points at warns that `flutter` stops working)."""
    items = []
    pub = os.path.join(cfg.home, ".pub-cache")
    folders = [os.path.join(pub, n) for n in PUB_FOLDERS if _real_folder(os.path.join(pub, n))]
    if folders:
        items.append(Item(key="pubcache", category=FLUTTER, label="Dart package cache",
                          tier=CAUTION, kind="paths", path=pub, argv=["rm", "-rf", "--", *folders],
                          note="downloaded packages; installed tools and logins stay"))
    driver = os.path.join(cfg.home, ".dartServer", ".analysis-driver")
    if _real_folder(driver) and _not_empty(driver):
        items.append(Item(key="dartserver", category=FLUTTER, label="Dart analysis cache",
                          tier=core.SAFE, path=driver, preselect=True,
                          note="the editor rebuilds it"))
    versions = os.path.join(cfg.home, "fvm", "versions")
    # `fvm global` points ~/fvm/default at one version: read from the filesystem, so the
    # gate's rescan (no pins) warns the same.
    default = os.path.realpath(os.path.join(cfg.home, "fvm", "default"))
    if _real_folder(versions):
        try:
            names = sorted(os.listdir(versions), key=lambda n: (core.version_key(n), n))
        except OSError:
            names = []
        for name in names:
            path = os.path.join(versions, name)
            if not FVM_VERSION_RE.match(name) or not _real_folder(path):
                continue
            projects = sorted((pins.fvm_pins if pins else {}).get(name, ()))
            note = ("used by " + ", ".join(projects)) if projects else (
                "no project pins it" if pins is not None else "")
            warning = ""
            if path == default:
                note = FVM_GLOBAL_NOTE + ("; " + note if projects else "")
                warning = FVM_GLOBAL_WARNING
            items.append(Item(key=f"fvm:{name}", category=FLUTTER, label=f"Flutter {name} (fvm)",
                              tier=CAUTION, path=path, note=note, warning=warning))
    return items


def scan_argos(cfg) -> list:
    """argos-translate's installed language packages (Check first, "AI models") and its
    download cache (preselected, "Cache")."""
    items = []
    models = os.path.join(cfg.home, *ARGOS_MODELS)
    if _real_folder(models) and _not_empty(models):
        newest = 0.0
        try:
            with os.scandir(models) as entries:
                for e in entries:
                    newest = max(newest, e.stat(follow_symlinks=False).st_mtime)
        except OSError:
            pass
        note = ("Last changed " + time.strftime("%Y-%m-%d", time.localtime(newest)) + ".") if newest else ""
        items.append(Item(key="argos-models", category="AI models", label="argos-translate language packages",
                          tier=CAUTION, path=models, note=note))
    cache = os.path.join(cfg.home, *ARGOS_CACHE)
    if _real_folder(cache) and _not_empty(cache):
        items.append(Item(key="argos-cache", category="Cache", label="argos-translate download cache",
                          tier=core.SAFE, path=cache, preselect=True, note="downloaded again on demand"))
    return items


def allowed_path(real: str, cfg) -> bool:
    """The gate's list for these areas, exactly: a folder directly in `<sdk>/ndk` named like
    an NDK version (NDK_NAME_RE), `<sdk>/ndk-bundle`, ~/.pub-cache/hosted and /git,
    ~/.dartServer/.analysis-driver, a folder directly in ~/fvm/versions named like a version
    (FVM_VERSION_RE), and the two argos-translate folders. Never
    ~/.pub-cache itself, bin, global_packages or credentials.json. `real` is the realpath
    (validate_path checked no symlink is on the way)."""
    if os.path.islink(real) or not os.path.isdir(real) or os.path.realpath(real) != real:
        return False
    home, sdk = cfg.home, cfg.android_sdk
    exact = {os.path.join(sdk, "ndk-bundle"), os.path.join(home, ".dartServer", ".analysis-driver"),
             os.path.join(home, *ARGOS_MODELS), os.path.join(home, *ARGOS_CACHE)}
    exact |= {os.path.join(home, ".pub-cache", n) for n in PUB_FOLDERS}
    if real in exact:
        return True
    parent, base = os.path.dirname(real), os.path.basename(real)
    if parent == os.path.join(sdk, "ndk"):
        return bool(NDK_NAME_RE.match(base))
    if parent == os.path.join(home, "fvm", "versions"):
        return bool(FVM_VERSION_RE.match(base))
    return False


def validate_fresh(it: Item, fresh: Item) -> None:
    """A temp row whose newest mtime or size changed since the scan isn't the one the user
    saw. Raises UnsafeTarget(SITUATION_CHANGED)."""
    if fresh.mtime != it.mtime or fresh.size != it.size:
        raise core.UnsafeTarget(core.SITUATION_CHANGED)


# ---------------------------------------------------------------- shared

# key prefix -> fresh rows for the gate (rescan_item picks the row with the key).
RESCAN = {
    "avdsnap:": lambda key, cfg, env, now: scan_avds(cfg, env, sizes=False),
    "avdwipe:": lambda key, cfg, env, now: scan_avds(cfg, env, sizes=False),
    # The entry named in the key, found by listing the temp root (no path built from it).
    "tmp:": lambda key, cfg, env, now: scan_tmp(cfg, env, now, only=key[len("tmp:"):]),
    # Rescans have no project walk: pins=None, so they add no note and no warning.
    "ndk:": lambda key, cfg, env, now: scan_ndk(cfg, env, None),
    "pubcache": lambda key, cfg, env, now: scan_dart(cfg, env, None),
    "dartserver": lambda key, cfg, env, now: scan_dart(cfg, env, None),
    "fvm:": lambda key, cfg, env, now: scan_dart(cfg, env, None),
    "argos-models": lambda key, cfg, env, now: scan_argos(cfg),
    "argos-cache": lambda key, cfg, env, now: scan_argos(cfg),
}


def rescan(key: str, cfg, env, now) -> list:
    """The rows the scanner behind `key` makes now. Never builds a path from the key."""
    p = next((p for p in RESCAN if key.startswith(p)), None)
    return RESCAN[p](key, cfg, env, now) if p else []


def covered_keys(items: list) -> set:
    """Keys of the items whose `covered_by` row is among `items` too: deleting that row
    deletes them, so they run no command of their own."""
    keys = {i.key for i in items}
    return {i.key for i in items if i.meta.get("covered_by") in keys}


def covered_outcome(cover: Item, ok: bool) -> tuple:
    """(ok, message) for a row whose covering row `cover` ran with result `ok`."""
    if ok:
        return True, COVERED_MESSAGE.format(label=cover.label)
    return False, COVER_FAILED_MESSAGE.format(label=cover.label)
