"""Forgotten AI models: Hugging Face entries and large model files. Fixture homes in temp
dirs only: never the real ~/.cache or real project folders."""

import dataclasses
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
import devclean_models as models  # noqa: E402
from test_devclean import cfg_for, write  # noqa: E402
from test_general import _with_flags  # noqa: E402

MB = 1024 ** 2
FLUX = "models--black-forest-labs--flux-3-image-klein"


def hf_entry(parent, name, nbytes):
    """A Hugging Face cache entry: one blob of `nbytes` real bytes, and a snapshot symlink."""
    entry = os.path.join(parent, name)
    blob = os.path.join(entry, "blobs", "0123456789abcdef")
    os.makedirs(os.path.dirname(blob), exist_ok=True)
    with open(blob, "wb") as f:
        f.write(b"x" * nbytes)
        f.flush()
        os.fsync(f.fileno())
    snap = os.path.join(entry, "snapshots", "rev1")
    os.makedirs(snap, exist_ok=True)
    os.symlink(blob, os.path.join(snap, "model.safetensors"))
    return entry


def sparse(path, size):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb"):
        pass
    os.truncate(path, size)
    return path


class ModelsBase(unittest.TestCase):
    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, True)
        self.projects = os.path.join(self.home, "Documents", "Projects")
        self.art = os.path.join(self.projects, "art")
        os.makedirs(self.art)
        self.cfg = cfg_for(self.home)
        self.assertEqual(self.cfg.project_roots, (self.projects,))
        self.env = core.Env.fake(last_used=lambda p: None)

    def scan(self, cfg=None, env=None):
        return models.scan_models(cfg or self.cfg, env or self.env)

    def keys(self, items, prefix):
        return [it.key for it in items if it.key.startswith(prefix)]


