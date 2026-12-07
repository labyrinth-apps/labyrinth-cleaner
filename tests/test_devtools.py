"""Developer-tool space the rest of the app doesn't cover (devclean_devtools): Android
emulators so far. Fixture homes in temp dirs only: never the real ~/.android, never the
real `ps`."""

import dataclasses
import json
import os
import re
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
import devclean_devtools as devtools  # noqa: E402
from test_devclean import cfg_for, write  # noqa: E402
from test_ui_server import PAGE_HARNESS, Recorder, ServerTestCase  # noqa: E402

SNAPSHOT_COST = "The emulator starts from a cold boot next time. Its apps and data stay."
WIPE_COST = ("Like a factory reset: installed apps, logins and files on the emulator are gone. "
             "It stays in Android Studio and boots as a new phone.")


def make_avds(home):
    """~/.android/avd with Pixel (data, overlays, cache, snapshots, an SD card) and TV (no
    snapshots). Tiny files only."""
    avd = os.path.join(home, ".android", "avd")
    px = os.path.join(avd, "Pixel.avd")
    write(os.path.join(px, "config.ini"),
          "image.sysdir.1=system-images/android-35/google_apis/arm64-v8a/\n")
    write(os.path.join(px, "sdcard.img"), "s" * 512)
    write(os.path.join(px, "userdata-qemu.img"), "u" * 5000)
    write(os.path.join(px, "userdata-qemu.img.qcow2"), "q" * 3000)
    write(os.path.join(px, "cache.img"), "c" * 100)
    write(os.path.join(px, "snapshots", "default_boot", "x"), "x" * 2000)
    write(os.path.join(avd, "Pixel.ini"), f"avd.ini.encoding=UTF-8\npath={px}\npath.rel=avd/Pixel.avd\n")
    tv = os.path.join(avd, "TV.avd")
    write(os.path.join(tv, "config.ini"), "hw.lcd.density=320\n")
    write(os.path.join(tv, "userdata-qemu.img"), "u" * 100)
    os.makedirs(os.path.join(tv, "snapshots"))          # empty: no snapshot row
    write(os.path.join(avd, "TV.ini"), f"path={tv}\n")
    return avd


class AvdTestCase(unittest.TestCase):
    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="devclean-avd-"))
        self.avd = make_avds(self.home)
        self.cfg = cfg_for(self.home)
        self.px = os.path.join(self.avd, "Pixel.avd")

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def env(self, running=lambda: set()):
        return core.Env.fake(running_avds=running)

    def items(self, env=None):
        return {i.key: i for i in devtools.scan_avds(self.cfg, env or self.env())}

    def scanned(self, env=None):
        res = core.scan(self.cfg, core.NoSimctl(), xcode_check=lambda: False, env=env or self.env())
        return {i.key: i for i in res.items}


