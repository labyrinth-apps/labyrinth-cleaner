"""Developer package caches: Cargo, Bun, Yarn (deleted folders), Go and conda (own commands).

Spec: docs/superpowers/specs/2026-12-25-model-apps-and-caches-design.md, which records what
the real tools did in a test. In short: Go's module files are read-only, so rm fails; conda's
package folder is mostly in use, so only its dry run knows what can go; Yarn Plug'n'Play
projects run straight from the shared cache. Logins, installed programs, environments and
indexes are in other folders and never listed here.

Nothing is found or deleted through a symlink. Imports devclean_core at load; the core imports
this module only on first use.
"""

import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

import devclean_core as core
from devclean_core import CAUTION, PROTECTED, SAFE, Item

CATEGORY = "Cache"
BUN = ".bun/install/cache"
CARGO = (".cargo/registry/cache", ".cargo/registry/src", ".cargo/git/checkouts", ".cargo/git/db")
YARN = ".yarn/berry/cache"
GO = "go/pkg/mod"
GO_ARGS = ["clean", "-modcache"]
CONDA_CLEAN = ["clean", "--packages", "--tarballs", "-y"]
CONDA_DRY_RUN = ["clean", "--packages", "--tarballs", "--dry-run", "--json"]
CONDA_CONFIG = ["config", "--show", "allow_softlinks", "always_softlink", "--json"]
CONDA_READ_TIMEOUT, RUN_TIMEOUT = 20, 600
# Where the installers put it, below home ("~") or for the whole Mac.
CONDA_PLACES = ("~/miniconda3", "~/anaconda3", "~/miniforge3", "~/mambaforge", "~/opt/miniconda3",
                "~/opt/anaconda3", "/opt/miniconda3", "/opt/anaconda3",
                "/opt/homebrew/Caskroom/miniconda/base", "/opt/homebrew/Caskroom/miniforge/base",
                "/usr/local/Caskroom/miniconda/base", "/usr/local/Caskroom/miniforge/base")

BUN_LINKS_WARNING = "Projects that use Bun's global store stop working until you run `bun install` in them."
YARN_WARNING = "Projects that use Yarn Plug'n'Play stop working until you run `yarn install` in them."
GO_MISSING = "Couldn't find `go`. Run `go clean -modcache` in Terminal."
CONDA_UNREAD = "conda couldn't say what it would clean. Run `conda clean --packages --tarballs` in Terminal."
CONDA_ELSEWHERE = "conda keeps packages in another folder. Run `conda clean --packages --tarballs` in Terminal."
CONDA_SYMLINKS = "conda is set to allow symlinked packages, so environments may still use them."

TEXT = {     # key (or "conda") -> (cost tag or None for "<size> DL", cost, restore)
    "bun-cache": ("NO COST", "Bun downloads packages again when it needs them. Installed projects keep working, "
                             "except ones installed with `--backend=symlink`. May free less than shown: Bun shares "
                             "files with your projects.", "Downloaded again by the next `bun install`."),
    "cargo-cache": ("~2 MIN", "Cargo downloads libraries again on the next build. Your login and installed "
                              "programs stay.", "Downloaded again by the next `cargo build`."),
    "yarn-cache": ("~2 MIN", "Yarn downloads packages again on the next install.",
                   "Run `yarn install` in each project."),
    "gomod-cache": ("~2 MIN", "Go downloads modules again on the next build. Installed programs stay.",
                    "Downloaded again by the next `go build`."),
    "conda": ("NO COST", "Downloads and packages no environment uses. Your environments keep working.",
              "Downloaded again when an environment needs them."),
}


def _text(it: Item) -> tuple:
    return TEXT["conda" if it.key.startswith("conda:") else it.key]


def owns(it: Item) -> bool:
    return it.key in TEXT or it.key.startswith("conda:")


def cost(it: Item) -> tuple:
    return _text(it)[:2]


def restore(it: Item) -> str:
    return _text(it)[2]


# ---------------------------------------------------------------- folders

