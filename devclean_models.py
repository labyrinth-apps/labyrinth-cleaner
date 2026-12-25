"""Forgotten AI models: Hugging Face cache entries and large model files.

Two kinds of row, each its own row in the "AI models" group, never preselected:

- a Hugging Face cache entry (`models--<org>--<name>`, `datasets--…`, `spaces--…` with a
  `snapshots` or `blobs` folder) found in a project folder or in ~/.cache/huggingface/hub.
  It is re-downloadable, so it is deleted whole (rm -rf), at "Check first";
- a model file (the extensions in MODEL_EXTS, never `.bin`) larger than 500 MB found in a
  project folder outside any entry. It may have been downloaded by hand, so it only ever
  moves to the Trash.

The project folders are not walked a second time: `Finder.visit` rides on the project walk
(`core.find_projects`), which already prunes build folders and symlinks. Nothing is found
through a symlink, nothing inside ~/.cache or ~/.Trash comes from a project root, and one
shared `seen` set of realpaths keeps any model from being listed twice. The Hugging Face
login (~/.cache/huggingface/token and the rest outside `hub`) is never touched here.

Imports devclean_core at load; the core imports this module only on first use.
"""

import os
import re
import stat
import time
from typing import Optional

import devclean_core as core
from devclean_core import CAUTION, REVIEW, Item

CATEGORY = "AI models"
MODEL_EXTS = (".safetensors", ".gguf", ".ggml", ".ckpt", ".pt", ".pth", ".onnx", ".mlmodel")
MODEL_FILE_MIN_SIZE = core.LARGE_MIN_SIZE   # strictly larger than this
HF_MIN_SIZE = 10 * 1024 ** 2                # entries smaller than this (tokenizers) aren't listed
HF_ENTRY_RE = re.compile(r"^(models|datasets|spaces)--.+")
HF_CACHE_WHERE = "Hugging Face cache"
HF_LABEL_PREFIX = {"models": "", "datasets": "dataset ", "spaces": "space "}


def _real_dir(path: str) -> bool:
    return os.path.isdir(path) and not os.path.islink(path)


def _skip_dirs(cfg) -> list:
    """~/.cache, ~/.Trash and LM Studio's models have their own rows: nothing in them comes from
    a project root."""
    return [os.path.realpath(cfg.p(d)) for d in (".cache", ".Trash", ".lmstudio/models")]


def _where(root: str, dirpath: str) -> str:
    """The project folder a finding sits in: the first level under the root ("" at the root)."""
    rel = os.path.relpath(dirpath, root)
    return "" if rel == os.curdir else rel.split(os.sep)[0]


def _directly_in_root(cfg, path: str) -> bool:
    """`path` sits directly in a usable project root (any of them, ignoring case). A Hugging
    Face entry there is never listed nor deletable: with nested roots (~/Projects and
    ~/Projects/art) an entry directly in `art` is out for both, wherever the roots are."""
    parent = os.path.dirname(path).casefold()
    return any(parent == r.casefold() for r in cfg.project_roots
               if core.root_problem(cfg.home, r) is None)


def _hub(cfg) -> Optional[str]:
    """~/.cache/huggingface/hub, or None when it or a folder on the way is missing or a
    symlink."""
    cache = cfg.p(".cache")
    hf = os.path.join(cache, "huggingface")
    hub = os.path.join(hf, "hub")
    return hub if all(_real_dir(p) for p in (cache, hf, hub)) else None


def is_hf_entry(path: str) -> bool:
    """A real Hugging Face cache entry: the name, a real folder, and a real `snapshots` or
    `blobs` folder inside (a folder that merely has the name is not one)."""
    if not HF_ENTRY_RE.match(os.path.basename(path)) or not _real_dir(path):
        return False
    return any(_real_dir(os.path.join(path, child)) for child in ("snapshots", "blobs"))


def hf_label(name: str) -> str:
    """`models--a--b` -> `a/b`; datasets and spaces say so."""
    kind, _, rest = name.partition("--")
    return HF_LABEL_PREFIX.get(kind, "") + rest.replace("--", "/")


