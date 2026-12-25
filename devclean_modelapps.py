"""Models kept by model apps: LM Studio's folders and Ollama's store.

Spec: docs/superpowers/specs/2026-12-25-model-apps-and-caches-design.md, which records what the
real Ollama did in a test.

Ollama names models in manifest files and keeps their data in `blobs`, where models share files:
a copy costs nothing, and deleting one of the two frees nothing. So a row's size is what only
that model uses, and every name counts, also ones Ollama hides. If any manifest can't be read,
none is offered. Deleting is Ollama's own (`DELETE /api/delete`, what `ollama rm` calls), and
only after checking that the Ollama that answers is this user's and uses this very folder: a
copy of it on another disk can have the same names, digests and dates, so the file path decides.

LM Studio keeps one folder per model, `<models>/<publisher>/<model>`. The user may have put it
there by hand, so it only ever moves to the Trash, whole.

Imports devclean_core at load; the core imports this module only on first use.
"""

import hashlib
import http.client
import json
import os
import re
import stat
import subprocess
import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

import devclean_core as core
from devclean_core import CAUTION, PROTECTED, REVIEW, Item

CATEGORY = "AI models"
MIN_SIZE = 10 * 1024 ** 2                   # smaller ones (an entry for a cloud model) aren't listed

# ---------------------------------------------------------------- LM Studio

LMS_ROOTS = (".lmstudio/models", ".cache/lm-studio/models")     # now, and in older versions
LMS_BUNDLE_ID, LMS_NAME = "ai.elementlabs.lmstudio", "LM Studio"
LMS_RUNNING = "Quit LM Studio first"
LMS_SERVICE = "llmster"                      # runs without the app, from ~/.lmstudio/llmster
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
        apps, paths = env.running_apps(), [p.casefold() for p in env.process_paths()]
    except Exception:
        return LMS_UNKNOWN
    running = (any(b.casefold() == LMS_BUNDLE_ID or n == LMS_NAME for b, n in apps)
               or any("/.lmstudio/" in p or os.path.basename(p) == LMS_SERVICE for p in paths))
    return LMS_RUNNING if running else ""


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


# ---------------------------------------------------------------- Ollama: its folder

OLLAMA_DIR = ".ollama/models"
OLLAMA_CLOSED = "Open Ollama first"
OLLAMA_UNREAD = "Couldn't read all of Ollama's models"
OLLAMA_ELSEWHERE = "Couldn't confirm that Ollama uses this folder"
OLLAMA_BUILDS = "Has several builds. Remove it with `ollama rm` in Terminal."
OLLAMA_WAIT = 4                             # seconds for all questions of one check together
OLLAMA_COST = ("Ollama downloads it again when you pull it. If you made or changed this model yourself, "
               "it can't be downloaded again.")
OLLAMA_RESTORE = "Run `ollama pull` with its name, unless you made it yourself."
MANIFEST_MAX = 4 * 1024 ** 2
DIGEST_RE = re.compile(r"^sha256[:-]([0-9a-f]{64})$")


@dataclass
class Model:
    digest: str                             # SHA-256 of its manifest, as the API reports it
    when: int                               # microseconds: the manifest entry's own date
    blobs: set = field(default_factory=set)
    builds: bool = False                    # a list of builds; the API then describes one of them


@dataclass
class Store:
    models: dict = field(default_factory=dict)      # name -> Model
    sizes: dict = field(default_factory=dict)       # blob (hex digest) -> bytes on disk
    complete: bool = True                           # False: something couldn't be read
    total: int = 0


class _Unreadable(Exception):
    pass


def _blob_id(entry) -> str:
    m = DIGEST_RE.match(entry["digest"]) if isinstance(entry, dict) and isinstance(entry.get("digest"), str) else None
    if m is None:
        raise _Unreadable
    return m.group(1)


def _read_small(path: str) -> bytes:
    with open(path, "rb") as f:
        data = f.read(MANIFEST_MAX + 1)
    if len(data) > MANIFEST_MAX:
        raise _Unreadable
    return data


