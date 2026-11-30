"""Forgotten AI models: Hugging Face entries and large model files. Fixture homes in temp
dirs only: never the real ~/.cache or real project folders."""

import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import devclean_core as core  # noqa: E402
import devclean_models as models  # noqa: E402
from test_devclean import cfg_for, write  # noqa: E402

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


if __name__ == "__main__":
    unittest.main()