class FinderTests(ModelsBase):
    def test_hf_entry_in_project_listed(self):
        entry = hf_entry(os.path.join(self.art, "hf", "hub"), FLUX, 11 * MB)
        self.assertGreaterEqual(core.du_bytes(entry), models.HF_MIN_SIZE)
        items = self.scan()
        self.assertEqual(len(items), 1)
        it = items[0]
        self.assertEqual(it.label, "black-forest-labs/flux-3-image-klein")
        self.assertEqual(it.key, "hfmodel:Documents/Projects/art/hf/hub/" + FLUX)
        self.assertEqual(it.category, models.CATEGORY)
        self.assertEqual(it.tier, core.CAUTION)
        self.assertEqual(it.kind, "path")
        self.assertEqual(it.path, entry)
        self.assertEqual(it.note, "art")
        self.assertIs(it.preselect, False)
        self.assertIsNone(it.project)
        self.assertNotIn("project_dir", it.meta)
        self.assertGreaterEqual(it.size, 11 * MB)
        self.assertEqual(self.keys(items, "modelfile:"), [])

    def test_hf_entry_below_floor_not_listed(self):
        hf_entry(os.path.join(self.art, "hf", "hub"), FLUX, 1024)
        self.assertEqual(self.scan(), [])

    def test_hf_labels(self):
        self.assertEqual(models.hf_label("models--a--b"), "a/b")
        self.assertEqual(models.hf_label("datasets--a--b"), "dataset a/b")
        self.assertEqual(models.hf_label("spaces--a--b"), "space a/b")
        self.assertEqual(models.hf_label("models--gpt2"), "gpt2")

    def test_name_only_folder_is_not_an_entry(self):
        folder = os.path.join(self.art, "models--x")
        f = sparse(os.path.join(folder, "w.safetensors"), 600 * MB)
        self.assertFalse(models.is_hf_entry(folder))
        items = self.scan()
        self.assertEqual(self.keys(items, "hfmodel:"), [])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].key, "modelfile:Documents/Projects/art/models--x/w.safetensors")
        self.assertEqual(items[0].label, "art/models--x/w.safetensors")
        self.assertEqual(items[0].path, f)

    def test_loose_file_threshold_and_exts(self):
        d = os.path.join(self.art, "models")
        a = sparse(os.path.join(d, "a.gguf"), 600 * MB)
        b = sparse(os.path.join(d, "b.GGUF"), 600 * MB)
        sparse(os.path.join(d, "c.bin"), 600 * MB)
        sparse(os.path.join(d, "d.onnx"), core.LARGE_MIN_SIZE)
        items = {it.path: it for it in self.scan()}
        self.assertEqual(set(items), {a, b})
        it = items[a]
        self.assertEqual(it.tier, core.REVIEW)
        self.assertEqual(it.kind, "trash")
        self.assertEqual(it.note, "art")
        self.assertEqual(it.size, 600 * MB)
        self.assertEqual(it.category, models.CATEGORY)
        self.assertIs(it.preselect, False)
        self.assertIsNone(it.project)
        st = os.lstat(a)
        self.assertEqual(it.meta["st_ino"], st.st_ino)
        self.assertEqual(it.meta["st_size"], st.st_size)
        self.assertEqual(it.meta["st_mtime"], st.st_mtime)
        self.assertEqual(it.meta["age_from"], "downloaded")
        self.assertNotIn("project_dir", it.meta)

    def test_files_inside_entry_not_loose(self):
        entry = hf_entry(os.path.join(self.art, "hf", "hub"), FLUX, 11 * MB)
        sparse(os.path.join(entry, "snapshots", "rev1", "x.safetensors"), 600 * MB)
        items = self.scan()
        self.assertEqual([it.key for it in items],
                         ["hfmodel:Documents/Projects/art/hf/hub/" + FLUX])

    def test_cache_hub_entries_listed(self):
        hf = os.path.join(self.home, ".cache", "huggingface")
        entry = hf_entry(os.path.join(hf, "hub"), "models--a--b", 11 * MB)
        token = os.path.join(hf, "token")
        write(token, "hf_secret")
        items = self.scan()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].key, "hfmodel:.cache/huggingface/hub/models--a--b")
        self.assertEqual(items[0].path, entry)
        self.assertEqual(items[0].note, "Hugging Face cache")
        with open(token) as f:
            self.assertEqual(f.read(), "hf_secret")
        for it in items:
            self.assertFalse(core.is_within(token, it.path))

    def test_cache_hub_symlinked_is_skipped(self):
        outside = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside, True)
        hf_entry(os.path.join(outside, "hub"), "models--a--b", 11 * MB)
        os.makedirs(os.path.join(self.home, ".cache", "huggingface"))
        os.symlink(os.path.join(outside, "hub"),
                   os.path.join(self.home, ".cache", "huggingface", "hub"))
        self.assertEqual(models.scan_cache_hub(self.cfg, self.env, set()), [])

    def test_overlapping_roots_list_once(self):
        hf_entry(os.path.join(self.art, "hf", "hub"), FLUX, 11 * MB)
        cfg = core.Config(home=self.home, project_roots=(self.projects, self.art))
        self.assertEqual(cfg.project_roots, (self.projects, self.art))
        items = self.scan(cfg=cfg)
        self.assertEqual(len(self.keys(items, "hfmodel:")), 1)
        self.assertEqual(len(items), 1)

    def test_symlinked_parent_not_listed(self):
        outside = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside, True)
        entry = hf_entry(os.path.join(outside, "hub"), FLUX, 11 * MB)
        self.assertTrue(models.is_hf_entry(entry))
        sparse(os.path.join(outside, "w.gguf"), 600 * MB)
        os.symlink(outside, os.path.join(self.art, "link"))
        self.assertEqual(self.scan(), [])

    def test_age_downloaded_vs_used(self):
        entry = hf_entry(os.path.join(self.art, "hf", "hub"), FLUX, 11 * MB)
        blob = os.path.join(entry, "blobs", "0123456789abcdef")
        blob_mtime = 1_700_000_000
        os.utime(blob, (blob_mtime, blob_mtime))
        [it] = self.scan()
        self.assertEqual(it.meta["age_from"], "downloaded")
        self.assertEqual(it.mtime, blob_mtime)

        env = core.Env.fake(last_used=lambda p: blob_mtime + 86400)
        [it] = self.scan(env=env)
        self.assertEqual(it.meta["age_from"], "used")
        self.assertEqual(it.mtime, blob_mtime + 86400)

    def test_find_projects_visit_sees_every_dir(self):
        hf_dir = os.path.join(self.art, "hf")
        os.makedirs(hf_dir)
        web = os.path.join(self.projects, "web")
        write(os.path.join(web, "package.json"), "{}")
        write(os.path.join(web, "node_modules", "dep", "index.js"), "x")
        calls = []
        found = list(core.find_projects(self.projects,
                                        visit=lambda dp, dn, fn: calls.append(dp)))
        self.assertEqual(found, [(web, False, True)])
        self.assertIn(hf_dir, calls)
        self.assertIn(self.projects, calls)
        self.assertFalse([c for c in calls if "node_modules" in c.split(os.sep)])