def _real_dir(cfg, rel: str) -> Optional[str]:
    """The folder below home when it is there with no symlink on the way, else None."""
    path = cfg.p(rel)
    return path if os.path.isdir(path) and os.path.realpath(path) == path else None


def _has_content(path: Optional[str]) -> bool:
    return bool(path) and bool(core.list_names(path))


def allowed_path(real: str, cfg) -> bool:
    """validate_path's rule: exactly the Bun, Cargo and Yarn folders above. Go's is never rm'd."""
    return any(real == _real_dir(cfg, rel) for rel in (BUN, YARN, *CARGO))


def _folder_items(cfg, env) -> list:
    items = []
    bun = _real_dir(cfg, BUN)
    if _has_content(bun):
        linked = _has_content(_real_dir(cfg, BUN + "/links"))
        items.append(Item(key="bun-cache", category=CATEGORY, label="Bun cache", path=bun,
                          tier=CAUTION if linked else SAFE, preselect=not linked,
                          warning=BUN_LINKS_WARNING if linked else "", meta={"upper_bound": True}))
    cargo = [p for p in (_real_dir(cfg, rel) for rel in CARGO) if _has_content(p)]
    if cargo:
        items.append(Item(key="cargo-cache", category=CATEGORY, label="Cargo downloads", tier=CAUTION,
                          kind="paths", argv=["rm", "-rf", "--", *cargo]))
    yarn = _real_dir(cfg, YARN)
    if _has_content(yarn):
        items.append(Item(key="yarn-cache", category=CATEGORY, label="Yarn shared cache", tier=CAUTION,
                          path=yarn, warning=YARN_WARNING))
    go = _real_dir(cfg, GO)
    if _has_content(go):
        binary = env.find_tool("go")
        kw = dict(key="gomod-cache", category=CATEGORY, label="Go modules", path=go)
        items.append(Item(tier=CAUTION, kind="pkgtool", argv=[binary, *GO_ARGS], **kw) if binary
                     else Item(tier=PROTECTED, kind="info", note=GO_MISSING, **kw))
    return items


# ---------------------------------------------------------------- conda

def find_conda(home: str) -> list:
    """The conda installations in the usual places (real folders, once each)."""
    found = []
    for place in CONDA_PLACES:
        base = os.path.realpath(home + place[1:] if place.startswith("~") else place)
        binary = os.path.join(base, "bin", "conda")
        if base not in found and os.path.isfile(binary) and os.access(binary, os.X_OK):
            found.append(base)
    return found


def _binary(base: str) -> str:
    return os.path.join(base, "bin", "conda")


def _tool_env(home: str, binary: str, **extra) -> dict:
    return {"HOME": home, "PATH": f"{os.path.dirname(binary)}:/usr/bin:/bin", **extra}


def _ask_conda(env, home: str, base: str, args: list) -> dict:
    """The JSON answer of one read-only conda command. Raises when there is none."""
    r = env.tool_runner([_binary(base), *args], capture_output=True, text=True, cwd=home,
                        timeout=CONDA_READ_TIMEOUT, env=_tool_env(home, _binary(base)))
    data = json.loads(r.stdout) if r.returncode == 0 else None
    if not isinstance(data, dict):
        raise ValueError("no answer")
    return data


def _conda_sizes(env, home: str, base: str) -> tuple:
    """({package folder: bytes that would go}, "") or (None, why the row is held back)."""
    try:
        conf = _ask_conda(env, home, base, CONDA_CONFIG)
        if conf["allow_softlinks"] is not False or conf["always_softlink"] is not False:
            return None, CONDA_SYMLINKS
        data = _ask_conda(env, home, base, CONDA_DRY_RUN)
        sizes = {}
        for part in ("packages", "tarballs"):
            for folder in data[part]["pkgs_dirs"]:
                sizes.setdefault(os.path.normpath(folder), 0)
            for folder, each in data[part]["pkg_sizes"].items():
                folder = os.path.normpath(folder)
                sizes[folder] = sizes.get(folder, 0) + sum(int(n) for n in each.values())
    except Exception:             # missing, slow, failed or an answer in another form
        return None, CONDA_UNREAD
    if any(f not in (os.path.join(base, "pkgs"), os.path.join(home, ".conda", "pkgs")) for f in sizes):
        return None, CONDA_ELSEWHERE
    return sizes, ""