class RowTests(AvdTestCase):
    def test_snapshot_row(self):
        it = self.scanned()["avdsnap:Pixel"]
        self.assertEqual(it.tier, core.CAUTION)
        self.assertFalse(it.preselect)
        self.assertEqual(it.kind, "path")
        self.assertEqual(it.path, os.path.join(self.px, "snapshots"))
        self.assertEqual(it.label, "Pixel: snapshots")
        self.assertEqual(it.category, "Android")
        self.assertEqual(it.cost, SNAPSHOT_COST)
        self.assertTrue(it.restore)
        self.assertEqual(it.size, core.du_bytes(it.path))

    def test_no_snapshot_row_when_empty(self):
        items = self.scanned()
        self.assertNotIn("avdsnap:TV", items)
        self.assertIn("avdwipe:TV", items)
        self.assertTrue(items["avdwipe:TV"].offerable)

    def test_wipe_row(self):
        it = self.scanned()["avdwipe:Pixel"]
        self.assertEqual(it.kind, "paths")
        self.assertEqual(it.tier, core.CAUTION)
        self.assertFalse(it.preselect)
        names = ["cache.img", "snapshots", "userdata-qemu.img", "userdata-qemu.img.qcow2"]
        paths = [os.path.join(self.px, n) for n in names]
        self.assertEqual(it.argv, ["rm", "-rf", "--"] + paths)
        self.assertEqual(it.argv[3:], sorted(it.argv[3:]))
        for keep in ("sdcard.img", "config.ini"):
            self.assertNotIn(os.path.join(self.px, keep), it.argv)
        self.assertNotIn(self.px, it.argv)
        files = sum(os.lstat(p).st_blocks * 512 for p in paths if os.path.isfile(p))
        self.assertEqual(it.size, files + core.du_bytes(os.path.join(self.px, "snapshots")))
        self.assertEqual(it.label, "Pixel: wipe data")
        self.assertEqual(it.category, "Android")
        self.assertEqual(it.cost, WIPE_COST)
        self.assertTrue(it.restore)
        # The gate passes it as a whole.
        core._validate_paths_of(it, self.cfg)

    def test_wipe_names_are_the_confirmed_list(self):
        self.assertEqual(devtools.AVD_WIPE_NAMES, (
            "userdata-qemu.img", "userdata-qemu.img.qcow2", "cache.img", "cache.img.qcow2",
            "encryptionkey.img", "encryptionkey.img.qcow2", "snapshots"))
        for never in ("sdcard.img", "config.ini", "hardware-qemu.ini", "user-settings.ini"):
            self.assertNotIn(never, devtools.AVD_WIPE_NAMES)
        self.assertFalse(any(n.endswith(".ini") or n.endswith(".avd") for n in devtools.AVD_WIPE_NAMES))

    def test_running_avd_not_offered(self):
        items = self.scanned(self.env(lambda: {"Pixel"}))
        for key in ("avdsnap:Pixel", "avdwipe:Pixel"):
            self.assertEqual(items[key].tier, core.PROTECTED, key)
            self.assertEqual(items[key].kind, "info", key)
            self.assertEqual(items[key].note, "Running: close the emulator first.", key)
            self.assertIsNone(items[key].argv, key)
        self.assertTrue(items["avdwipe:TV"].offerable)     # only the running one is held back

    def test_running_avd_refused_at_delete_time(self):
        items = self.scanned()
        snap, wipe = items["avdsnap:Pixel"], items["avdwipe:Pixel"]
        self.assertTrue(snap.offerable and wipe.offerable)
        run = Recorder()
        started = self.env(lambda: {"Pixel"})               # the emulator starts after the scan
        for it in (snap, wipe):
            ok, msg = core.execute_item(it, self.cfg, core.NoSimctl(), runner=run, env=started)
            self.assertFalse(ok, it.key)
            self.assertIn("Running: close the emulator first.", msg)
        self.assertEqual(run.calls, [])

    def test_running_unknown_fails_closed(self):
        def broken():
            raise OSError("ps failed")
        items = self.scanned(self.env(broken))
        for key in ("avdsnap:Pixel", "avdwipe:Pixel", "avdwipe:TV"):
            self.assertEqual(items[key].tier, core.PROTECTED, key)
            self.assertEqual(items[key].note, "Couldn't tell whether this emulator is running.", key)
        # At delete time too.
        it = self.scanned()["avdwipe:Pixel"]
        run = Recorder()
        ok, msg = core.execute_item(it, self.cfg, core.NoSimctl(), runner=run, env=self.env(broken))
        self.assertFalse(ok)
        self.assertEqual(run.calls, [])

    def test_running_name_from_ini_and_case(self):
        # Studio names an emulator after its .ini; the folder may be named otherwise.
        os.rename(os.path.join(self.avd, "Pixel.ini"), os.path.join(self.avd, "Phone_API_35.ini"))
        write(os.path.join(self.avd, "Phone_API_35.ini"), f"path={self.px}\n")
        items = self.items(self.env(lambda: {"phone_api_35"}))
        self.assertEqual(items["avdwipe:Pixel"].tier, core.PROTECTED)
        self.assertEqual(items["avdsnap:Pixel"].tier, core.PROTECTED)
        self.assertTrue(items["avdwipe:TV"].offerable)

    def test_avd_outside_dir_not_offered(self):
        ext = os.path.join(self.home, "elsewhere", "Ext.avd")
        write(os.path.join(ext, "userdata-qemu.img"), "u" * 100)
        write(os.path.join(ext, "snapshots", "default_boot", "x"), "x")
        write(os.path.join(self.avd, "Ext.ini"), f"path={ext}\n")
        # A folder with the same name in avd is not what that emulator uses either.
        write(os.path.join(self.avd, "Ext.avd", "userdata-qemu.img"), "u")
        # Nor is a folder that an .ini elsewhere claims under another name.
        write(os.path.join(self.avd, "Other.ini"), f"path={os.path.join(self.home, 'elsewhere', 'Other.avd')}\n")
        items = self.scanned()
        offered = [k for k, i in items.items() if i.offerable and ("Ext" in k or "Other" in k)]
        self.assertEqual(offered, [])
        for it in items.values():
            if it.argv:
                self.assertFalse(any(a.startswith(os.path.join(self.home, "elsewhere")) for a in it.argv))
            if it.offerable and it.path:
                self.assertFalse(it.path.startswith(os.path.join(self.home, "elsewhere")))

    def test_android_cost_not_system_image_text(self):
        items = self.scanned()
        for key in ("avdsnap:Pixel", "avdwipe:Pixel"):
            tag, text = core.cost_for(items[key])
            self.assertNotIn("SDK Manager", text)
            self.assertNotIn("DL", tag)
            _, restore = core.explain_for(items[key], self.home)
            self.assertNotIn("SDK Manager", restore)
        self.assertEqual(core.cost_for(items["avdsnap:Pixel"])[1], SNAPSHOT_COST)
        self.assertEqual(core.cost_for(items["avdwipe:Pixel"])[1], WIPE_COST)

    def test_system_image_rows_still_name_emulators(self):
        img = os.path.join(self.home, "Library/Android/sdk/system-images/android-35/google_apis/arm64-v8a")
        write(os.path.join(img, "system.img"))
        cfg = core.Config(home=self.home, project_roots=self.cfg.project_roots,
                          android_sdk=os.path.join(self.home, "Library/Android/sdk"))
        items = {i.key: i for i in core.scan_android(cfg)}
        it = items["android:android-35/google_apis/arm64-v8a"]
        self.assertEqual(it.note, "used by Pixel")
        self.assertIn("Pixel emulator stops working", it.warning)

    def test_owns_cost_restore(self):
        items = self.items()
        for it in items.values():
            self.assertTrue(devtools.owns(it), it.key)
        self.assertFalse(devtools.owns(core.Item(key="android:x", category="Android", label="x",
                                                 tier=core.CAUTION)))
        self.assertEqual(devtools.cost(items["avdsnap:Pixel"])[1], SNAPSHOT_COST)
        self.assertEqual(devtools.cost(items["avdwipe:Pixel"])[1], WIPE_COST)
        self.assertTrue(devtools.restore(items["avdwipe:Pixel"]))

    def test_rescan_finds_the_same_rows(self):
        before = self.items()
        for key in ("avdsnap:Pixel", "avdwipe:Pixel"):
            fresh = {i.key: i for i in devtools.rescan(key, self.cfg, self.env(), 0)}
            self.assertEqual((fresh[key].kind, fresh[key].path, fresh[key].argv),
                             (before[key].kind, before[key].path, before[key].argv))
            self.assertIn(key[:8], core.RESCANNERS)

    def test_validate_item_passes_then_situation_changed(self):
        items = self.scanned()
        wipe = items["avdwipe:Pixel"]
        core.validate_item(wipe, self.cfg, core.NoSimctl(), self.env())
        # A new overlay appears: the fresh argv differs from what the user saw.
        write(os.path.join(self.px, "cache.img.qcow2"), "q")
        with self.assertRaises(core.UnsafeTarget) as e:
            core.validate_item(wipe, self.cfg, core.NoSimctl(), self.env())
        self.assertIn("Situation changed", str(e.exception))
        # The snapshots emptied by the emulator while the folder is still there.
        snap = items["avdsnap:Pixel"]
        shutil.rmtree(os.path.join(self.px, "snapshots", "default_boot"))
        with self.assertRaises(core.UnsafeTarget) as e:
            core.validate_item(snap, self.cfg, core.NoSimctl(), self.env())
        self.assertIn("Situation changed", str(e.exception))


