"""A scan says what it couldn't measure, so a later comparison doesn't call it growth."""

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

import devclean_brew as brew  # noqa: E402
import devclean_browsers as browsers  # noqa: E402
import devclean_core as core  # noqa: E402
import devclean_devtools as devtools  # noqa: E402
from test_devclean import cfg_for, fixture_sim, make_home  # noqa: E402

DF = "\n".join(json.dumps(r) for r in (
    {"Type": "Images", "Reclaimable": "1.2GB (50%)"}, {"Type": "Containers", "Reclaimable": "0B"},
    {"Type": "Build Cache", "Reclaimable": "1GB"}))
PROJECT_PREFIXES = {"flutter:", "web:", "pods:", "venv:", "projgradle:", "hfmodel:", "modelfile:"}


def docker(df=DF, df_code=0, du_code=0):
    def run(argv, **kw):
        if argv[:3] == ["docker", "buildx", "du"]:
            return subprocess.CompletedProcess(argv, du_code, "Reclaimable:\t512MB\n", "")
        return subprocess.CompletedProcess(argv, df_code, df, "")
    return run


def boom(*a, **kw):
    raise OSError("no")


class UnmeasuredTests(unittest.TestCase):
    def setUp(self):
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="devclean-unm-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        self.home = make_home(tmp)
        self.cfg = cfg_for(self.home)

    def scan(self, sim=None, **env):
        env.setdefault("docker", docker())
        return core.scan(self.cfg, sim or fixture_sim(), xcode_check=lambda: False,
                         env=core.Env.fake(**env))

    def unmeasured(self, **kw):
        return set(self.scan(**kw).unmeasured)

    def deny(self, rel):
        path = os.path.join(self.home, rel)
        os.makedirs(path, exist_ok=True)
        os.chmod(path, 0)
        self.addCleanup(os.chmod, path, 0o700)
        return path

    def brew(self):
        prefix = os.path.join(self.home, "hb")
        os.makedirs(os.path.join(prefix, "Cellar"))
        return brew.BrewRunner(path=prefix + "/bin/brew", prefix=prefix, run=boom, service_dirs=())

    def test_healthy_scan_is_fully_measured(self):
        self.assertEqual(self.scan().unmeasured, frozenset())

    def test_docker_missing(self):
        self.assertEqual(self.unmeasured(docker=None), {"Docker"})

    def test_docker_not_answering(self):
        for run in (docker(df_code=1), docker(df="[]"), docker(df="nonsense"), boom):
            self.assertEqual(self.unmeasured(docker=run), {"Docker"})

    def test_buildx_failed(self):
        self.assertEqual(self.unmeasured(docker=docker(du_code=1)), {"docker:builder"})

    def test_running_apps_unlisted(self):
        os.makedirs(os.path.join(self.home, "Library/Application Support/Google/Chrome"))
        app = os.path.join(self.cfg.app_roots[0], "Google Chrome.app", "Contents")
        os.makedirs(app)
        with open(os.path.join(app, "Info.plist"), "wb") as f:
            import plistlib
            plistlib.dump({"CFBundleIdentifier": "com.google.Chrome", "CFBundleName": "Google Chrome",
                           "CFBundlePackageType": "APPL"}, f)
        self.assertEqual(self.unmeasured(running_apps=boom), {"App cache", "Browser", "Applications"})

    def test_caches_folder_unreadable(self):
        self.deny("Library/Caches")
        self.assertIn("App cache", self.unmeasured())

    def test_locked_browser(self):
        self.deny("Library/Application Support/Google/Chrome")
        with mock.patch.object(core._apps(), "installed_names",
                               return_value={"com.google.chrome": "Google Chrome"}):
            self.assertEqual(self.unmeasured(), {"browser:com.google.Chrome:"})

    def test_homebrew_unreadable(self):
        self.assertEqual(self.unmeasured(brew=self.brew()), {"Homebrew"})

    def test_no_homebrew_is_measured(self):
        self.assertNotIn("Homebrew", self.unmeasured(brew=None))

    def test_project_folder_unreadable(self):
        self.deny("Documents/Projects/secret")
        self.assertEqual(self.unmeasured(), PROJECT_PREFIXES)

    def test_simctl_failed(self):
        sim = fixture_sim()
        sim.list_all = boom
        self.assertEqual(self.unmeasured(sim=sim), {"Simulator"})

    def test_no_simctl(self):
        self.assertEqual(self.unmeasured(sim=core.NoSimctl()), {"Simulator"})

    def test_temp_deadline(self):
        os.makedirs(os.path.join(self.cfg.tmp_root, "old"))
        with mock.patch.object(devtools, "TMP_SCAN_DEADLINE", -1):
            self.assertEqual(self.unmeasured(), {"Temp"})

    def test_unreadable_folder_by_key(self):
        self.deny("Downloads")
        self.assertEqual(self.unmeasured(), {"downloads"})
        self.deny(".npm/_cacache")
        self.assertEqual(self.unmeasured(), {"downloads", "npm-cache"})


    def test_unreadable_parent_folders(self):
        for rel, want in ((".cache/huggingface/hub", {"hfmodel:"}),
                          (".cache/huggingface", {"hfmodel:", "dotcache:huggingface"}),
                          (".cache", {"hfmodel:", "dotcache:", "dotcache:huggingface"}),
                          ("Library/Application Support/MobileSync", {"ios-backups"}),
                          ("Library/Developer/Xcode/Archives", {"archive:"}),
                          ("fvm/versions", {"fvm:"})):
            path = self.deny(rel)
            try:
                got = self.unmeasured()
            finally:
                os.chmod(path, 0o700)
            self.assertLessEqual(want, got, rel)
        self.assertEqual(self.unmeasured(), set())


    def test_one_unreadable_folder_does_not_fail_the_scan(self):
        sdk = os.path.relpath(self.cfg.android_sdk, self.home)
        for rel, want in ((".gradle/caches", {"gradle:", "gradle-modules"}),
                          (".gradle/wrapper/dists", {"gradlewrap:"}),
                          (".gradle/jdks", {"gradlejdk:", "gradle-jdk-archives"}),
                          ("Library/Developer/Xcode/iOS DeviceSupport", {"devsupport:"}),
                          (sdk + "/system-images", {"android:"}),
                          (sdk + "/system-images/android-36", set()),
                          (sdk + "/system-images/android-36/google_apis", set()),
                          (sdk + "/ndk", {"ndk:"}),
                          ("fvm/versions", {"fvm:"})):
            with self.subTest(rel):
                path = self.deny(rel)
                try:
                    res = self.scan()
                finally:
                    os.chmod(path, 0o700)
                self.assertLessEqual(want, set(res.unmeasured))
                self.assertIn("derived-data", {i.key for i in res.items})


if __name__ == "__main__":
    unittest.main()