def _manifest_blobs(data: bytes, blobs_dir: str, nested: bool = False) -> tuple:
    """(blobs a manifest uses, whether it is a list of builds)."""
    m = json.loads(data)
    if isinstance(m, dict) and isinstance(m.get("layers"), list):
        return {_blob_id(e) for e in m["layers"] + ([m["config"]] if m.get("config") else [])}, False
    if not nested and isinstance(m, dict) and isinstance(m.get("manifests"), list):
        used = set()
        for e in m["manifests"]:
            build = _blob_id(e)
            path = os.path.join(blobs_dir, "sha256-" + build)
            if os.path.lexists(path):       # a build that wasn't downloaded has no file
                used |= {build} | _manifest_blobs(_read_small(path), blobs_dir, True)[0]
        return used, True
    raise _Unreadable


def _short_name(host: str, namespace: str, model: str, tag: str) -> str:
    """The name as Ollama shows it."""
    name = f"{model}:{tag}"
    if host not in ("registry.ollama.ai", "ollama.com"):
        return f"{host}/{namespace}/{name}"
    return name if namespace == "library" else f"{namespace}/{name}"


def _entries(folder: str, store: Store, depth: int = 4):
    """(names on the way, path) of every manifest below. Anything unexpected makes the store
    incomplete, and the rest is still listed."""
    try:
        with os.scandir(folder) as it:
            found = sorted(it, key=lambda e: e.name)
    except OSError:
        store.complete = False
        return
    for e in found:
        if e.name.startswith("."):
            continue                        # .DS_Store
        if depth == 1:
            yield (e.name,), e.path
        elif e.is_dir(follow_symlinks=False):
            for names, path in _entries(e.path, store, depth - 1):
                yield (e.name, *names), path
        else:
            store.complete = False


def _read_model(path: str, blobs_dir: str) -> Model:
    st = os.lstat(path)
    used = set()
    if stat.S_ISLNK(st.st_mode):
        real = os.path.realpath(path)
        m = DIGEST_RE.match(os.path.basename(real))
        if os.path.dirname(real) != blobs_dir or m is None:
            raise _Unreadable               # points out of Ollama's own folder
        used.add(m.group(1))
        path = real
    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise _Unreadable
    data = _read_small(path)
    more, builds = _manifest_blobs(data, blobs_dir)
    return Model(hashlib.sha256(data).hexdigest(), st.st_mtime_ns // 1000, used | more, builds)


def read_store(cfg) -> Optional[Store]:
    """Ollama's models folder, or None when it isn't there (or is behind a symlink)."""
    root = cfg.p(OLLAMA_DIR)
    blobs_dir = os.path.join(root, "blobs")
    if not os.path.isdir(blobs_dir) or os.path.realpath(blobs_dir) != blobs_dir:
        return None
    store = Store()
    try:
        with os.scandir(blobs_dir) as entries:
            for e in entries:
                size = e.stat(follow_symlinks=False).st_blocks * 512
                store.total += size
                if m := DIGEST_RE.match(e.name):
                    store.sizes[m.group(1)] = size
    except OSError:
        store.complete = False
    for top in ("manifests", "manifests-v2"):       # the second last: it is what the API reports
        folder = os.path.join(root, top)
        if not os.path.lexists(folder):
            continue
        for names, path in _entries(folder, store):
            try:
                model = _read_model(path, blobs_dir)
            except (OSError, ValueError, TypeError, KeyError, RecursionError, _Unreadable):
                store.complete = False
                continue
            name = _short_name(*names)
            if name in store.models:                # one name in both layouts is one user
                model.blobs |= store.models[name].blobs
            store.models[name] = model
    return store


# ---------------------------------------------------------------- Ollama: its local API

def _time_us(text: str) -> int:
    """Microseconds since 1970 of the API's dates, which have up to nine decimals."""
    m = re.match(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d+))?(Z|[+-]\d\d:\d\d)$", text)
    if m is None:
        raise ValueError(text)
    whole = datetime.fromisoformat(m.group(1) + m.group(3).replace("Z", "+00:00"))
    return int(whole.timestamp()) * 1_000_000 + int((m.group(2) or "0")[:6].ljust(6, "0"))