class GateTests(AvdTestCase):
    def test_gate_only_allowlisted_names(self):
        for ok in ("snapshots", "userdata-qemu.img"):
            p = os.path.join(self.px, ok)
            self.assertEqual(core.validate_path(p, self.cfg), p)
        write(os.path.join(self.px, "hardware-qemu.ini"), "x")
        for bad in (os.path.join(self.px, "config.ini"), os.path.join(self.px, "sdcard.img"),
                    os.path.join(self.px, "hardware-qemu.ini"), self.px, self.avd,
                    os.path.join(self.avd, "Pixel.ini"),
                    os.path.join(self.px, "snapshots", "default_boot"),
                    os.path.join(self.px, "snapshots", "default_boot", "x"),
                    os.path.join(self.home, ".android")):
            with self.assertRaises(core.UnsafeTarget, msg=bad):
                core.validate_path(bad, self.cfg)

    def test_gate_refuses_names_outside_an_avd_folder(self):
        # The allowed names count only directly inside <avd>/<name>.avd.
        loose = os.path.join(self.avd, "userdata-qemu.img")
        write(loose, "u")
        nested = os.path.join(self.px, "sub.avd", "userdata-qemu.img")
        write(nested, "u")
        plain = os.path.join(self.avd, "Plain", "userdata-qemu.img")
        write(plain, "u")
        bare = os.path.join(self.avd, ".avd", "userdata-qemu.img")
        write(bare, "u")
        for bad in (loose, nested, plain, bare):
            with self.assertRaises(core.UnsafeTarget, msg=bad):
                core.validate_path(bad, self.cfg)
            self.assertFalse(devtools.avd_allowed(bad, self.cfg), bad)

    def test_gate_refuses_wrong_type(self):
        # A folder named like an image file, or a file named snapshots, is not what the
        # emulator makes.
        shutil.rmtree(os.path.join(self.avd, "TV.avd", "snapshots"))
        write(os.path.join(self.avd, "TV.avd", "snapshots"), "x")
        os.makedirs(os.path.join(self.avd, "TV.avd", "cache.img"))
        for bad in ("snapshots", "cache.img"):
            p = os.path.join(self.avd, "TV.avd", bad)
            with self.assertRaises(core.UnsafeTarget, msg=bad):
                core.validate_path(p, self.cfg)
        self.assertFalse(self.items()["avdwipe:TV"].offerable)

    def test_gate_case_variant_refused(self):
        p = os.path.join(self.home, ".android", "AVD", "Pixel.avd", "snapshots")
        with self.assertRaises(core.UnsafeTarget):
            core.validate_path(p, self.cfg)

    def test_symlinked_snapshots_refused(self):
        docs = os.path.join(self.home, "Documents", "emu-snaps")
        write(os.path.join(docs, "keep.txt"), "mine")
        snaps = os.path.join(self.px, "snapshots")
        shutil.rmtree(snaps)
        os.symlink(docs, snaps)
        items = self.scanned()
        self.assertNotIn("avdsnap:Pixel", items)
        self.assertFalse(items["avdwipe:Pixel"].offerable)
        self.assertIsNone(items["avdwipe:Pixel"].argv)
        with self.assertRaises(core.UnsafeTarget):
            core.validate_path(snaps, self.cfg)
        self.assertFalse(devtools.avd_allowed(snaps, self.cfg))
        self.assertTrue(os.path.exists(os.path.join(docs, "keep.txt")))

    def test_symlinked_avd_folder_not_offered(self):
        real = os.path.join(self.home, "elsewhere", "Linked.avd")
        write(os.path.join(real, "userdata-qemu.img"), "u")
        write(os.path.join(real, "snapshots", "a", "x"), "x")
        os.symlink(real, os.path.join(self.avd, "Linked.avd"))
        items = self.scanned()
        self.assertFalse(any(i.offerable for k, i in items.items() if "Linked" in k))
        with self.assertRaises(core.UnsafeTarget):
            core.validate_path(os.path.join(self.avd, "Linked.avd", "userdata-qemu.img"), self.cfg)

    def test_symlinked_avd_dir_not_offered(self):
        # ~/.android/avd itself a symlink (here into ~/Downloads): nothing passes the gate.
        target = os.path.join(self.home, "Downloads", "avd")
        os.makedirs(os.path.dirname(target))
        shutil.move(self.avd, target)
        os.symlink(target, self.avd)
        items = self.items()
        self.assertFalse(any(i.offerable for i in items.values()))
        for p in (os.path.join(target, "Pixel.avd", "snapshots"),
                  os.path.join(target, "Pixel.avd", "userdata-qemu.img")):
            self.assertFalse(devtools.avd_allowed(p, self.cfg))
            with self.assertRaises(core.UnsafeTarget):
                core.validate_path(p, self.cfg)

    def test_symlinked_android_dir_not_offered(self):
        target = os.path.join(self.home, "elsewhere", "android")
        os.makedirs(os.path.dirname(target))
        shutil.move(os.path.join(self.home, ".android"), target)
        os.symlink(target, os.path.join(self.home, ".android"))
        self.assertFalse(any(i.offerable for i in self.items().values()))
        p = os.path.join(target, "avd", "Pixel.avd", "snapshots")
        self.assertFalse(devtools.avd_allowed(p, self.cfg))