class WiringTests(ModelsBase):
    """The full scan, the delete check (validate_item / validate_path / validate_trash) and
    the one-path rescan."""

    def full_scan(self, cfg=None):
        return core.scan(cfg or self.cfg, core.NoSimctl(), xcode_check=lambda: False,
                         env=self.env)

    def by_key(self, res):
        return {i.key: i for i in res.items}

    def project_entry(self, nbytes=11 * MB):
        return hf_entry(os.path.join(self.art, "hf", "hub"), FLUX, nbytes)

    def hub_entry(self, name="models--a--b", nbytes=11 * MB):
        return hf_entry(os.path.join(self.home, ".cache", "huggingface", "hub"), name, nbytes)

    def outside_dir(self):
        d = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        return d

    def test_scan_includes_models_unticked(self):
        self.project_entry()
        self.hub_entry()
        d = self.by_key(self.full_scan())
        for key in ("hfmodel:Documents/Projects/art/hf/hub/" + FLUX,
                    "hfmodel:.cache/huggingface/hub/models--a--b"):
            it = d[key]
            self.assertTrue(it.offerable, key)
            self.assertIs(it.preselect, False, key)
            self.assertNotEqual(it.tier, core.PROTECTED, key)
            self.assertEqual((it.tier, it.kind, it.category), (core.CAUTION, "path", models.CATEGORY))
        # The hub entry is its own row: the leftover row has nothing left to delete.
        self.assertNotIn("dotcache:huggingface", d)

    def test_scan_includes_model_file_unticked(self):
        f = sparse(os.path.join(self.art, "w.gguf"), 600 * MB)
        it = self.by_key(self.full_scan())["modelfile:Documents/Projects/art/w.gguf"]
        self.assertEqual((it.path, it.tier, it.kind, it.preselect), (f, core.REVIEW, "trash", False))
        self.assertEqual(it.size, 600 * MB)

    def test_validate_item_accepts_fresh_hf_entry(self):
        self.project_entry()
        self.hub_entry()
        d = self.by_key(self.full_scan())
        for key in ("hfmodel:Documents/Projects/art/hf/hub/" + FLUX,
                    "hfmodel:.cache/huggingface/hub/models--a--b"):
            core.validate_item(d[key], self.cfg, env=self.env)

    def test_execute_deletes_hf_entry_in_fixture(self):
        entry = self.project_entry()
        locks = os.path.join(self.art, "hf", "hub", ".locks")
        write(os.path.join(locks, FLUX, "x.lock"), "")
        it = self.by_key(self.full_scan())["hfmodel:Documents/Projects/art/hf/hub/" + FLUX]
        ok, msg = core.execute_item(it, self.cfg, runner=core.fixture_runner, env=self.env)
        self.assertTrue(ok, msg)
        self.assertFalse(os.path.exists(entry))
        self.assertTrue(os.path.isdir(locks))

    def test_execute_deletes_hub_entry_keeps_login(self):
        entry = self.hub_entry()
        hf = os.path.join(self.home, ".cache", "huggingface")
        write(os.path.join(hf, "token"), "hf_secret")
        write(os.path.join(hf, "hub", ".locks", "models--a--b", "x.lock"), "")
        it = self.by_key(self.full_scan())["hfmodel:.cache/huggingface/hub/models--a--b"]
        ok, msg = core.execute_item(it, self.cfg, runner=core.fixture_runner, env=self.env)
        self.assertTrue(ok, msg)
        self.assertFalse(os.path.exists(entry))
        self.assertTrue(os.path.isfile(os.path.join(hf, "token")))
        self.assertTrue(os.path.isdir(os.path.join(hf, "hub", ".locks")))

    def test_validate_path_refuses_symlinked_chain(self):
        outside = self.outside_dir()
        hf_entry(os.path.join(outside, "hub"), FLUX, 11 * MB)
        os.symlink(outside, os.path.join(self.art, "link"))
        via_link = os.path.join(self.art, "link", "hub", FLUX)
        self.assertTrue(models.is_hf_entry(via_link))
        with self.assertRaises(core.UnsafeTarget):
            core.validate_path(via_link, self.cfg)
        # The model module's own chain check refuses it too, not only realpath != path.
        self.assertIsNone(models.project_chain(self.cfg, via_link))
        self.assertFalse(models.allowed_path(via_link, self.cfg))
        self.assertEqual(models.rescan("hfmodel:Documents/Projects/art/link/hub/" + FLUX,
                                       self.cfg, self.env), [])
        # A plain project folder is not an entry.
        plain = os.path.join(self.art, "hf")
        write(os.path.join(plain, "notes.txt"), "x")
        with self.assertRaises(core.UnsafeTarget):
            core.validate_path(plain, self.cfg)
        self.assertFalse(models.allowed_path(plain, self.cfg))

    def test_symlinked_hub_refused(self):
        outside = self.outside_dir()
        hf_entry(os.path.join(outside, "hub"), "models--a--b", 11 * MB)
        hf = os.path.join(self.home, ".cache", "huggingface")
        os.makedirs(hf)
        os.symlink(os.path.join(outside, "hub"), os.path.join(hf, "hub"))
        path = os.path.join(hf, "hub", "models--a--b")
        with self.assertRaises(core.UnsafeTarget):
            core.validate_path(path, self.cfg)
        self.assertFalse(models.allowed_path(path, self.cfg))
        self.assertEqual(models.rescan("hfmodel:.cache/huggingface/hub/models--a--b",
                                       self.cfg, self.env), [])

    def test_entry_directly_in_root_refused(self):
        # A root outside ~/Documents: the rule 1 branch doesn't apply (parent is the root),
        # so this reaches the hub rule, which must refuse it.
        code = os.path.join(self.home, "code")
        os.makedirs(code)
        cfg = core.Config(home=self.home, project_roots=(code,))
        self.assertEqual(cfg.project_roots, (code,))
        entry = hf_entry(code, FLUX, 11 * MB)
        self.assertEqual(models.scan_models(cfg, self.env), [])
        self.assertIsNone(models.project_chain(cfg, entry))
        self.assertFalse(models.allowed_path(entry, cfg))
        with self.assertRaises(core.UnsafeTarget):
            core.validate_path(entry, cfg)
        self.assertEqual(models.rescan("hfmodel:code/" + FLUX, cfg, self.env), [])
        # One folder down it is listed and deletable.
        entry2 = hf_entry(os.path.join(code, "proj"), FLUX, 11 * MB)
        self.assertEqual(core.validate_path(entry2, cfg), entry2)
        self.assertEqual(models.project_chain(cfg, entry2), (code, "proj"))

    def test_file_directly_in_root_allowed(self):
        f = sparse(os.path.join(self.projects, "w.gguf"), 600 * MB)
        self.assertEqual(models.project_chain(self.cfg, f), (self.projects, ""))
        [it] = models.rescan("modelfile:Documents/Projects/w.gguf", self.cfg, self.env)
        self.assertEqual((it.path, it.note), (f, ""))

    def test_project_entry_not_in_cache_or_trash(self):
        # A project root can't hold ~/.cache, but a path inside ~/.cache never comes from a
        # project root, and the chain refuses ~/.Trash and ~/.cache outright.
        for rel in (".cache/x", ".Trash/x"):
            entry = hf_entry(os.path.join(self.home, rel), FLUX, 11 * MB)
            self.assertIsNone(models.project_chain(self.cfg, entry), rel)

    def test_modelfile_replaced_after_scan_refused(self):
        f = sparse(os.path.join(self.art, "models", "w.safetensors"), 600 * MB)
        it = self.by_key(self.full_scan())["modelfile:Documents/Projects/art/models/w.safetensors"]
        os.remove(f)
        sparse(f, 600 * MB)
        with self.assertRaises(core.UnsafeTarget) as cm:
            core.validate_item(it, self.cfg, env=self.env)
        self.assertEqual(str(cm.exception), core.SITUATION_CHANGED)

    def test_modelfile_rewritten_after_scan_refused(self):
        f = sparse(os.path.join(self.art, "models", "w.safetensors"), 600 * MB)
        it = self.by_key(self.full_scan())["modelfile:Documents/Projects/art/models/w.safetensors"]
        os.utime(f, (1_700_000_000, 1_700_000_000))
        with self.assertRaises(core.UnsafeTarget) as cm:
            core.validate_item(it, self.cfg, env=self.env)
        self.assertEqual(str(cm.exception), core.SITUATION_CHANGED)

    def test_modelfile_validates_and_trash_gate_passes(self):
        sparse(os.path.join(self.art, "models", "w.safetensors"), 600 * MB)
        it = self.by_key(self.full_scan())["modelfile:Documents/Projects/art/models/w.safetensors"]
        core.validate_item(it, self.cfg, env=self.env)
        core.validate_trash(it, self.cfg, self.env, 0)
        models.validate_file(it, self.cfg)

    def test_validate_file_refusals(self):
        f = sparse(os.path.join(self.art, "models", "w.safetensors"), 600 * MB)
        it = self.by_key(self.full_scan())["modelfile:Documents/Projects/art/models/w.safetensors"]
        # A forged item pointing elsewhere: not the file its key names.
        other = sparse(os.path.join(self.art, "other.gguf"), 600 * MB)
        forged = dataclasses.replace(it, path=other)
        with self.assertRaises(core.UnsafeTarget):
            models.validate_file(forged, self.cfg)
        # A file that isn't a model or isn't big enough, even with matching meta.
        for name, size in (("w.bin", 600 * MB), ("small.gguf", models.MODEL_FILE_MIN_SIZE)):
            p = sparse(os.path.join(self.art, name), size)
            st = os.lstat(p)
            fake = dataclasses.replace(it, path=p, key="modelfile:" + os.path.relpath(p, self.home),
                                       meta={"st_ino": st.st_ino, "st_size": st.st_size,
                                             "st_mtime": st.st_mtime})
            with self.assertRaises(core.UnsafeTarget, msg=name):
                models.validate_file(fake, self.cfg)
        # Gone: refused.
        os.remove(f)
        with self.assertRaises(core.UnsafeTarget):
            models.validate_file(it, self.cfg)

    def test_modelfile_finder_trash_refused(self):
        sparse(os.path.join(self.art, "w.gguf"), 600 * MB)
        it = self.by_key(self.full_scan())["modelfile:Documents/Projects/art/w.gguf"]
        it.kind = "finder-trash"
        with self.assertRaises(core.UnsafeTarget):
            core.validate_trash(it, self.cfg, self.env, 0)

    def test_hf_entry_shrunk_below_floor_is_situation_changed(self):
        entry = self.project_entry()
        it = self.by_key(self.full_scan())["hfmodel:Documents/Projects/art/hf/hub/" + FLUX]
        blob = os.path.join(entry, "blobs", "0123456789abcdef")
        os.remove(blob)
        with open(blob, "wb") as f:
            f.write(b"x" * 1024)
        with self.assertRaises(core.UnsafeTarget) as cm:
            core.validate_item(it, self.cfg, env=self.env)
        self.assertEqual(str(cm.exception), core.SITUATION_CHANGED)

    def test_hf_entry_gone_is_gone(self):
        entry = self.project_entry()
        it = self.by_key(self.full_scan())["hfmodel:Documents/Projects/art/hf/hub/" + FLUX]
        shutil.rmtree(entry)
        with self.assertRaises(core.UnsafeTarget) as cm:
            core.validate_item(it, self.cfg, env=self.env)
        self.assertIn("gone", str(cm.exception))

    def test_rescan_rejects_pruned_and_deep_paths(self):
        hf_entry(os.path.join(self.art, "node_modules", "x"), "models--a--b", 11 * MB)
        self.assertEqual(models.rescan("hfmodel:Documents/Projects/art/node_modules/x/models--a--b",
                                       self.cfg, self.env), [])
        # Parent at depth MAX_PROJECT_DEPTH is walked; one deeper is not.
        ok_parent = os.path.join(self.projects, *["d"] * core.MAX_PROJECT_DEPTH)
        deep_parent = os.path.join(ok_parent, "e")
        hf_entry(ok_parent, "models--ok--x", 11 * MB)
        hf_entry(deep_parent, "models--deep--x", 11 * MB)
        listed = self.keys(self.scan(), "hfmodel:")
        ok_key = "hfmodel:" + os.path.relpath(os.path.join(ok_parent, "models--ok--x"), self.home)
        deep_key = "hfmodel:" + os.path.relpath(os.path.join(deep_parent, "models--deep--x"),
                                                self.home)
        self.assertEqual(listed, [ok_key])
        self.assertEqual([i.key for i in models.rescan(ok_key, self.cfg, self.env)], [ok_key])
        self.assertEqual(models.rescan(deep_key, self.cfg, self.env), [])
        with self.assertRaises(core.UnsafeTarget):
            core.validate_path(os.path.join(deep_parent, "models--deep--x"), self.cfg)

    def test_case_variant_of_pruned_folder_refused(self):
        # The data volume is case-insensitive: Node_Modules opens node_modules, which the
        # walk prunes. The gate must not reach through it with another spelling.
        hf_entry(os.path.join(self.art, "node_modules", "x"), "models--a--b", 11 * MB)
        sparse(os.path.join(self.art, "node_modules", "w.gguf"), 600 * MB)
        variant = os.path.join(self.art, "Node_Modules", "x", "models--a--b")
        self.assertEqual(models.rescan("hfmodel:" + os.path.relpath(variant, self.home),
                                       self.cfg, self.env), [])
        self.assertIsNone(models.project_chain(self.cfg, variant))
        self.assertEqual(models.rescan("modelfile:Documents/Projects/art/Node_Modules/w.gguf",
                                       self.cfg, self.env), [])
        with self.assertRaises(core.UnsafeTarget):
            core.validate_path(variant, self.cfg)
        self.assertEqual(self.scan(), [])

    def test_rescan_rejects_inside_entry_and_bad_keys(self):
        entry = self.project_entry()
        inner = sparse(os.path.join(entry, "blobs", "w.safetensors"), 600 * MB)
        key = "modelfile:" + os.path.relpath(inner, self.home)
        self.assertEqual(models.rescan(key, self.cfg, self.env), [])
        nested = hf_entry(os.path.join(entry, "blobs"), "models--n--x", 11 * MB)
        self.assertIsNone(models.project_chain(self.cfg, nested))
        for key in ("hfmodel:Documents/Projects/art/../art/hf/hub/" + FLUX,
                    "hfmodel:" + entry,                     # absolute: join drops home
                    "hfmodel:", "modelfile:", "other:Documents/Projects/art/hf/hub/" + FLUX,
                    # the right path under the wrong kind
                    "modelfile:Documents/Projects/art/hf/hub/" + FLUX):
            self.assertEqual(models.rescan(key, self.cfg, self.env), [], key)
        self.assertEqual(len(models.rescan("hfmodel:Documents/Projects/art/hf/hub/" + FLUX,
                                           self.cfg, self.env)), 1)

    def test_rescan_of_hub_entry(self):
        entry = self.hub_entry()
        [it] = models.rescan("hfmodel:.cache/huggingface/hub/models--a--b", self.cfg, self.env)
        self.assertEqual((it.path, it.note), (entry, models.HF_CACHE_WHERE))

    def test_overlapping_roots_gate_and_rescan(self):
        entry = self.project_entry()
        cfg = core.Config(home=self.home, project_roots=(self.projects, self.art))
        d = self.by_key(self.full_scan(cfg))
        key = "hfmodel:Documents/Projects/art/hf/hub/" + FLUX
        self.assertTrue(d[key].offerable)
        core.validate_item(d[key], cfg, env=self.env)
        self.assertEqual(models.project_chain(cfg, entry), (self.projects, "art"))

    def test_nested_root_entry_directly_in_inner_root_not_listed(self):
        # Roots Projects and Projects/art: an entry directly in art is reachable from the
        # outer root, but it sits directly in a root (the inner one), so it is never listed
        # and never deletable, under ~/Documents or not.
        entry = hf_entry(self.art, FLUX, 11 * MB)
        cfg = core.Config(home=self.home, project_roots=(self.projects, self.art))
        self.assertEqual(self.scan(cfg=cfg), [])
        self.assertNotIn("hfmodel:Documents/Projects/art/" + FLUX, self.by_key(self.full_scan(cfg)))
        self.assertFalse(models.allowed_path(entry, cfg))
        self.assertEqual(models.rescan("hfmodel:Documents/Projects/art/" + FLUX, cfg, self.env), [])
        with self.assertRaises(core.UnsafeTarget):
            core.validate_path(entry, cfg)

    def test_nested_root_outside_documents_same_rule(self):
        # The same nesting outside ~/Documents, where validate_path's ~/Documents refusal
        # doesn't apply: still not listed, not rescanned, not deletable.
        code = os.path.join(self.home, "code")
        inner = os.path.join(code, "art")
        os.makedirs(inner)
        cfg = core.Config(home=self.home, project_roots=(code, inner))
        self.assertEqual(cfg.project_roots, (code, inner))
        entry = hf_entry(inner, FLUX, 11 * MB)
        key = "hfmodel:code/art/" + FLUX
        self.assertEqual(models.scan_models(cfg, self.env), [])
        self.assertNotIn(key, self.by_key(self.full_scan(cfg)))
        self.assertFalse(models.allowed_path(entry, cfg))
        self.assertEqual(models.rescan(key, cfg, self.env), [])
        with self.assertRaises(core.UnsafeTarget):
            core.validate_path(entry, cfg)
        # With only the outer root, the same entry is one folder down: listed and deletable.
        outer = core.Config(home=self.home, project_roots=(code,))
        self.assertEqual(self.keys(models.scan_models(outer, self.env), "hfmodel:"), [key])
        self.assertEqual(core.validate_path(entry, outer), entry)

    # ---- an entry that changed after the scan (spec: "Rescan before delete")

    def test_hf_entry_gained_blob_after_scan_is_situation_changed(self):
        entry = self.project_entry()
        it = self.by_key(self.full_scan())["hfmodel:Documents/Projects/art/hf/hub/" + FLUX]
        with open(os.path.join(entry, "blobs", "fedcba9876543210"), "wb") as f:
            f.write(b"y" * MB)
        with self.assertRaises(core.UnsafeTarget) as cm:
            core.validate_item(it, self.cfg, env=self.env)
        self.assertEqual(str(cm.exception), core.SITUATION_CHANGED)
        ok, msg = core.execute_item(it, self.cfg, runner=core.fixture_runner, env=self.env)
        self.assertEqual((ok, msg), (False, "REFUSED: " + core.SITUATION_CHANGED))
        self.assertTrue(os.path.isdir(entry))

    def test_hf_entry_grown_with_older_blob_is_situation_changed(self):
        # The size alone: a blob older than the newest one leaves the date as it was.
        entry = self.project_entry()
        it = self.by_key(self.full_scan())["hfmodel:Documents/Projects/art/hf/hub/" + FLUX]
        older = os.path.join(entry, "blobs", "fedcba9876543210")
        with open(older, "wb") as f:
            f.write(b"y" * MB)
            f.flush()
            os.fsync(f.fileno())
        os.utime(older, (it.mtime - 3600, it.mtime - 3600))
        [fresh] = models.rescan(it.key, self.cfg, self.env)
        self.assertEqual(fresh.mtime, it.mtime)
        self.assertNotEqual(fresh.size, it.size)
        with self.assertRaises(core.UnsafeTarget) as cm:
            core.validate_item(it, self.cfg, env=self.env)
        self.assertEqual(str(cm.exception), core.SITUATION_CHANGED)

    def test_hf_entry_blob_rewritten_same_size_is_situation_changed(self):
        entry = self.project_entry()
        it = self.by_key(self.full_scan())["hfmodel:Documents/Projects/art/hf/hub/" + FLUX]
        blob = os.path.join(entry, "blobs", "0123456789abcdef")
        t = it.mtime + 3600
        os.utime(blob, (t, t))
        with self.assertRaises(core.UnsafeTarget) as cm:
            core.validate_item(it, self.cfg, env=self.env)
        self.assertEqual(str(cm.exception), core.SITUATION_CHANGED)

    def test_hf_entry_unknown_size_or_mtime_is_situation_changed(self):
        self.project_entry()
        it = self.by_key(self.full_scan())["hfmodel:Documents/Projects/art/hf/hub/" + FLUX]
        core.validate_item(it, self.cfg, env=self.env)
        for field in ("size", "mtime"):
            with self.assertRaises(core.UnsafeTarget, msg=field) as cm:
                core.validate_item(dataclasses.replace(it, **{field: None}), self.cfg, env=self.env)
            self.assertEqual(str(cm.exception), core.SITUATION_CHANGED)

    # ---- a model file goes to the helper, path and all

    def test_execute_modelfile_calls_helper_with_the_file(self):
        f = sparse(os.path.join(self.art, "models", "w.gguf"), 600 * MB)
        it = self.by_key(self.full_scan())["modelfile:Documents/Projects/art/models/w.gguf"]
        tools = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tools, True)
        rec = os.path.join(tools, "argv.txt")
        helper = os.path.join(tools, "recording-helper")
        with open(helper, "w") as fh:
            fh.write(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{rec}"\n')
        os.chmod(helper, 0o755)
        with mock.patch.dict(os.environ, {core.TRASH_HELPER_ENV: helper}):
            self.assertEqual(core.trash_helper(), helper)
            ok, msg = core.execute_item(it, self.cfg, core.NoSimctl(), runner=subprocess.run,
                                        env=self.env)
        self.assertTrue(ok, msg)
        with open(rec) as fh:
            self.assertEqual(fh.read().splitlines(), ["--home", self.cfg.home, f])
        self.assertTrue(os.path.isfile(f))   # the stub only records; nothing was moved

    def test_validate_file_refuses_cloud_only_file(self):
        f = sparse(os.path.join(self.art, "models", "w.gguf"), 600 * MB)
        it = self.by_key(self.full_scan())["modelfile:Documents/Projects/art/models/w.gguf"]
        models.validate_file(it, self.cfg)
        real = os.lstat

        def fake(p, *a, **k):
            st = real(p, *a, **k)
            return _with_flags(st, core.SF_DATALESS) if p == f else st
        with mock.patch.object(models.os, "lstat", fake):
            with self.assertRaisesRegex(core.UnsafeTarget, "cloud"):
                models.validate_file(it, self.cfg)


class CostTests(unittest.TestCase):
    TS = time.mktime((2026, 8, 1, 12, 0, 0, 0, 0, -1))

    def item(self, kind, age_from, mtime):
        key = "hfmodel:x/models--a--b" if kind == "path" else "modelfile:x/w.gguf"
        return core.Item(key=key, category=models.CATEGORY, label="a/b",
                         tier=core.CAUTION if kind == "path" else core.REVIEW, kind=kind,
                         path="/h/x", size=123 * MB, mtime=mtime, meta={"age_from": age_from})

    def test_cost_and_restore_text(self):
        hf = self.item("path", "downloaded", self.TS)
        self.assertEqual(core.cost_for(hf), (
            f"{core.human(hf.size)} DL",
            "Downloaded again the next time something uses it, which can take a long time. "
            "Downloaded 2026-08-01."))
        self.assertEqual(core.explain_for(hf, "/h")[1],
                         "Downloaded again the next time something uses it.")
        f = self.item("trash", "used", self.TS)
        self.assertEqual(core.cost_for(f),
                         ("TRASH", "Moved to the Trash. You can Put Back. Last used 2026-08-01."))
        self.assertEqual(core.explain_for(f, "/h")[1], core.DOWNLOAD_RESTORE)

    def test_no_age_sentence_without_a_date(self):
        for mt, af in ((None, "used"), (0, None), (self.TS, None)):
            self.assertEqual(models.age_sentence(self.item("trash", af, mt)), "")
        self.assertEqual(core.cost_for(self.item("trash", None, None)),
                         ("TRASH", "Moved to the Trash. You can Put Back."))


if __name__ == "__main__":
    unittest.main()