class OllamaClient:
    """The Ollama on this Mac. Never another address, never through a proxy (http.client
    doesn't read proxy settings). Every method raises when there is no proper answer."""

    HOST, PORT = "127.0.0.1", 11434

    def __init__(self, run=subprocess.run, connection=http.client.HTTPConnection):
        self._run, self._connection = run, connection

    def _call(self, method: str, path: str, body=None, timeout: int = 2) -> bytes:
        conn = self._connection(self.HOST, self.PORT, timeout=timeout)
        try:
            conn.request(method, path, body=None if body is None else json.dumps(body))
            r = conn.getresponse()
            data = r.read(64 * 1024 ** 2)
        finally:
            conn.close()
        if r.status != 200:
            raise OSError(f"Ollama answered {r.status}")
        return data

    def models(self) -> dict:
        """name -> (digest, date in microseconds) of the models it lists."""
        return {m["name"]: (m["digest"].removeprefix("sha256:"), _time_us(m["modified_at"]))
                for m in json.loads(self._call("GET", "/api/tags"))["models"]}

    def loaded(self) -> set:
        return {m["name"] for m in json.loads(self._call("GET", "/api/ps"))["models"]}

    def blob_path(self, name: str) -> Optional[str]:
        """The full path of the model's main file, or None when Ollama doesn't give one. It is
        the first FROM line; the model's own texts come later and may say anything."""
        text = json.loads(self._call("POST", "/api/show", {"model": name}))["modelfile"]
        first = next((l for l in text.splitlines() if l.startswith("FROM ")), "")
        path = first[len("FROM "):].strip()
        return path if os.path.isabs(path) else None

    def delete(self, name: str) -> None:
        self._call("DELETE", "/api/delete", {"model": name}, timeout=60)

    def owner_ok(self) -> bool:
        """Only this user's own Ollama listens on the port: not a tunnel to another computer,
        a container or another account's (lsof doesn't show those, or shows another name)."""
        r = self._run(["/usr/sbin/lsof", "-nP", f"-iTCP:{self.PORT}", "-sTCP:LISTEN", "-Fpcun"],
                      capture_output=True, text=True, timeout=5)
        if r.returncode != 0:
            return False
        owners = [dict((line[0], line[1:]) for line in part.splitlines() if line)
                  for part in re.split(r"^(?=p\d)", r.stdout, flags=re.M) if part.strip()]
        return bool(owners) and all(o.get("c", "").casefold() == "ollama" and o.get("u") == str(os.getuid())
                                    for o in owners)


# ---------------------------------------------------------------- Ollama: rows, check, delete

def _in_this_folder(path: Optional[str], cfg) -> bool:
    return bool(path) and os.path.realpath(os.path.dirname(path)) == os.path.join(cfg.p(OLLAMA_DIR), "blobs")


def _ollama_state(store: Store, cfg, client) -> tuple:
    """(why nothing can be removed or "", names Ollama lists or None, loaded names)."""
    if not store.complete:
        return OLLAMA_UNREAD, None, set()
    if client is None:
        return OLLAMA_CLOSED, None, set()
    answer = []

    def ask():
        try:
            answer.append(_ask_ollama(store, cfg, client))
        except Exception:                   # an answer in no form we know: like no answer
            pass
    t = threading.Thread(target=ask, daemon=True)
    t.start()
    t.join(OLLAMA_WAIT)                     # each question has its own timeout; this bounds them all
    return answer[0] if answer else (OLLAMA_CLOSED, None, set())


def _ask_ollama(store: Store, cfg, client) -> tuple:
    try:
        listed, loaded = client.models(), client.loaded()
    except Exception:                       # off, slow, or not an Ollama
        return OLLAMA_CLOSED, None, set()
    try:
        same = client.owner_ok()
    except Exception:
        same = False
    for name, seen in listed.items():
        m = store.models.get(name)
        same = same and m is not None and (m.builds or (m.digest, m.when) == tuple(seen))
    # A copy of the folder on another disk can match in all of that, dates included. Only the path
    # of a file tells them apart, and one is enough: an Ollama has one models folder.
    if same:
        same = False
        for name in sorted(listed):
            try:
                path = client.blob_path(name)
            except Exception:
                break
            if path is not None:            # some kinds of model have none
                same = _in_this_folder(path, cfg)
                break
    return ("", set(listed), loaded) if same else (OLLAMA_ELSEWHERE, None, set())