def _age(newest: float, lu: Optional[float]) -> tuple:
    """(used, age_from): a last-used date counts only when newer than the files."""
    used = max(lu or 0, newest)
    return used, ("used" if lu and lu > newest else "downloaded")


def _blob_age(env, path: str) -> tuple:
    """(newest mtime, last used) from the regular files directly in `blobs`, with one
    last-used lookup on the largest; the entry folder's own mtime when there are none."""
    newest, largest, largest_size = None, None, -1
    blobs = os.path.join(path, "blobs")
    if _real_dir(blobs):
        try:
            entries = list(os.scandir(blobs))
        except OSError:
            entries = []
        for e in entries:
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            newest = st.st_mtime if newest is None else max(newest, st.st_mtime)
            if st.st_size > largest_size:
                largest, largest_size = e.path, st.st_size
    if newest is None:
        return core.mtime_of(path) or 0, None
    return newest, env.last_used(largest)


def hf_item(cfg, env, path: str, where: str) -> Optional[Item]:
    """The row for one Hugging Face entry, or None when it isn't one or is below the floor."""
    if not is_hf_entry(path):
        return None
    size = core.du_bytes(path)
    if size is None or size < HF_MIN_SIZE:
        return None
    used, age_from = _age(*_blob_age(env, path))
    return Item(key="hfmodel:" + os.path.relpath(path, cfg.home), category=CATEGORY,
                label=hf_label(os.path.basename(path)), tier=CAUTION, kind="path", path=path,
                size=size, mtime=used, note=where, meta={"age_from": age_from})


def file_item(cfg, env, path: str, root: str, where: str) -> Optional[Item]:
    """The row for one loose model file, or None unless it is a regular, local file with a
    model extension, larger than MODEL_FILE_MIN_SIZE."""
    if not os.path.basename(path).casefold().endswith(MODEL_EXTS):
        return None
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode) or core.is_dataless(st) or st.st_size <= MODEL_FILE_MIN_SIZE:
        return None
    used, age_from = _age(st.st_mtime, env.last_used(path))
    return Item(key="modelfile:" + os.path.relpath(path, cfg.home), category=CATEGORY,
                label=os.path.relpath(path, root), tier=REVIEW, kind="trash", path=path,
                size=st.st_size, mtime=used, note=where,
                meta={"age_from": age_from, "st_ino": st.st_ino, "st_size": st.st_size,
                      "st_mtime": st.st_mtime})


class Finder:
    """Collects model rows from the project walk. Pass `visit` to core.scan_projects."""

    def __init__(self, cfg, env, seen: Optional[set] = None):
        self.cfg, self.env = cfg, env
        self.items: list = []
        self.seen: set = seen if seen is not None else set()
        # They have their own rows; a project root that contains them never lists them.
        self._skip = _skip_dirs(cfg)

    def _add(self, path: str, make) -> None:
        real = os.path.realpath(path)
        if real in self.seen:
            return
        it = make()
        if it is not None:
            self.seen.add(real)
            self.items.append(it)

    def visit(self, root: str, dirpath: str, dirnames: list, filenames: list) -> None:
        # Project roots are canonical and the walk drops symlinked folders, so dirpath is real.
        skipped = any(core.within_ci(dirpath, s) for s in self._skip)
        where = _where(root, dirpath)
        for name in list(dirnames):
            if not HF_ENTRY_RE.match(name):
                continue
            path = os.path.join(dirpath, name)
            if not is_hf_entry(path):
                continue
            dirnames.remove(name)   # an entry is final: never walked into
            # Never one directly in a project root, this walk's or any other's (nested roots).
            if not skipped and not _directly_in_root(self.cfg, path):
                self._add(path, lambda: hf_item(self.cfg, self.env, path, where))
        if skipped:
            return
        for name in filenames:
            if name.casefold().endswith(MODEL_EXTS):
                path = os.path.join(dirpath, name)
                self._add(path, lambda: file_item(self.cfg, self.env, path, root, where))