def read_conda(cfg, env) -> list:
    """[(installation, sizes or None, note)]. Slow (each conda takes a second or more)."""
    if env.tool_runner is None:
        return []
    return [(base, *_conda_sizes(env, cfg.home, base)) for base in env.find_conda()]


def start_conda(cfg, env):
    """read_conda in the background; `.result()` waits for it."""
    ex = ThreadPoolExecutor(max_workers=1)
    future = ex.submit(read_conda, cfg, env)
    ex.shutdown(wait=False)
    return future


def _conda_items(cfg, answers: list, unmeasured: Optional[set]) -> list:
    items, counted = [], set()
    for base, sizes, note in answers:
        label = "conda packages" if len(answers) == 1 else f"conda packages ({core.tilde(base, cfg.home)})"
        kw = dict(key="conda:" + base, category=CATEGORY, label=label)
        if sizes is None:
            if unmeasured is not None:
                unmeasured.add(kw["key"])
            items.append(Item(tier=PROTECTED, kind="info", note=note, **kw))
            continue
        # ~/.conda/pkgs belongs to every installation: its bytes count with the first.
        size = sum(n for f, n in sizes.items() if f not in counted)
        counted |= set(sizes)
        if size > 0:
            items.append(Item(tier=SAFE, kind="pkgtool", size=size, argv=[_binary(base), *CONDA_CLEAN], **kw))
    return items


# ---------------------------------------------------------------- scan, gate, run

def scan(cfg, env, conda=None, unmeasured: Optional[set] = None) -> list:
    answers = conda.result() if conda is not None else read_conda(cfg, env)
    return _folder_items(cfg, env) + _conda_items(cfg, answers, unmeasured)


def rescan(key: str, cfg, env) -> list:
    if not key.startswith("conda:"):
        return _folder_items(cfg, env)
    base = key[len("conda:"):]
    if env.tool_runner is None or base not in env.find_conda():
        return []
    return _conda_items(cfg, [(base, *_conda_sizes(env, cfg.home, base))], None)


def validate(it: Item, cfg, env) -> None:
    """The last check before a command runs. Raises core.UnsafeTarget."""
    if it.key == "gomod-cache":
        ok = it.argv == [env.find_tool("go"), *GO_ARGS] and it.path == _real_dir(cfg, GO)
    else:
        base = it.key[len("conda:"):]
        ok = it.key.startswith("conda:") and base in env.find_conda() and it.argv == [_binary(base), *CONDA_CLEAN]
    if not ok:
        raise core.UnsafeTarget(core.SITUATION_CHANGED)


def run_item(it: Item, cfg, env) -> tuple:
    """Run a validated command through env.tool_runner. Returns (ok, message)."""
    go = it.key == "gomod-cache"
    name = "go" if go else "conda"
    hint = f"Run `{name} {' '.join(GO_ARGS if go else CONDA_CLEAN[:-1])}` in Terminal."
    # Go's own settings could name another folder than the one shown: pin it, and never let it
    # download another Go version.
    extra = {"GOENV": "off", "GOTOOLCHAIN": "local", "GOMODCACHE": it.path} if go else {}
    try:
        r = env.tool_runner(it.argv, capture_output=True, text=True, cwd=cfg.home, timeout=RUN_TIMEOUT,
                            env=_tool_env(cfg.home, it.argv[0], **extra))
    except subprocess.TimeoutExpired:
        return False, f"{name} is busy. Try again when it's done."
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"{str(e).rstrip('. ') or name + ' failed'}. {hint}"
    if r.returncode != 0:
        return False, f"{((r.stderr or '').strip() or f'exit {r.returncode}').rstrip('. ')}. {hint}"
    if go and _has_content(it.path):
        return False, f"go left its modules in place. {hint}"
    return True, "ok"
