"""Ollama and LM Studio models. Never contacts a real Ollama: fake clients only."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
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


if __name__ == "__main__":
    unittest.main()