def scan_cache_hub(cfg, env, seen: set) -> list:
    """One row per entry of ~/.cache/huggingface/hub; nothing when any folder on the way
    there is a symlink or missing."""
    hub = _hub(cfg)
    if hub is None:
        return []
    try:
        names = sorted(os.listdir(hub))
    except OSError:
        return []
    items = []
    for name in names:
        if not HF_ENTRY_RE.match(name):
            continue
        path = os.path.join(hub, name)
        real = os.path.realpath(path)
        if real in seen:
            continue
        it = hf_item(cfg, env, path, HF_CACHE_WHERE)
        if it is not None:
            seen.add(real)
            items.append(it)
    return items


def scan_models(cfg, env, warnings: Optional[list] = None) -> list:
    """A full models scan on its own: the project walk, then ~/.cache/huggingface/hub."""
    finder = Finder(cfg, env)
    core.scan_projects(cfg, warnings, visit=finder.visit)
    return finder.items + scan_cache_hub(cfg, env, finder.seen)


# ---------------------------------------------------------------- cost and restore text

HF_COST = "Downloaded again the next time something uses it, which can take a long time."
HF_RESTORE = "Downloaded again the next time something uses it."
FILE_COST = "Moved to the Trash. You can Put Back."


def age_sentence(it: Item) -> str:
    """"Last used YYYY-MM-DD." or "Downloaded YYYY-MM-DD." (local time); "" without a date."""
    if not it.mtime or it.meta.get("age_from") not in ("used", "downloaded"):
        return ""
    when = time.strftime("%Y-%m-%d", time.localtime(it.mtime))
    return ("Last used " if it.meta["age_from"] == "used" else "Downloaded ") + when + "."


def cost(it: Item) -> tuple:
    """(tag, text) for an offered model row."""
    if it.kind == "trash":
        return "TRASH", f"{FILE_COST} {age_sentence(it)}".strip()
    return f"{core.human(it.size)} DL", f"{HF_COST} {age_sentence(it)}".strip()


def restore(it: Item) -> str:
    return core.DOWNLOAD_RESTORE if it.kind == "trash" else HF_RESTORE


# ---------------------------------------------------------------- gate and rescan
#
# The delete check never walks: it re-checks one path, and its chain of parents up to a
# project root, against the same limits as the walk (core.find_projects + Finder.visit).

def _spelled_on_disk(path: str) -> bool:
    """The last name of `path` is listed in its folder exactly as written. On the
    case-insensitive data volume Node_Modules opens node_modules, which the walk prunes."""
    try:
        return os.path.basename(path) in os.listdir(os.path.dirname(path))
    except OSError:
        return False


def project_chain(cfg, path: str) -> Optional[tuple]:
    """(root, where) when the project walk reaches `path`, else None.

    Its parent is inside a usable project root (equal to the root only for a regular
    file), at most core.MAX_PROJECT_DEPTH folders below it; no folder from the root down
    to the parent is pruned (core.PRUNE_DIRS), a symlink, a Hugging Face entry or spelled
    other than on disk; `path` itself is no symlink; and it isn't inside ~/.cache or
    ~/.Trash. With overlapping roots the first root that reaches it wins, as in the scan."""
    if not path or not os.path.isabs(path) or os.path.normpath(path) != path:
        return None
    if any(core.within_ci(path, s) for s in _skip_dirs(cfg)) or os.path.islink(path):
        return None
    parent = os.path.dirname(path)
    for root in cfg.project_roots:
        if core.root_problem(cfg.home, root) is not None or not core.is_within(parent, root):
            continue
        if os.path.islink(root) or os.path.realpath(root) != root:
            continue
        if parent == root:
            try:
                regular = stat.S_ISREG(os.lstat(path).st_mode)
            except OSError:
                regular = False
            if regular:
                return root, ""
            continue
        parts = os.path.relpath(parent, root).split(os.sep)
        if len(parts) > core.MAX_PROJECT_DEPTH or any(p in core.PRUNE_DIRS for p in parts):
            continue
        chain = [os.path.join(root, *parts[:i + 1]) for i in range(len(parts))]
        if any(os.path.islink(d) or not os.path.isdir(d) or is_hf_entry(d)
               or not _spelled_on_disk(d) for d in chain):
            continue
        return root, _where(root, parent)
    return None