class RunningTests(unittest.TestCase):
    def test_parse_running_avds(self):
        text = "\n".join([
            "/Users/u/Library/Android/sdk/emulator/qemu/darwin-aarch64/qemu-system-aarch64 "
            "-netdelay none -netspeed full -avd Pixel_8 -qt-hide-window -grpc-use-token",
            "/Users/u/My SDK/emulator/emulator @Tablet -no-snapshot",     # a space in the path
            "/Users/u/My SDK/emulator/qemu/darwin-x86_64/qemu-system-x86_64-headless -avd Wear",
            "/usr/bin/vim -avd NotAnEmulator",
            "/bin/zsh -c echo @NotEither",
            "/Users/u/sdk/emulator/emulator -avd",                         # no name
            "",
        ])
        self.assertEqual(devtools.parse_running_avds(text), {"Pixel_8", "Tablet", "Wear"})

    def test_real_running_avds_runs_ps_with_timeout(self):
        calls = []

        def fake_run(argv, **kw):
            calls.append((argv, kw))
            return subprocess.CompletedProcess(argv, 0, "/x/emulator/emulator -avd P\n", "")
        with mock.patch.object(core.subprocess, "run", side_effect=fake_run):
            self.assertEqual(core._real_running_avds(), {"P"})
        argv, kw = calls[0]
        self.assertEqual(argv[0], "ps")
        self.assertIn("command=", argv)
        self.assertEqual(kw.get("timeout"), 3)

    def test_real_running_avds_raises_on_failure(self):
        cases = [subprocess.CompletedProcess(["ps"], 1, "", "nope"),
                 subprocess.CompletedProcess(["ps"], 0, "", ""),
                 subprocess.TimeoutExpired(["ps"], 3),
                 OSError("no ps")]
        for case in cases:
            def fake_run(argv, case=case, **kw):
                if isinstance(case, BaseException):
                    raise case
                return case
            with mock.patch.object(core.subprocess, "run", side_effect=fake_run):
                with self.assertRaises(Exception, msg=repr(case)):
                    core._real_running_avds()

    def test_env_real_uses_ps_and_fake_does_not(self):
        self.assertIs(core.Env.real().running_avds, core._real_running_avds)
        self.assertEqual(core.Env.fake().running_avds(), set())


