"""Ollama and LM Studio models. Never contacts a real Ollama: fake clients only."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import devclean_core as core  # noqa: E402
import devclean_modelapps as ma  # noqa: E402
from test_devclean import cfg_for  # noqa: E402

MB = 1_048_576
LMS, OLD_LMS = ".lmstudio/models", ".cache/lm-studio/models"


def put(path, size):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"x" * size)
    return path


class ModelAppCase(unittest.TestCase):
    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp(prefix="devclean-ma-"))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.home = os.path.join(self.base, "home")
        os.makedirs(self.home)
        self.cfg = cfg_for(self.home)
        # Stands in for the app's Trash helper: records the call, then removes the folder.
        self.log = os.path.join(self.base, "helper.log")
        helper = os.path.join(self.base, "helper")
        with open(helper, "w") as f:
            f.write('#!/bin/sh\necho "$3" >> "%s"\n/bin/rm -rf "$3"\n' % self.log)
        os.chmod(helper, 0o755)
        p = mock.patch.dict(os.environ, {core.TRASH_HELPER_ENV: helper})
        p.start()
        self.addCleanup(p.stop)

    def P(self, rel):
        return os.path.join(self.home, rel)

    def scan(self, **env):
        self.res = core.scan(self.cfg, core.NoSimctl(), xcode_check=lambda: False, env=core.Env.fake(**env))
        return {i.key: i for i in self.res.items}

    def execute(self, it, **env):
        return core.execute_item(it, self.cfg, env=core.Env.fake(**env))


class LmStudioTests(ModelAppCase):
    def model(self, root=LMS, rel="pub/model", name="m-Q4.gguf", size=11 * MB):
        put(self.P(f"{root}/{rel}/{name}"), size)
        return f"lmstudio:{root}/{rel}"

    def test_rows_in_both_places(self):
        a = self.model()
        b = self.model(OLD_LMS, "mlx/Qwen", "model.safetensors")
        put(self.P(f"{OLD_LMS}/mlx/Qwen/config.json"), 10)
        d = self.scan()
        self.assertEqual({k for k in d if k.startswith("lmstudio:")}, {a, b})
        it = d[a]
        self.assertEqual((it.label, it.category, it.tier, it.kind, it.preselect, it.path, it.cost_tag),
                         ("pub/model", "AI models", core.REVIEW, "trash", False, self.P(f"{LMS}/pub/model"), "TRASH"))
        self.assertEqual(it.size, 11 * MB)
        self.assertEqual(it.restore, core.DOWNLOAD_RESTORE)

    def test_moves_the_whole_folder(self):
        key = self.model()
        put(self.P(f"{LMS}/pub/model/mmproj.gguf"), 10)
        other = self.model(rel="pub/other")
        d = self.scan()
        self.assertEqual(self.execute(d[key]), (True, "ok"))
        with open(self.log) as f:
            self.assertEqual(f.read().strip(), self.P(f"{LMS}/pub/model"))
        self.assertIn(other, self.scan())

    def test_small_hidden_and_loose_skipped(self):
        self.model(size=1000)
        self.model(rel=".hidden/model")
        self.model(rel="pub/.hidden")
        put(self.P(f"{LMS}/pub/loose.gguf"), 11 * MB)
        put(self.P(f"{LMS}/loose.gguf"), 11 * MB)
        self.assertFalse([k for k in self.scan() if k.startswith("lmstudio:")])

    def test_held_back_while_running(self):
        key = self.model()
        it = self.scan()[key]
        for apps in ([("ai.elementlabs.lmstudio", "LM Studio")], [("x.y", "LM Studio")]):
            held = self.scan(running_apps=lambda: apps)[key]
            self.assertEqual((held.tier, held.kind, held.note), (core.PROTECTED, "info", "Quit LM Studio first"))
            self.assertFalse(self.execute(it, running_apps=lambda: apps)[0])

        def boom():
            raise OSError("no")
        held = self.scan(running_apps=boom)[key]
        self.assertEqual((held.tier, held.note), (core.PROTECTED, ma.LMS_UNKNOWN))
        self.assertFalse(self.execute(it, running_apps=boom)[0])
        self.assertTrue(os.path.isdir(it.path))

    def test_held_back_while_the_background_service_runs(self):
        key = self.model()
        it = self.scan()[key]
        for path in (self.P(".lmstudio/llmster/0.4/node"), "/opt/bin/llmster", self.P(".LMStudio/bin/x")):
            held = self.scan(process_paths=lambda: ["/sbin/launchd", path])[key]
            self.assertEqual((held.tier, held.note), (core.PROTECTED, "Quit LM Studio first"), path)
            self.assertFalse(self.execute(it, process_paths=lambda: [path])[0])

        def boom():
            raise OSError("no")
        self.assertEqual(self.scan(process_paths=boom)[key].note, ma.LMS_UNKNOWN)

    def test_changed_since_the_scan(self):
        key = self.model()
        f = self.P(f"{LMS}/pub/model/m-Q4.gguf")

        def added():
            put(self.P(f"{LMS}/pub/model/new.gguf"), 10)

        def removed():
            put(self.P(f"{LMS}/pub/model/b.gguf"), 11 * MB)
            os.unlink(f)

        def touched():
            os.utime(f, (1, 1))

        def replaced():
            os.rename(self.P(f"{LMS}/pub/model"), self.P("gone"))
            shutil.copytree(self.P("gone"), self.P(f"{LMS}/pub/model"))
        for change in (added, removed, touched, replaced):
            shutil.rmtree(self.P(LMS), True)
            shutil.rmtree(self.P("gone"), True)
            self.model()
            it = self.scan()[key]
            change()
            self.assertEqual(self.execute(it), (False, "REFUSED: " + core.SITUATION_CHANGED), change.__name__)
        self.assertFalse(os.path.exists(self.log))

    def test_symlinks(self):
        real = os.path.join(self.base, "disk2")
        put(os.path.join(real, "pub", "model", "m.gguf"), 11 * MB)
        os.makedirs(self.P(".lmstudio"))
        os.symlink(real, self.P(LMS))
        self.assertFalse([k for k in self.scan() if k.startswith("lmstudio:")])
        os.unlink(self.P(LMS))
        os.makedirs(self.P(LMS))
        os.symlink(os.path.join(real, "pub"), self.P(f"{LMS}/pub"))
        self.assertFalse([k for k in self.scan() if k.startswith("lmstudio:")])

    def test_forged_items_refused(self):
        key = self.model()
        it = self.scan()[key]
        put(self.P(f"{LMS}/pub/model/deep/f"), 10)
        it = self.scan()[key]
        for rel in (LMS, f"{LMS}/pub", f"{LMS}/pub/model/deep", ".lmstudio", ".cache/lm-studio"):
            os.makedirs(self.P(rel), exist_ok=True)
            bad = core.Item(**{**it.__dict__, "key": "lmstudio:" + rel, "path": self.P(rel)})
            with self.subTest(rel), self.assertRaises(core.UnsafeTarget):
                core.validate_trash(bad, self.cfg, core.Env.fake(), 0)
            self.assertFalse(self.execute(bad)[0])
        with self.assertRaises(core.UnsafeTarget):
            core.validate_path(it.path, self.cfg)      # never rm'd

    def test_other_owner(self):
        key = self.model()
        self.assertNotIn(key, self.scan(user_uid=lambda: os.getuid() + 1))

    def test_not_listed_twice_in_a_project_folder(self):
        put(self.P(f"{LMS}/pub/model/m.gguf"), 11 * MB)
        self.cfg = core.Config(home=self.home, project_roots=(self.P(LMS),))
        with mock.patch.object(core._models(), "MODEL_FILE_MIN_SIZE", MB):
            keys = [k for k in self.scan() if k.startswith(("lmstudio:", "modelfile:"))]
        self.assertEqual(keys, [f"lmstudio:{LMS}/pub/model"])



class FakeOllama:
    """Behaves like the real one did in a test (0.40.26): names in both layouts, shared files,
    a delete that works on loaded models and removes only files nothing else uses."""

    def __init__(self, home):
        self.root = os.path.join(home, ".ollama", "models")
        self.blobs = os.path.join(self.root, "blobs")
        os.makedirs(self.blobs)
        self.names, self.in_use, self.calls, self.owner, self.fail, self.clock = {}, set(), [], True, None, 1_700_000_000
        self.no_path = set()                       # models it gives no file path for

    def blob(self, data):
        digest = hashlib.sha256(data).hexdigest()
        path = os.path.join(self.blobs, "sha256-" + digest)
        if not os.path.exists(path):
            put(path, 0)
            with open(path, "wb") as f:
                f.write(data)
        return {"digest": "sha256:" + digest, "size": len(data), "mediaType": "x"}

    def manifest(self, *layers):
        return json.dumps({"schemaVersion": 2, "config": self.blob(b"config" + b"".join(l[:9] for l in layers)),
                           "layers": [self.blob(l) for l in layers]}).encode()

    def add(self, name, *layers, v1=False, v2=True, host=None, raw=None, listed=True):
        """`layers` are bytes; the same bytes are the same file."""
        raw = raw if raw is not None else self.manifest(*layers)
        model, tag = name.rsplit(":", 1)
        rel = model if "/" in model else "library/" + model
        paths = []
        self.clock += 60
        if v2:
            link = os.path.join(self.root, "manifests-v2", host or "ollama.com", rel, tag)
            os.makedirs(os.path.dirname(link), exist_ok=True)
            target = os.path.join(self.blobs, self.blob(raw)["digest"].replace(":", "-"))
            os.symlink(os.path.relpath(target, os.path.dirname(link)), link)
            paths.append(link)
        if v1:
            path = put(os.path.join(self.root, "manifests", host or "registry.ollama.ai", rel, tag), 0)
            with open(path, "wb") as f:
                f.write(raw)
            paths.append(path)
        for p in paths:
            os.utime(p, ns=(self.clock * 10**9 + 123_456_789,) * 2, follow_symlinks=False)
        self.names[name] = dict(raw=raw, paths=paths, listed=listed, when=self.clock * 1_000_000 + 123_456)
        return name

    # -- the client's interface
    def _call(self, what):
        self.calls.append(what)
        if self.fail:
            raise self.fail

    def owner_ok(self):
        self._call("owner")
        return self.owner

    def models(self):
        self._call("models")
        return {n: (hashlib.sha256(m["raw"]).hexdigest(), m["when"]) for n, m in self.names.items() if m["listed"]}

    def loaded(self):
        self._call("loaded")
        return set(self.in_use)

    def blob_path(self, name):
        self._call("path " + name)
        if name in self.no_path:
            return None
        m = json.loads(self.names[name]["raw"])
        first = (m.get("layers") or m["manifests"])[0]["digest"]
        return os.path.join(self.blobs, first.replace(":", "-"))

    def delete(self, name):
        self._call("delete " + name)
        for p in self.names.pop(name)["paths"]:
            os.unlink(p)
        used = b"".join(m["raw"] + hashlib.sha256(m["raw"]).hexdigest().encode() for m in self.names.values())
        for b in os.listdir(self.blobs):
            if b[7:].encode() not in used:
                os.unlink(os.path.join(self.blobs, b))


BIG, OTHER, SMALL = b"A" * (12 * MB), b"B" * (11 * MB), b"license"


class OllamaTests(ModelAppCase):
    def setUp(self):
        super().setUp()
        self.o = FakeOllama(self.home)

    def rows(self, **env):
        env.setdefault("ollama", self.o)
        return {k[7:]: i for k, i in self.scan(**env).items() if k.startswith("ollama:")}

    def execute(self, it, **env):
        env.setdefault("ollama", self.o)
        return super().execute(it, **env)

    def test_row(self):
        self.o.add("llama3:latest", BIG, SMALL)
        it = self.rows()["llama3:latest"]
        self.assertEqual((it.label, it.category, it.tier, it.kind, it.preselect, it.path, it.argv),
                         ("llama3:latest", "AI models", core.CAUTION, "ollama", False, None,
                          ["ollama", "rm", "llama3:latest"]))
        self.assertGreaterEqual(it.size, 12 * MB)
        self.assertLess(it.size, 12 * MB + 40_000)
        self.assertTrue(it.cost_tag.endswith(" DL"))
        self.assertIn("If you made or changed this model yourself, it can't be downloaded again.", it.cost)
        self.assertNotIn("Shares", it.cost)
        self.assertEqual(self.execute(it), (True, "ok"))
        self.assertEqual(self.rows(), {})

    def test_old_and_new_layouts(self):
        for v1, v2 in ((True, False), (False, True), (True, True)):
            self.o.add("a:1", BIG, v1=v1, v2=v2)
            it = self.rows()["a:1"]
            self.assertEqual((it.tier, it.size >= 12 * MB), (core.CAUTION, True), (v1, v2))
            self.assertEqual(self.execute(it), (True, "ok"))

    def test_names(self):
        for name, host in (("a:1", None), ("me/mine:v1", None), ("hf.co/x/y:Q4", "hf.co")):
            self.o.add(name.replace("hf.co/", "") if host else name, BIG, host=host)
        self.o.names["hf.co/x/y:Q4"] = self.o.names.pop("x/y:Q4")
        self.assertEqual(set(self.rows()), {"a:1", "me/mine:v1", "hf.co/x/y:Q4"})

    def test_shared_files(self):
        self.o.add("a:1", BIG)
        self.o.add("copy:1", BIG)
        d = self.rows()
        self.assertLess(d["a:1"].size, 40_000)
        self.assertIn("Shares 12.6 MB with copy:1. That space is freed when both are gone.", d["a:1"].cost)
        self.assertGreaterEqual(d["a:1"].meta["shared"], 12 * MB)
        self.assertGreaterEqual(self.res.ollama_bytes, 12 * MB)
        self.assertLess(self.res.ollama_bytes, 13 * MB)
        self.o.add("third:1", BIG, OTHER)
        d = self.rows()
        self.assertIn("with 2 other models. That space is freed when all are gone.", d["a:1"].cost)
        self.assertGreaterEqual(d["third:1"].size, 11 * MB)
        self.assertLess(d["third:1"].size, 12 * MB)

    def test_held_back_rows_explain_their_size(self):
        self.o.add("a:1", BIG)
        self.o.add("copy:1", BIG)
        self.assertEqual(self.rows(ollama=None)["a:1"].note, "Open Ollama first. Shares 12.6 MB with copy:1. "
                         "That space is freed when both are gone.")

    def test_deleting_both_that_share(self):
        self.o.add("a:1", BIG)
        self.o.add("copy:1", BIG)
        d = self.rows()
        got = list(core.execute_items([d["a:1"], d["copy:1"]], self.cfg, env=core.Env.fake(ollama=self.o)))
        self.assertEqual([(ok, msg) for _, ok, msg in got], [(True, "ok")] * 2)
        self.assertEqual(os.listdir(self.o.blobs), [])

    def test_size_that_shrank_refuses(self):
        self.o.add("a:1", BIG)
        it = self.rows()["a:1"]
        self.o.add("copy:1", BIG)              # now removing a:1 frees almost nothing
        self.assertEqual(self.execute(it), (False, "REFUSED: " + core.SITUATION_CHANGED))

    def test_changed_digest_refuses(self):
        self.o.add("a:1", BIG)
        it = self.rows()["a:1"]
        self.o.delete("a:1")
        self.o.add("a:1", BIG, OTHER)
        self.assertEqual(self.execute(it), (False, "REFUSED: " + core.SITUATION_CHANGED))
        self.assertIn("a:1", self.o.names)

    def test_hidden_name_keeps_its_files_counted(self):
        self.o.add("a:1", BIG)
        self.o.add("llamacpp:abc", BIG, listed=False)
        d = self.rows()
        self.assertEqual(set(d), {"a:1"})
        self.assertLess(d["a:1"].size, 40_000)

    def held(self, note, **env):
        d = self.rows(**env)
        self.assertTrue(d)
        for it in d.values():
            self.assertEqual((it.tier, it.kind, it.argv, it.note), (core.PROTECTED, "info", None, note))

    def test_unreadable_manifests_hold_everything_back(self):
        self.o.add("good:1", BIG)
        outside = put(os.path.join(self.base, "outside"), 10)
        d = os.path.join(self.o.root, "manifests-v2", "ollama.com", "library", "bad")

        def cut():
            put(os.path.join(d, "1"), 5)

        def strange():
            self.o.add("bad:1", raw=b'{"schemaVersion": 9, "things": []}')

        def huge():
            self.o.add("bad:1", raw=b" " * (5 * MB))

        def points_out():
            os.makedirs(d)
            os.symlink(outside, os.path.join(d, "1"))

        def dangling():
            os.makedirs(d)
            os.symlink("../../../../blobs/sha256-" + "0" * 64, os.path.join(d, "1"))

        def locked():
            os.makedirs(d)
            os.chmod(d, 0)
            self.addCleanup(lambda: os.path.isdir(d) and os.chmod(d, 0o700))
        for make in (cut, strange, huge, points_out, dangling, locked):
            with self.subTest(make.__name__):
                it = self.rows()["good:1"]
                make()
                self.held(ma.OLLAMA_UNREAD)
                self.assertFalse(self.execute(it)[0])
                if os.path.isdir(d):
                    os.chmod(d, 0o700)
                shutil.rmtree(d)
                self.o.names.pop("bad:1", None)
        self.assertIn("good:1", self.o.names)

    def test_several_builds(self):
        """A name for several builds: its files count, and it isn't offered itself."""
        inner = [self.o.manifest(BIG), self.o.manifest(OTHER)]
        raw = json.dumps({"schemaVersion": 2, "manifests": [self.o.blob(m) for m in inner]}).encode()
        self.o.add("multi:1", raw=raw)
        self.o.add("a:1", BIG)
        self.o.names["multi:1"]["when"] = 5            # Ollama describes one build, not the list
        d = self.rows()
        self.assertEqual(d["multi:1"].tier, core.PROTECTED)
        self.assertTrue(d["multi:1"].note.startswith(ma.OLLAMA_BUILDS))
        self.assertEqual(d["a:1"].tier, core.CAUTION)
        self.assertLess(d["a:1"].size, 40_000)

    def test_ollama_off_or_broken(self):
        self.o.add("a:1", BIG)
        it = self.rows()["a:1"]
        for fail in (ConnectionRefusedError(), TimeoutError(), ValueError("nonsense")):
            self.o.fail = fail
            self.held(ma.OLLAMA_CLOSED)
            self.assertEqual(self.rows()["a:1"].size, it.size)
            self.assertFalse(self.execute(it)[0])
        self.assertIn("a:1", self.o.names)

    def test_never_contacted_without_a_client(self):
        self.o.add("a:1", BIG)
        it = self.rows()["a:1"]
        self.held(ma.OLLAMA_CLOSED, ollama=None)
        self.o.calls.clear()
        ok, msg = core.execute_item(it, self.cfg, runner=core.fixture_runner, env=core.Env.fake(ollama=self.o))
        self.assertEqual((ok, self.o.calls), (False, []))
        self.assertIn("fixture mode", msg)
        self.assertFalse(self.execute(it, ollama=None)[0])
        self.assertIsNone(core.fixture_env(self.cfg, lambda: False, True).ollama)

    def test_not_contacted_without_models(self):
        self.rows()
        self.assertEqual(self.o.calls, [])

    def test_not_this_ollama(self):
        self.o.add("a:1", BIG)
        self.o.add("b:1", OTHER)
        it = self.rows()["a:1"]
        good = {n: dict(m) for n, m in self.o.names.items()}

        def owner():
            self.o.owner = False

        def other_date():
            self.o.names["b:1"]["when"] += 1

        def other_digest():
            self.o.names["b:1"]["raw"] += b" "

        def one_more():
            self.o.names["elsewhere:1"] = dict(good["a:1"])

        def one_missing():
            self.o.names["a:1"]["listed"] = False
        for change in (owner, other_date, other_digest, one_more):
            self.o.owner, self.o.names = True, {n: dict(m) for n, m in good.items()}
            change()
            self.held(ma.OLLAMA_ELSEWHERE)
            self.assertFalse(self.execute(it)[0], change.__name__)
        self.o.owner, self.o.names = True, {n: dict(m) for n, m in good.items()}
        one_missing()
        self.assertEqual(set(self.rows()), {"b:1"})
        self.assertFalse(self.execute(it)[0])
        self.assertFalse([c for c in self.o.calls if c.startswith("delete")])

    def moved(self):
        """Ollama now keeps its models in a copy of the folder that kept every date (as
        `cp -Rp` and `ditto` do); the old folder was left behind."""
        other = os.path.join(self.base, "disk2")
        os.makedirs(other)
        shutil.copytree(self.o.root, os.path.join(other, "models"), symlinks=True)
        new = FakeOllama(self.base + "/unused")
        new.root, new.blobs = os.path.join(other, "models"), os.path.join(other, "models", "blobs")
        new.names = {n: dict(m, paths=[p.replace(self.o.root, new.root) for p in m["paths"]])
                     for n, m in self.o.names.items()}
        for m in new.names.values():
            for p in m["paths"]:
                self.assertEqual(os.lstat(p).st_mtime_ns, os.lstat(p.replace(new.root, self.o.root)).st_mtime_ns)
        return new

    def test_a_copy_of_the_folder_with_the_same_dates(self):
        self.o.add("a:1", BIG, v1=True)
        self.o.add("b:1", OTHER)
        it = self.rows()["a:1"]
        new = self.moved()
        self.held(ma.OLLAMA_ELSEWHERE, ollama=new)
        self.assertFalse(self.execute(it, ollama=new)[0])
        self.assertFalse([c for c in new.calls if c.startswith("delete")])
        # Even if the switch happened after the last check, the model itself says where it is.
        ok, msg = ma.run_ollama(it, self.cfg, core.Env.fake(ollama=new))
        self.assertFalse(ok)
        self.assertFalse([c for c in new.calls if c.startswith("delete")])
        self.assertEqual(len(os.listdir(new.blobs)), len(os.listdir(self.o.blobs)))

    def test_file_paths(self):
        self.o.add("a:1", BIG)
        self.o.add("b:1", OTHER)
        self.o.no_path = {"a:1"}                       # b:1 still proves the folder
        d = self.rows()
        self.assertEqual({i.tier for i in d.values()}, {core.CAUTION})
        self.assertEqual(self.execute(d["a:1"]), (True, "ok"))
        self.o.no_path = {"b:1"}                       # nothing proves it
        self.held(ma.OLLAMA_ELSEWHERE)

    def test_ollama_lists_nothing(self):
        self.o.add("a:1", BIG, listed=False)
        self.held(ma.OLLAMA_ELSEWHERE)

    def test_gives_up_on_a_slow_ollama(self):
        self.o.add("a:1", BIG)
        self.o.models = lambda: time.sleep(5)
        t0 = time.time()
        with mock.patch.object(ma, "OLLAMA_WAIT", 0.3):
            self.held(ma.OLLAMA_CLOSED)
        self.assertLess(time.time() - t0, 4)

    def test_store_unreadable_after_the_delete(self):
        self.o.add("a:1", BIG)
        it = self.rows()["a:1"]
        delete = self.o.delete

        def and_break(name):
            delete(name)
            put(os.path.join(self.o.root, "manifests-v2", "ollama.com", "library", "bad", "1"), 5)
        with mock.patch.object(self.o, "delete", and_break):
            self.assertEqual(self.execute(it), (False, "Ollama said it removed a:1, but that couldn't be checked"))

    def test_loaded_model(self):
        self.o.add("a:1", BIG)
        self.o.add("b:1", OTHER)
        it = self.rows()["a:1"]
        self.o.in_use = {"a:1"}
        d = self.rows()
        self.assertEqual((d["a:1"].tier, d["a:1"].note),
                         (core.PROTECTED, "In use now. Stop it with `ollama stop a:1`"))
        self.assertEqual(d["b:1"].tier, core.CAUTION)
        self.assertFalse(self.execute(it)[0])

    def test_quits_between_two_deletes(self):
        self.o.add("a:1", BIG)
        self.o.add("b:1", OTHER)
        d = self.rows()
        self.assertTrue(self.execute(d["a:1"])[0])
        self.o.fail = ConnectionRefusedError()
        ok, msg = self.execute(d["b:1"])
        self.assertFalse(ok)
        self.assertIn(ma.OLLAMA_CLOSED, msg)

    def test_success_only_when_the_name_is_gone(self):
        self.o.add("a:1", BIG)
        it = self.rows()["a:1"]
        with mock.patch.object(self.o, "delete", lambda name: None):
            ok, msg = self.execute(it)
        self.assertFalse(ok)
        self.assertIn("a:1", msg)

    def test_symlinked_store(self):
        self.o.add("a:1", BIG)
        os.rename(self.P(".ollama"), os.path.join(self.base, "disk2"))
        os.symlink(os.path.join(self.base, "disk2"), self.P(".ollama"))
        self.assertEqual(self.rows(), {})
        self.assertEqual(self.res.ollama_bytes, 0)

    def test_small_models_not_listed(self):
        self.o.add("cloud:1", SMALL)
        self.assertEqual(self.rows(), {})


