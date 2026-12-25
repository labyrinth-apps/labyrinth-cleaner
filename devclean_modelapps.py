"""Models kept by model apps: LM Studio's folders and Ollama's store.

Spec: docs/superpowers/specs/2026-12-25-model-apps-and-caches-design.md, which records what the
real Ollama did in a test.

LM Studio keeps one folder per model, `<models>/<publisher>/<model>`. The user may have put it
there by hand, so it only ever moves to the Trash, whole.

Imports devclean_core at load; the core imports this module only on first use.
"""

import os
import stat
from typing import Optional

import devclean_core as core
from devclean_core import CAUTION, PROTECTED, REVIEW, Item

CATEGORY = "AI models"
MIN_SIZE = 10 * 1024 ** 2                   # smaller ones (an entry for a cloud model) aren't listed

# ---------------------------------------------------------------- LM Studio

LMS_ROOTS = (".lmstudio/models", ".cache/lm-studio/models")     # now, and in older versions
LMS_BUNDLE_ID, LMS_NAME = "ai.elementlabs.lmstudio", "LM Studio"
LMS_RUNNING = "Quit LM Studio first"
LMS_UNKNOWN = "Couldn't tell whether LM Studio is running"
LMS_COST = "The whole model folder moves to the Trash. You can Put Back."


def lms_roots(cfg) -> list:
    """The models folders that are there, with no symlink on the way."""
    return [p for p in (cfg.p(r) for r in LMS_ROOTS) if os.path.isdir(p) and os.path.realpath(p) == p]


def _tree(path: str) -> tuple:
    """(bytes on disk, newest change, entries) of a folder. Links are counted, not followed.
    Raises OSError when any part can't be read."""
    st = os.lstat(path)
    size, newest, count = st.st_blocks * 512, st.st_mtime_ns, 1
    stack = [path]
    while stack:
        with os.scandir(stack.pop()) as entries:
            for e in entries:
                st = e.stat(follow_symlinks=False)
                size, newest, count = size + st.st_blocks * 512, max(newest, st.st_mtime_ns), count + 1
                if stat.S_ISDIR(st.st_mode):
                    stack.append(e.path)
    return size, newest, count


def _lms_held(env) -> str:
    try:
        apps = env.running_apps()
    except Exception:
        return LMS_UNKNOWN
    return LMS_RUNNING if any(b.casefold() == LMS_BUNDLE_ID or n == LMS_NAME for b, n in apps) else ""


def _lms_item(cfg, env, root: str, pub: str, name: str, held: str) -> Optional[Item]:
    path = os.path.join(root, pub, name)
    if pub.startswith(".") or name.startswith("."):
        return None
    try:
        st = os.lstat(path)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != env.user_uid() or os.path.realpath(path) != path:
            return None
        size, newest, count = _tree(path)
    except OSError:
        return None
    if size < MIN_SIZE:
        return None
    kw = dict(key="lmstudio:" + os.path.relpath(path, cfg.home), category=CATEGORY, label=f"{pub}/{name}",
              path=path, size=size, mtime=newest / 1e9)
    if held:
        return Item(tier=PROTECTED, kind="info", note=held, **kw)
    return Item(tier=REVIEW, kind="trash", note=LMS_NAME,
                meta={"app": LMS_NAME, "tree": (st.st_ino, size, newest, count)}, **kw)


def lmstudio_items(cfg, env, unmeasured: Optional[set] = None) -> list:
    items, roots = [], lms_roots(cfg)
    held = _lms_held(env) if roots else ""
    for root in roots:
        for pub in core.list_names(root):
            folder = os.path.join(root, pub)
            if os.path.isdir(folder) and not os.path.islink(folder):
                items += [it for name in core.list_names(folder)
                          if (it := _lms_item(cfg, env, root, pub, name, held))]
    return items


def rescan_lmstudio(key: str, cfg, env) -> list:
    path = os.path.join(cfg.home, key[len("lmstudio:"):])
    for root in lms_roots(cfg):
        if os.path.dirname(os.path.dirname(path)) == root and os.path.normpath(path) == path:
            it = _lms_item(cfg, env, root, *path[len(root) + 1:].split(os.sep), _lms_held(env))
            return [it] if it else []
    return []


def validate_lmstudio(it: Item, cfg, env) -> None:
    """validate_trash's rule: still a model folder in its place, and nothing in it added,
    removed or changed since the scan. Raises core.UnsafeTarget."""
    if it.kind != "trash" or it.key != "lmstudio:" + os.path.relpath(it.path, cfg.home):
        raise core.UnsafeTarget(f"not an LM Studio model: {it.key}")
    fresh = next(iter(rescan_lmstudio(it.key, cfg, env)), None)
    if fresh is None:
        raise core.UnsafeTarget(f"not an LM Studio model folder: {it.path}")
    if not it.meta.get("tree") or fresh.meta.get("tree") != it.meta["tree"]:
        raise core.UnsafeTarget(core.SITUATION_CHANGED)


# ---------------------------------------------------------------- cost and restore text

def owns(it: Item) -> bool:
    return it.key.startswith("lmstudio:")


def cost(it: Item) -> tuple:
    return "TRASH", LMS_COST


def restore(it: Item) -> str:
    return core.DOWNLOAD_RESTORE