class CoveredTests(AvdTestCase):
    def test_snapshot_covered_by_wipe(self):
        items = self.scanned()
        snap, wipe = items["avdsnap:Pixel"], items["avdwipe:Pixel"]
        self.assertEqual(snap.meta["covered_by"], "avdwipe:Pixel")
        self.assertEqual(devtools.covered_keys([snap, wipe]), {"avdsnap:Pixel"})
        self.assertEqual(devtools.covered_keys([snap]), set())
        for order in ([snap, wipe], [wipe, snap]):
            run = Recorder()
            out = list(core.execute_items(order, self.cfg, core.NoSimctl(), runner=run, env=self.env()))
            self.assertEqual([i.key for i, _, _ in out], [i.key for i in order])   # same order
            res = {i.key: (ok, msg) for i, ok, msg in out}
            self.assertEqual(res["avdwipe:Pixel"], (True, "ok"))
            self.assertEqual(res["avdsnap:Pixel"], (True, "Included in Pixel: wipe data"))
            self.assertEqual(run.calls, [wipe.argv])

    def test_covered_row_fails_with_its_wipe(self):
        items = self.scanned()
        snap, wipe = items["avdsnap:Pixel"], items["avdwipe:Pixel"]
        run = Recorder()
        started = self.env(lambda: {"Pixel"})
        out = list(core.execute_items([snap, wipe], self.cfg, core.NoSimctl(), runner=run, env=started))
        res = {i.key: (ok, msg) for i, ok, msg in out}
        self.assertFalse(res["avdwipe:Pixel"][0])
        self.assertFalse(res["avdsnap:Pixel"][0])
        self.assertNotIn("Included", res["avdsnap:Pixel"][1])
        self.assertEqual(run.calls, [])

    def test_snapshot_alone_runs(self):
        snap = self.scanned()["avdsnap:Pixel"]
        run = Recorder()
        out = list(core.execute_items([snap], self.cfg, core.NoSimctl(), runner=run, env=self.env()))
        self.assertEqual(out[0][1:], (True, "ok"))
        self.assertEqual(run.calls, [["rm", "-rf", "--", snap.path]])

    def test_row_dicts_carry_covered_by(self):
        import devclean_report as report
        items = list(self.scanned().values())
        rows = {r["id"]: r for r in report.build_rows(items, self.home)}
        self.assertEqual(rows["avdsnap:Pixel"]["covered_by"], "avdwipe:Pixel")
        self.assertIsNone(rows["avdwipe:Pixel"]["covered_by"])
        self.assertEqual(rows["avdsnap:Pixel"]["members"][0]["covered_by"], "avdwipe:Pixel")

    def test_scan_without_measuring_runs_no_du(self):
        with mock.patch.object(core, "du_bytes", side_effect=AssertionError("du ran")):
            res = core.scan(self.cfg, core.NoSimctl(), xcode_check=lambda: False, measure=False,
                            env=self.env())
        items = {i.key: i for i in res.items}
        self.assertIsNone(items["avdsnap:Pixel"].size)
        self.assertIsNone(items["avdwipe:Pixel"].size)