class ReportTests(ModelAppCase):
    def setUp(self):
        super().setUp()
        self.o = FakeOllama(self.home)
        self.o.add("a:1", BIG)
        self.o.add("copy:1", BIG)
        self.d = self.scan(ollama=self.o)

    def test_map_counts_each_stored_file_once(self):
        import devclean_report as report
        seg = {s["id"]: s for s in report.disk_map(self.res, {})}["models"]
        self.assertEqual(seg["bytes"], self.res.ollama_bytes)
        self.assertGreater(seg["bytes"], 12 * MB)
        self.assertLess(seg["reclaimable"], MB)
        rows = {r["id"]: r for r in report.build_rows(self.res.items, self.home)}
        self.assertGreater(rows["ollama:a:1"]["shared"], 12 * MB)
        self.assertEqual(rows["ollama:a:1"]["segment"], "models")

    def test_growth_compares_one_total(self):
        import devclean_growth as growth
        old = growth.snapshot(self.res, self.cfg, [], 1_000_000)
        self.o.delete("copy:1")
        self.scan(ollama=self.o)                    # a:1 alone now "frees" all of it
        new = growth.snapshot(self.res, self.cfg, [], 1_000_000 + 9 * 86400)
        with mock.patch.object(growth, "MIN_GROWTH", MB):
            self.assertEqual(growth.compare(new, [old], [], 1_000_000 + 9 * 86400)["rows"], [])
            self.o.add("b:1", OTHER)
            self.scan(ollama=self.o)
            new = growth.snapshot(self.res, self.cfg, [], 1_000_000 + 9 * 86400)
            (row,) = growth.compare(new, [old], [], 1_000_000 + 9 * 86400)["rows"]
            self.assertEqual((row["key"], row["label"], row["new"]), ("segment:models", "Ollama models", False))
            self.assertAlmostEqual(row["delta"], 11 * MB, delta=100_000)
            old["unmeasured"].append("Ollama")
            self.assertEqual(growth.compare(new, [old], [], 1_000_000 + 9 * 86400)["rows"], [])

    def test_demo_ollama_never_deletes(self):
        import devclean_ui as ui
        fake = ui.FakeOllama(self.cfg, "copy:1")
        d = self.scan(ollama=fake)
        self.assertEqual((d["ollama:a:1"].tier, d["ollama:copy:1"].tier), (core.CAUTION, core.PROTECTED))
        self.assertFalse(core.execute_item(d["ollama:a:1"], self.cfg, env=core.Env.fake(ollama=fake))[0])
        self.assertIn("a:1", self.scan(ollama=self.o)["ollama:a:1"].label)
        with mock.patch("sys.stderr"), self.assertRaises(SystemExit):
            ui.main(["--fake-ollama", ""])