def _shared_text(store: Store, name: str, users: dict) -> tuple:
    """(bytes shared with other models, the sentence about it)."""
    shared = {b for b in store.models[name].blobs if len(users[b]) > 1}
    size = sum(store.sizes.get(b, 0) for b in shared)
    # Licences and templates are shared by many models; only say it when it matters.
    big = {b for b in shared if store.sizes.get(b, 0) >= 1024 ** 2}
    others = set().union(*(users[b] for b in big)) - {name} if big else set()
    if not others:
        return size, ""
    one = len(others) == 1
    return size, (f"Shares {core.human(size)} with {next(iter(others)) if one else f'{len(others)} other models'}. "
                  f"That space is freed when {'both' if one else 'all'} are gone.")


def ollama_items(cfg, env, unmeasured: Optional[set] = None) -> tuple:
    """(rows, bytes of the whole store, each file once)."""
    store = read_store(cfg)
    if store is None:
        return [], 0
    if not store.complete and unmeasured is not None:
        unmeasured.add("Ollama")
    sizes = {n: sum(store.sizes.get(b, 0) for b in m.blobs) for n, m in store.models.items()}
    if not any(s >= MIN_SIZE for s in sizes.values()):
        return [], store.total
    held, listed, loaded = _ollama_state(store, cfg, env.ollama)
    users = {}
    for name, m in store.models.items():
        for b in m.blobs:
            users.setdefault(b, set()).add(name)
    items = []
    for name, m in sorted(store.models.items()):
        if sizes[name] < MIN_SIZE or (listed is not None and name not in listed):
            continue                        # a name Ollama hides isn't the user's to pick
        own = sum(store.sizes.get(b, 0) for b in m.blobs if users[b] == {name})
        shared, text = _shared_text(store, name, users)
        kw = dict(key="ollama:" + name, category=CATEGORY, label=name, size=own, mtime=m.when / 1e6,
                  meta={"app": "Ollama", "digest": m.digest, "shared": shared, "shared_text": text})
        note = held or (OLLAMA_BUILDS if m.builds else
                        f"In use now. Stop it with `ollama stop {name}`" if name in loaded else "")
        if note:
            note = f"{note.rstrip('.')}. {text}" if text else note
            items.append(Item(tier=PROTECTED, kind="info", note=note, **kw))
        else:
            # The command says what happens; the API does it (run_ollama).
            items.append(Item(tier=CAUTION, kind="ollama", note="Ollama", argv=["ollama", "rm", name], **kw))
    return items, store.total


def validate_ollama(it: Item, fresh: Item) -> None:
    """The same model as in the scan. It may free more now (a copy went first), never less."""
    if (it.argv != ["ollama", "rm", it.key[len("ollama:"):]] or not it.meta.get("digest")
            or fresh.meta["digest"] != it.meta["digest"] or it.size is None or fresh.size < it.size):
        raise core.UnsafeTarget(core.SITUATION_CHANGED)


def run_ollama(it: Item, cfg, env) -> tuple:
    """Ask Ollama to delete a validated model. Returns (ok, message)."""
    name = it.key[len("ollama:"):]
    try:
        path = env.ollama.blob_path(name)
        if path is not None and not _in_this_folder(path, cfg):
            return False, f"REFUSED: {OLLAMA_ELSEWHERE}"
        env.ollama.delete(name)
    except Exception as e:
        return False, f"Ollama didn't remove it: {str(e) or type(e).__name__}"
    store = read_store(cfg)
    if store is not None and name in store.models:
        return False, f"Ollama said it removed {name}, but it is still there"
    if store is not None and not store.complete:
        return False, f"Ollama said it removed {name}, but that couldn't be checked"
    return True, "ok"


# ---------------------------------------------------------------- cost and restore text

def owns(it: Item) -> bool:
    return it.key.startswith(("lmstudio:", "ollama:"))


def cost(it: Item) -> tuple:
    if it.key.startswith("lmstudio:"):
        return "TRASH", LMS_COST
    whole = (it.size or 0) + it.meta.get("shared", 0)
    return f"{core.human(whole)} DL", " ".join(t for t in (it.meta.get("shared_text"), OLLAMA_COST) if t)


def restore(it: Item) -> str:
    return core.DOWNLOAD_RESTORE if it.key.startswith("lmstudio:") else OLLAMA_RESTORE