class PageJobTests(ServerTestCase):
    """Both rows ticked in the page: the wipe runs once, the snapshot row is included."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="devclean-avd-ui-"))
        self.home = self.tmp
        make_avds(self.home)
        self.srv = None

    def clean_both(self, keys):
        p = self.scan()
        rows = {r["id"]: r for r in p["rows"]}
        self.assertEqual(rows["avdsnap:Pixel"]["covered_by"], "avdwipe:Pixel")
        status, data = self.clean(p["scan_id"], keys)
        self.assertEqual(status, 200, data)
        job = self.wait_job(data["job_id"])
        return {i["key"]: i for i in job["items"]}

    def test_page_clean_with_both_rows(self):
        run = Recorder()
        self.start(sim=core.NoSimctl(), runner=run)
        # Either order the page sends them in: the wipe runs once, the snapshots are included.
        for keys in (["avdsnap:Pixel", "avdwipe:Pixel"], ["avdwipe:Pixel", "avdsnap:Pixel"]):
            run.calls.clear()
            by = self.clean_both(keys)
            self.assertEqual(by["avdwipe:Pixel"]["status"], "done", keys)
            self.assertEqual(by["avdsnap:Pixel"]["status"], "done", keys)
            self.assertEqual(by["avdsnap:Pixel"]["message"], "Included in Pixel: wipe data", keys)
            self.assertEqual(by["avdsnap:Pixel"]["covered_by"], "avdwipe:Pixel")
            self.assertEqual(len(run.calls), 1, keys)
            self.assertEqual(run.calls[0][:3], ["rm", "-rf", "--"])
            self.assertIn(os.path.join(self.home, ".android/avd/Pixel.avd/userdata-qemu.img"),
                          run.calls[0])

    def test_page_clean_refused_wipe_fails_its_snapshots_too(self):
        run = Recorder()
        srv = self.start(sim=core.NoSimctl(), runner=run)
        p = self.scan()
        # The emulator starts between the scan and the delete.
        srv.env = dataclasses.replace(srv.env, running_avds=lambda: {"Pixel"})
        for keys in (["avdsnap:Pixel", "avdwipe:Pixel"], ["avdwipe:Pixel", "avdsnap:Pixel"]):
            status, data = self.clean(p["scan_id"], keys)
            self.assertEqual(status, 200, data)
            by = {i["key"]: i for i in self.wait_job(data["job_id"])["items"]}
            self.assertEqual(by["avdwipe:Pixel"]["status"], "refused", keys)
            self.assertNotEqual(by["avdsnap:Pixel"]["status"], "done", keys)
            self.assertNotIn("Included", by["avdsnap:Pixel"]["message"], keys)
            srv.env = dataclasses.replace(srv.env, running_avds=lambda: set())
            p = self.scan()
            srv.env = dataclasses.replace(srv.env, running_avds=lambda: {"Pixel"})
        self.assertEqual(run.calls, [])


SUM_TAIL = r"""
;(async () => {
  const row = (id, extra) => Object.assign({ id, group: "check", kind: "path", keys: [id], size: 100, warning: "",
    members: [{ key: id, label: id, size: 100, deletes: "" }], label: id, cost: "", restore: "", deletes: "",
    covered_by: null }, extra);
  const snap = row("avdsnap:P", { size: 30, covered_by: "avdwipe:P" });
  const wipe = row("avdwipe:P", { size: 100, kind: "paths" });
  const other = row("x", { size: 5 });
  S.data = { scan_id: "s1", trash_helper: true, disk: { free: 10, total: 1000 }, small_bytes: 0, segments: [],
    rows: [snap, wipe, other] };
  console.log(JSON.stringify({ both: sum([snap, wipe, other]), snap_only: sum([snap, other]),
    wipe_only: sum([wipe]), reversed: sum([wipe, snap]) }));
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
"""


class PageSumTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_page_sum_skips_covered_row(self):
        with open(os.path.join(os.path.dirname(HERE), "ui", "index.html")) as f:
            html = f.read()
        script = re.search(r"<script>(.*)</script>", html, re.S).group(1)
        js = PAGE_HARNESS.split(";(async () => {")[0].replace("/*PAGE*/", script) + SUM_TAIL
        out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        r = json.loads(out.stdout.strip().splitlines()[-1])
        self.assertEqual(r, {"both": 105, "snap_only": 35, "wipe_only": 100, "reversed": 100})


if __name__ == "__main__":
    unittest.main()