class ClientTests(unittest.TestCase):
    ME = os.getuid()

    def owner(self, out, code=0):
        def run(argv, **kw):
            self.argv = argv
            return subprocess.CompletedProcess(argv, code, out, "")
        return ma.OllamaClient(run=run).owner_ok()

    def test_owner(self):
        me = self.ME
        one = f"p33608\ncollama\nu{me}\nf4\nn127.0.0.1:11434\n"
        self.assertTrue(self.owner(one))
        self.assertEqual(self.argv, ["/usr/sbin/lsof", "-nP", "-iTCP:11434", "-sTCP:LISTEN", "-Fpcun"])
        self.assertTrue(self.owner(f"p1\ncollama\nu{me}\nf4\nn*:11434\nf5\nn[::1]:11434\n"))
        for bad in ("", f"p1\ncssh\nu{me}\nf4\nn127.0.0.1:11434\n", f"p1\nccom.docke\nu{me}\nf4\nn*:11434\n",
                    f"p1\ncollama\nu{me + 1}\nf4\nn*:11434\n", one + f"p2\ncssh\nu{me}\nf4\nn[::1]:11434\n",
                    f"p1\ncollama\nf4\nn*:11434\n"):
            self.assertFalse(self.owner(bad), bad)
        self.assertFalse(self.owner(one, code=1))

    def client(self, answers):
        """A client whose connection gives (status, body) per "METHOD path"."""
        self.sent = []
        case = self

        class Conn:
            def __init__(self, host, port, timeout):
                case.sent.append((host, port, timeout))

            def request(self, method, path, body=None, headers={}):
                case.sent.append((method, path, body))
                self.answer = answers[f"{method} {path}"]

            def getresponse(self):
                status, body = self.answer
                return mock.Mock(status=status, read=lambda n=-1: body)

            def close(self):
                pass
        return ma.OllamaClient(connection=Conn)

    def test_models_and_loaded(self):
        body = json.dumps({"models": [
            {"name": "a:1", "digest": "ab" * 32, "modified_at": "2026-12-25T20:34:48.675625785+01:00"},
            {"name": "b:1", "digest": "cd" * 32, "modified_at": "2026-12-25T19:34:48Z"}]}).encode()
        c = self.client({"GET /api/tags": (200, body), "GET /api/ps": (200, b'{"models":[{"name":"a:1"}]}')})
        self.assertEqual(c.models(), {"a:1": ("ab" * 32, 1798227288675625), "b:1": ("cd" * 32, 1798227288000000)})
        self.assertEqual(c.loaded(), {"a:1"})
        self.assertEqual(self.sent[0], ("127.0.0.1", 11434, 2))

    def test_nonsense_raises(self):
        for answer in ((500, b"{}"), (200, b"<html>"), (200, b"[]"), (200, b'{"models":[{}]}'), (200, b'{"models":null}')):
            with self.assertRaises(Exception):
                self.client({"GET /api/tags": answer}).models()

    def test_blob_path(self):
        def ask(text):
            return self.client({"POST /api/show": (200, json.dumps({"modelfile": text}).encode())}).blob_path("a:1")
        head = "# To build a new Modelfile based on this, replace FROM with:\n# FROM a:1\n"
        self.assertEqual(ask(head + "FROM /x y/blobs/sha256-1\nSYSTEM FROM /tmp/evil\n"), "/x y/blobs/sha256-1")
        # The model's own text comes later and may hold anything.
        self.assertEqual(ask(head + "FROM /a/blobs/1\nLICENSE \"\"\"\nFROM /b/blobs/2\n\"\"\""), "/a/blobs/1")
        for none in (head + "FROM a:1\nFROM /b/blobs/2", head, ""):
            self.assertIsNone(ask(none))
        self.assertEqual(self.sent[1], ("POST", "/api/show", '{"model": "a:1"}'))

    def test_delete(self):
        c = self.client({"DELETE /api/delete": (200, b"")})
        c.delete('odd "name":1')
        self.assertEqual(self.sent, [("127.0.0.1", 11434, 60),
                                     ("DELETE", "/api/delete", json.dumps({"model": 'odd "name":1'}))])
        with self.assertRaises(OSError):
            self.client({"DELETE /api/delete": (404, b'{"error":"model not found"}')}).delete("a:1")


if __name__ == "__main__":
    unittest.main()