def _in_hub(cfg, path: str) -> bool:
    """`path` is directly in a real ~/.cache/huggingface/hub (no symlink on the way)."""
    hub = _hub(cfg)
    return hub is not None and os.path.dirname(path) == os.path.realpath(hub)


def allowed_path(real: str, cfg) -> bool:
    """validate_path's rule for a Hugging Face entry (`real` is already resolved, inside
    home, and outside the protected paths): a real entry directly in ~/.cache/huggingface/hub,
    or one the project walk reaches, never directly in any project root."""
    if not is_hf_entry(real):
        return False
    if _in_hub(cfg, real):
        return True
    return project_chain(cfg, real) is not None and not _directly_in_root(cfg, real)


def rescan(key: str, cfg, env) -> list:
    """The delete check's fresh look at the one `hfmodel:` or `modelfile:` key: the path is
    vetted (hub or project chain) before anything is measured."""
    prefix, _, rel = key.partition(":")
    path = os.path.join(cfg.home, rel)
    if (not rel or os.path.normpath(path) != path or not core.is_within(path, cfg.home)
            or path == cfg.home):
        return []
    it = None
    if prefix == "hfmodel":
        if _in_hub(cfg, path):
            it = hf_item(cfg, env, path, HF_CACHE_WHERE)
        else:
            chain = project_chain(cfg, path)
            if chain is not None and not _directly_in_root(cfg, path):
                it = hf_item(cfg, env, path, chain[1])
    elif prefix == "modelfile":
        chain = project_chain(cfg, path)
        if chain is not None:
            it = file_item(cfg, env, path, *chain)
    return [it] if it is not None and it.key == key else []


def validate_file(it: Item, cfg) -> None:
    """validate_trash's rule for a loose model file. Raises core.UnsafeTarget unless it is
    still a regular, local (not cloud-only) file named by its key, with a model extension,
    larger than MODEL_FILE_MIN_SIZE, that the project walk reaches; SITUATION_CHANGED unless
    it is the same file the scan saw (inode, size, modification time)."""
    path = it.path
    if it.key != "modelfile:" + os.path.relpath(path, cfg.home) or it.kind != "trash":
        raise core.UnsafeTarget(f"not a model file item: {it.key}")
    if not os.path.basename(path).casefold().endswith(MODEL_EXTS):
        raise core.UnsafeTarget(f"not a model file: {path}")
    try:
        st = os.lstat(path)
    except OSError:
        raise core.UnsafeTarget(f"{path} is gone")
    if not stat.S_ISREG(st.st_mode):
        raise core.UnsafeTarget(f"not a regular file: {path}")
    if core.is_dataless(st):
        raise core.UnsafeTarget(f"only in the cloud now: {path}")
    if st.st_size <= MODEL_FILE_MIN_SIZE:
        raise core.UnsafeTarget(f"not a large model file: {path}")
    if project_chain(cfg, path) is None:
        raise core.UnsafeTarget(f"not in a project folder: {path}")
    seen = tuple(it.meta.get(k) for k in ("st_ino", "st_size", "st_mtime"))
    if None in seen or seen != (st.st_ino, st.st_size, st.st_mtime):
        raise core.UnsafeTarget(core.SITUATION_CHANGED)


def validate_entry(it: Item, fresh: Item) -> None:
    """validate_item's rule for a Hugging Face entry: SITUATION_CHANGED unless the fresh
    rescan measures the same size and the same last-used/modified time the scan showed (a
    blob added, removed or rewritten since). Unknown at scan time counts as changed."""
    if it.size is None or it.mtime is None:
        raise core.UnsafeTarget(core.SITUATION_CHANGED)
    if (fresh.size, fresh.mtime) != (it.size, it.mtime):
        raise core.UnsafeTarget(core.SITUATION_CHANGED)
