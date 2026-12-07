"""Developer-tool space the rest of the app doesn't cover (devclean_devtools): Android
emulators and leftover temp folders so far. Fixture homes in temp dirs only: never the real
~/.android, never the real `ps`, never the real /private/tmp."""

import dataclasses
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import devclean_core as core  # noqa: E402
import devclean_devtools as devtools  # noqa: E402
from test_devclean import cfg_for, write  # noqa: E402
from test_ui_server import PAGE_HARNESS, Blocking, Recorder, ServerTestCase  # noqa: E402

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

    def test_running_name_not_mapped_to_a_folder_holds_every_row(self):
        # Foo.avd has no .ini; Bar.ini points at a folder that is gone, so the emulator may
        # fall back to its path.rel and use any folder. A running "Bar" holds every row.
        write(os.path.join(self.avd, "Foo.avd", "userdata-qemu.img"), "u" * 100)
        write(os.path.join(self.avd, "Bar.ini"),
              f"path={os.path.join(self.home, 'stale', 'Bar.avd')}\npath.rel=avd/Foo.avd\n")
        for running in ({"Bar"}, {"Ghost"}):
            items = self.scanned(self.env(lambda running=running: running))
            avd = {k: i for k, i in items.items() if k.startswith(("avdsnap:", "avdwipe:"))}
            self.assertIn("avdwipe:Foo", avd)
            self.assertEqual([k for k, i in avd.items() if i.offerable], [], running)
            for it in avd.values():
                self.assertEqual(it.note, "Couldn't tell whether this emulator is running.")
        # At delete time too: the scan saw nothing running, then "Bar" starts.
        it = self.scanned()["avdwipe:Foo"]
        self.assertTrue(it.offerable)
        run = Recorder()
        ok, msg = core.execute_item(it, self.cfg, core.NoSimctl(), runner=run,
                                    env=self.env(lambda: {"Bar"}))
        self.assertFalse(ok)
        self.assertIn("Couldn't tell whether this emulator is running.", msg)
        self.assertEqual(run.calls, [])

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

    def test_stop_after_the_wipe_ran_reports_its_snapshots_included(self):
        # The wipe runs first; Stop comes while it runs. Its snapshots went with it.
        blocking = Blocking()
        srv = self.start(sim=core.NoSimctl(), runner=blocking)
        p = self.scan()
        status, data = self.clean(p["scan_id"], ["avdwipe:Pixel", "avdsnap:Pixel"])
        self.assertEqual(status, 200, data)
        self.assertTrue(blocking.started.wait(5))
        stopper = threading.Thread(target=srv.finish_jobs)
        stopper.start()
        deadline = time.monotonic() + 5
        while not srv._cancel.is_set() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(srv._cancel.is_set())
        blocking.release.set()
        stopper.join(10)
        self.assertFalse(stopper.is_alive())
        job = self.req("GET", f"/api/job/{data['job_id']}")[1]
        by = {i["key"]: i for i in job["items"]}
        self.assertEqual(by["avdwipe:Pixel"]["status"], "done")
        self.assertEqual(by["avdsnap:Pixel"]["status"], "done")
        self.assertEqual(by["avdsnap:Pixel"]["message"], "Included in Pixel: wipe data")

    def test_stop_before_either_ran_cancels_both(self):
        # Something else runs first; Stop comes before the emulator rows start.
        blocking = Blocking()
        write(os.path.join(self.home, ".npm", "_cacache", "x"), "x")
        srv = self.start(sim=core.NoSimctl(), runner=blocking)
        p = self.scan()
        status, data = self.clean(p["scan_id"], ["npm-cache", "avdwipe:Pixel", "avdsnap:Pixel"])
        self.assertEqual(status, 200, data)
        self.assertTrue(blocking.started.wait(5))
        stopper = threading.Thread(target=srv.finish_jobs)
        stopper.start()
        deadline = time.monotonic() + 5
        while not srv._cancel.is_set() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(srv._cancel.is_set())
        blocking.release.set()
        stopper.join(10)
        job = self.req("GET", f"/api/job/{data['job_id']}")[1]
        by = {i["key"]: i for i in job["items"]}
        self.assertEqual(by["avdwipe:Pixel"]["status"], "cancelled")
        self.assertEqual(by["avdsnap:Pixel"]["status"], "cancelled")
        self.assertTrue(os.path.isdir(os.path.join(self.home, ".android/avd/Pixel.avd/snapshots")))


class CliCoveredTests(unittest.TestCase):
    """The CLI's command list: a covered row prints where it is included, not its rm."""

    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="devclean-avd-cli-"))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        make_avds(self.home)

    def test_commands_list_names_the_cover(self):
        from test_devclean import CLI
        r = subprocess.run([sys.executable, CLI, "--home", self.home, "--min-size", "0",
                            "--dry-run", "--select", "all"], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, env={**os.environ, "NO_COLOR": "1"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        cmds = r.stdout.split("Commands:")[1].split("\n\n")[0].splitlines()
        snap = os.path.join(self.home, ".android/avd/Pixel.avd/snapshots")
        self.assertIn("(included in Pixel: wipe data)", cmds)
        wipe = [c for c in cmds if "userdata-qemu.img" in c and "Pixel.avd" in c]
        self.assertEqual(len(wipe), 1, cmds)
        self.assertIn(snap, wipe[0])
        self.assertFalse([c for c in cmds if c.startswith("rm ") and c.rstrip("'").endswith(snap)],
                         cmds)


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
  const job = [{ key: "avdsnap:P", status: "done", size: 30, covered_by: "avdwipe:P" },
    { key: "avdwipe:P", status: "done", size: 100, covered_by: null },
    { key: "x", status: "done", size: 5, upper_bound: true },
    { key: "y", status: "failed", size: 9 }];
  console.log(JSON.stringify({ expected: expectedFreed(job), expected_failed_cover: expectedFreed(
    [job[0], Object.assign({}, job[1], { status: "failed" })]),
    both: sum([snap, wipe, other]), snap_only: sum([snap, other]),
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
        self.assertEqual(r, {"both": 105, "snap_only": 35, "wipe_only": 100, "reversed": 100,
                                  "expected": 100, "expected_failed_cover": 30})


# ---------------------------------------------------------------- leftover temp folders

TMP_COST = "Leftover files from tools and scripts. Something that is still using it may fail."
TMP_RESTORE = "Can't be restored. The tool that made it creates it again if it needs it."
NOW = time.time()
OLD = NOW - 3 * 86400


def age(path, when=OLD):
    """Set the mtime of `path` and everything under it to `when`, bottom-up and without
    following links (making a file inside bumps its folder's mtime to now)."""
    if os.path.isdir(path) and not os.path.islink(path):
        for name in os.listdir(path):
            age(os.path.join(path, name), when)
    os.utime(path, (when, when), follow_symlinks=False)


def blocks(path):
    """Sum of st_blocks * 512 of `path` and everything under it (lstat)."""
    st = os.lstat(path)
    total = st.st_blocks * 512
    if os.path.isdir(path) and not os.path.islink(path):
        for name in os.listdir(path):
            total += blocks(os.path.join(path, name))
    return total


class TmpTestCase(unittest.TestCase):
    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="dc-tmp-"))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        self.cfg = cfg_for(self.home)
        self.root = self.cfg.tmp_root
        os.makedirs(self.root)

    def folder(self, name, files=("a", "b")):
        """An aged folder `name` in the temp root with a few tiny files."""
        d = os.path.join(self.root, name)
        os.makedirs(d, exist_ok=True)
        for f in files:
            write(os.path.join(d, f), "x" * 100)
        age(d)
        return d

    def rows(self, env=None, cfg=None):
        return {i.key: i for i in devtools.scan_tmp(cfg or self.cfg, env or core.Env.fake(), NOW)}

    def scanned(self):
        res = core.scan(self.cfg, core.NoSimctl(), xcode_check=lambda: False, env=core.Env.fake(),
                        now=NOW)
        return {i.key: i for i in res.items}


class TmpRowTests(TmpTestCase):
    def test_old_folder_listed(self):
        d = self.folder("build-1")
        it = self.scanned()["tmp:build-1"]
        self.assertEqual(it.tier, core.CAUTION)
        self.assertFalse(it.preselect)
        self.assertEqual(it.kind, "path")
        self.assertEqual(it.path, d)
        self.assertEqual(it.category, "Temp")
        self.assertEqual(it.size, blocks(d))
        self.assertEqual(it.mtime, OLD)
        self.assertEqual((it.cost_tag, it.cost), ("CHECK", TMP_COST))
        self.assertEqual(it.restore, TMP_RESTORE)
        self.assertTrue(it.offerable)

    def test_old_plain_file_listed(self):
        f = os.path.join(self.root, "dump.log")
        write(f, "x" * 5000)
        age(f)
        it = self.rows()["tmp:dump.log"]
        self.assertEqual((it.path, it.size, it.mtime), (f, blocks(f), OLD))

    def test_scan_measures_no_temp_row_with_du(self):
        self.folder("build-1")
        real_du = core.du_bytes

        def du(path):
            self.assertFalse(core.is_within(path, self.root), path)
            return real_du(path)
        with mock.patch.object(core, "du_bytes", side_effect=du):
            self.assertIn("tmp:build-1", self.scanned())

    def test_recent_file_inside_blocks(self):
        self.folder("control")
        d = self.folder("busy", files=("a", "sub/b"))
        recent = NOW - 3600
        os.utime(os.path.join(d, "sub", "b"), (recent, recent))
        self.assertEqual(set(self.rows()), {"tmp:control"})

    def test_recent_folder_itself_blocks(self):
        self.folder("control")
        d = self.folder("busy")
        os.utime(d, (NOW - 3600, NOW - 3600))
        self.assertEqual(set(self.rows()), {"tmp:control"})

    def test_socket_blocks(self):
        self.folder("control")
        d = self.folder("live")
        cwd = os.getcwd()
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(s.close)
        try:
            os.chdir(d)               # a short relative path: socket paths are ~104 bytes max
            s.bind("s")
        finally:
            os.chdir(cwd)
        self.assertTrue(stat.S_ISSOCK(os.lstat(os.path.join(d, "s")).st_mode))
        age(d)
        self.assertEqual(set(self.rows()), {"tmp:control"})

    def test_fifo_blocks(self):
        self.folder("control")
        d = self.folder("pipe", files=("a", "sub/b"))
        os.mkfifo(os.path.join(d, "sub", "fifo"))
        age(d)
        self.assertEqual(set(self.rows()), {"tmp:control"})

    def test_top_level_fifo_not_listed(self):
        self.folder("control")
        f = os.path.join(self.root, "fifo")
        os.mkfifo(f)
        age(f)
        self.assertEqual(set(self.rows()), {"tmp:control"})

    def test_other_device_blocks(self):
        d = self.folder("disk")
        dev = os.lstat(self.root).st_dev
        self.assertEqual(devtools.tmp_check(d, dev, NOW), (blocks(d), OLD))
        self.assertIsNone(devtools.tmp_check(d, dev + 1, NOW))

    def test_unreadable_folder_blocks(self):
        self.folder("control")
        d = self.folder("locked", files=("a", "sub/b"))
        sub = os.path.join(d, "sub")
        os.chmod(sub, 0)
        self.addCleanup(os.chmod, sub, 0o755)
        self.assertEqual(set(self.rows()), {"tmp:control"})

    def test_hard_links_counted_once(self):
        d = self.folder("links", files=())
        write(os.path.join(d, "a"), "x" * 9000)
        os.link(os.path.join(d, "a"), os.path.join(d, "b"))
        age(d)
        one = os.lstat(os.path.join(d, "a")).st_blocks * 512
        self.assertEqual(self.rows()["tmp:links"].size, os.lstat(d).st_blocks * 512 + one)

    def test_link_inside_not_followed(self):
        target = os.path.join(self.home, "elsewhere")
        write(os.path.join(target, "big"), "x" * 20000)    # recent, but never walked
        d = self.folder("linked")
        os.symlink(target, os.path.join(d, "to-elsewhere"))
        age(d)
        it = self.rows()["tmp:linked"]
        self.assertEqual(it.size, blocks(d))

    def test_other_owner_not_listed(self):
        self.folder("build-1")
        self.assertEqual(self.rows(core.Env.fake(user_uid=lambda: os.getuid() + 1)), {})

    def test_tmp_symlink_not_listed(self):
        self.folder("control")
        real = self.folder("real")
        link = os.path.join(self.root, "link")
        os.symlink(real, link)
        os.utime(link, (OLD, OLD), follow_symlinks=False)
        self.assertEqual(set(self.rows()), {"tmp:control", "tmp:real"})
        self.assertFalse(devtools.tmp_allowed(link, self.cfg))
        with self.assertRaises(core.UnsafeTarget):
            core.validate_path(link, self.cfg)
        self.assertIsNone(devtools.tmp_check(link, os.lstat(self.root).st_dev, NOW))

    def test_too_many_entries_not_listed(self):
        self.folder("control", files=("a", "b"))
        self.folder("many", files=("1", "2", "3", "4", "5"))
        with mock.patch.object(devtools, "TMP_MAX_ENTRIES", 3):
            self.assertEqual(set(self.rows()), {"tmp:control"})
        self.assertEqual(devtools.TMP_MAX_ENTRIES, 50_000)
        self.assertEqual(devtools.TMP_MIN_AGE, 2 * 86400)

    TMP_DEADLINE_WARNING = ("Stopped checking leftover temp folders after 10 seconds; "
                            "some were not checked.")

    def test_scan_stops_at_the_deadline_with_one_warning(self):
        for n in ("a", "b", "c", "d"):
            self.folder(n)
        ticks = iter([0.0, 1.0, 5.0, 10.5, 11.0, 12.0, 13.0])
        warnings = []
        rows = devtools.scan_tmp(self.cfg, core.Env.fake(), NOW, warnings=warnings,
                                 clock=lambda: next(ticks))
        self.assertEqual([i.key for i in rows], ["tmp:a", "tmp:b"])
        self.assertEqual(warnings, [self.TMP_DEADLINE_WARNING])
        self.assertEqual(devtools.TMP_SCAN_DEADLINE, 10)

    def test_scan_within_the_deadline_adds_no_warning(self):
        self.folder("a")
        warnings = []
        rows = devtools.scan_tmp(self.cfg, core.Env.fake(), NOW, warnings=warnings,
                                 clock=lambda: 0.0)
        self.assertEqual([i.key for i in rows], ["tmp:a"])
        self.assertEqual(warnings, [])

    def test_full_scan_reports_the_deadline(self):
        self.folder("a")
        with mock.patch.object(devtools, "TMP_SCAN_DEADLINE", -1):
            res = core.scan(self.cfg, core.NoSimctl(), xcode_check=lambda: False,
                            env=core.Env.fake(), now=NOW)
        self.assertNotIn("tmp:a", {i.key for i in res.items})
        self.assertEqual(res.warnings.count(self.TMP_DEADLINE_WARNING), 1)

    def test_rescan_of_one_entry_ignores_the_deadline(self):
        self.folder("a")
        it = self.scanned()["tmp:a"]
        with mock.patch.object(devtools, "TMP_SCAN_DEADLINE", -1):
            fresh = core.rescan_item(it, self.cfg, core.NoSimctl(), core.Env.fake(), now=NOW)
        self.assertIsNotNone(fresh)

    def test_missing_or_symlinked_root_lists_nothing(self):
        self.folder("build-1")
        cfg = dataclasses.replace(self.cfg, tmp_root=os.path.join(self.home, "nope"))
        self.assertEqual(self.rows(cfg=cfg), {})
        link = os.path.join(self.home, "tmp-link")
        os.symlink(self.root, link)
        cfg = dataclasses.replace(self.cfg, tmp_root=link)
        self.assertEqual(self.rows(cfg=cfg), {})
        self.assertFalse(devtools.tmp_allowed(os.path.join(self.root, "build-1"), cfg))

    def test_rescan_walks_only_the_named_entry(self):
        self.folder("a")
        self.folder("b")
        with mock.patch.object(devtools, "tmp_check", wraps=devtools.tmp_check) as check:
            fresh = devtools.rescan("tmp:b", self.cfg, core.Env.fake(), NOW)
        self.assertEqual([i.key for i in fresh], ["tmp:b"])
        self.assertEqual(check.call_count, 1)

    def test_tmp_changed_after_scan_refused(self):
        d = self.folder("build-1")
        it = self.scanned()["tmp:build-1"]
        core.validate_item(it, self.cfg, core.NoSimctl(), core.Env.fake(), now=NOW)
        # A new file, itself old enough: the folder is still offered, but not as scanned.
        write(os.path.join(d, "new"), "n" * 5000)
        os.utime(os.path.join(d, "new"), (OLD + 1, OLD + 1))
        os.utime(d, (OLD, OLD))
        fresh = devtools.rescan(it.key, self.cfg, core.Env.fake(), NOW)[0]
        self.assertTrue(fresh.offerable)
        with self.assertRaises(core.UnsafeTarget) as e:
            core.validate_item(it, self.cfg, core.NoSimctl(), core.Env.fake(), now=NOW)
        self.assertEqual(str(e.exception), core.SITUATION_CHANGED)
        # Touched now: no longer offered, yet still there.
        os.utime(d, None)
        with self.assertRaises(core.UnsafeTarget) as e:
            core.validate_item(it, self.cfg, core.NoSimctl(), core.Env.fake(), now=NOW)
        self.assertEqual(str(e.exception), core.SITUATION_CHANGED)

    def test_validate_fresh(self):
        it = core.Item(key="tmp:x", category="Temp", label="x", tier=core.CAUTION, size=10, mtime=5.0)
        devtools.validate_fresh(it, dataclasses.replace(it))
        for change in ({"size": 11}, {"mtime": 6.0}):
            with self.assertRaises(core.UnsafeTarget) as e:
                devtools.validate_fresh(it, dataclasses.replace(it, **change))
            self.assertEqual(str(e.exception), core.SITUATION_CHANGED)

    def test_owner_changed_refused_at_delete_time(self):
        self.folder("build-1")
        it = self.scanned()["tmp:build-1"]
        with self.assertRaises(core.UnsafeTarget):
            core.validate_item(it, self.cfg, core.NoSimctl(),
                               core.Env.fake(user_uid=lambda: os.getuid() + 1), now=NOW)
        with mock.patch.object(devtools.os, "getuid", return_value=os.getuid() + 1):
            self.assertFalse(devtools.tmp_allowed(it.path, self.cfg))

    def test_execute_deletes_a_fixture_temp_folder(self):
        d = self.folder("build-1")
        it = self.scanned()["tmp:build-1"]
        self.assertEqual(core.execute_item(it, self.cfg, core.NoSimctl(), env=core.Env.fake(),
                                           now=NOW)[0], True)
        self.assertFalse(os.path.lexists(d))


class TmpGateTests(TmpTestCase):
    def outside(self):
        """A config whose temp root is outside its home (both inside the fixture folder)."""
        home = os.path.join(self.home, "h")
        os.makedirs(home)
        return core.Config(home=home, project_roots=(), tmp_root=self.root)

    def test_gate_outside_home_only_tmp_children(self):
        cfg = self.outside()
        d = self.folder("x", files=("y",))
        self.assertEqual(core.validate_path(d, cfg), d)
        other = os.path.join(self.home, "other")
        write(os.path.join(other, "f"))
        for bad in (self.root, os.path.join(d, "y"), other, os.path.join(other, "f"),
                    os.path.dirname(self.root)):
            with self.assertRaises(core.UnsafeTarget, msg=bad):
                core.validate_path(bad, cfg)
        # Not ours: refused even as a direct child.
        with mock.patch.object(devtools.os, "getuid", return_value=os.getuid() + 1):
            with self.assertRaises(core.UnsafeTarget):
                core.validate_path(d, cfg)

    def test_gate_with_default_fixture_root(self):
        d = self.folder("x", files=("y",))
        self.assertEqual(core.validate_path(d, self.cfg), d)
        for bad in (self.root, os.path.join(d, "y")):
            with self.assertRaises(core.UnsafeTarget, msg=bad):
                core.validate_path(bad, self.cfg)

    def test_root_holding_home_allows_nothing(self):
        home = os.path.join(self.home, "h")
        os.makedirs(home)
        cfg = core.Config(home=home, project_roots=(), tmp_root=self.home)
        for p in (home, self.root.split(os.sep + "tmp")[0]):
            self.assertFalse(devtools.tmp_allowed(p, cfg), p)
            with self.assertRaises(core.UnsafeTarget):
                core.validate_path(p, cfg)
        self.assertEqual(devtools.scan_tmp(cfg, core.Env.fake(), NOW), [])
        root = core.Config(home=home, project_roots=(), tmp_root="/")
        self.assertFalse(devtools.tmp_allowed(self.home, root))

    def test_outside_home_scan_validate_and_delete(self):
        # The real shape: the temp root outside home, through scan, gate and executor.
        cfg = self.outside()
        d = self.folder("build-1")
        res = core.scan(cfg, core.NoSimctl(), xcode_check=lambda: False, env=core.Env.fake(),
                        now=NOW)
        it = {i.key: i for i in res.items}["tmp:build-1"]
        self.assertTrue(it.offerable, it.note)
        self.assertEqual((it.path, it.cost), (d, TMP_COST))
        core.validate_item(it, cfg, core.NoSimctl(), core.Env.fake(), now=NOW)
        self.assertEqual(core.execute_item(it, cfg, core.NoSimctl(), env=core.Env.fake(),
                                           now=NOW)[0], True)
        self.assertFalse(os.path.lexists(d))

    def test_fixture_runner_never_deletes_temp_outside_home(self):
        cfg = self.outside()
        d = self.folder("build-1")
        it = next(i for i in devtools.scan_tmp(cfg, core.Env.fake(), NOW))
        ok, msg = core.execute_item(it, cfg, core.NoSimctl(), runner=core.fixture_runner,
                                    env=core.Env.fake(), now=NOW)
        self.assertFalse(ok)
        self.assertTrue(msg.startswith("REFUSED: "), msg)
        self.assertTrue(os.path.isdir(d))

    def test_real_home_default(self):
        real = core.Config(home=os.path.expanduser("~"), project_roots=())
        self.assertEqual(real.tmp_root, "/private/tmp")
        self.assertEqual(self.cfg.tmp_root, os.path.join(self.home, ".fixture-root", "tmp"))


class DartToolsTestCase(unittest.TestCase):
    """A fixture home with a project folder and an Android SDK; nothing real is read."""

    VER = "28.2.13676358"
    NEWEST_WARNING = "The newest NDK. It downloads again on the next build that needs it."
    FLUTTER_WARNING = "A Flutter project may use this NDK."

    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="dc-dart-"))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        self.projects = os.path.join(self.home, "Documents", "Projects")
        os.makedirs(self.projects)
        self.cfg = core.Config(home=self.home, project_roots=(self.projects,))
        self.sdk = self.cfg.android_sdk

    def p(self, *parts):
        return os.path.join(self.home, *parts)

    def ndk(self, *versions):
        for v in versions:
            write(os.path.join(self.sdk, "ndk", v, "source.properties"), "Pkg.Revision=" + v)

    def pins(self):
        pf = devtools.PinFinder(self.cfg)
        core.scan_projects(self.cfg, [], visit=pf.visit)
        return pf

    def ndk_rows(self, env=None, pins="walk"):
        pins = self.pins() if pins == "walk" else pins
        return {i.key: i for i in devtools.scan_ndk(self.cfg, env or core.Env.fake(), pins)}

    def flutter_sdk(self, root, version=None):
        version = version or self.VER
        write(os.path.join(root, "packages", "flutter_tools", "gradle", "src", "main", "kotlin",
                           "FlutterExtension.kt"),
              f'class FlutterExtension {{\n    val ndkVersion: String = "{version}"\n}}\n')
        write(os.path.join(root, "bin", "flutter"), "#!/bin/sh\n")
        os.chmod(os.path.join(root, "bin", "flutter"), 0o755)
        return os.path.join(root, "bin", "flutter")

    def flutter_project(self, name, fvm=None):
        d = os.path.join(self.projects, name)
        write(os.path.join(d, "pubspec.yaml"), "name: x\n")
        write(os.path.join(d, "android", "app", "build.gradle.kts"),
              "android {\n    ndkVersion = flutter.ndkVersion\n}\n")
        if fvm:
            write(os.path.join(d, ".fvmrc"), json.dumps({"flutter": fvm}))
        return d


class NdkTests(DartToolsTestCase):
    def test_literal_ndk_pin(self):
        self.ndk(self.VER, "27.0.12077973")
        write(self.p("Documents", "Projects", "tvapp", "android", "app", "build.gradle.kts"),
              f'android {{\n    ndkVersion = "{self.VER}"\n}}\n')
        rows = self.ndk_rows()
        row = rows["ndk:" + self.VER]
        self.assertEqual(row.note, "used by tvapp")
        self.assertIn("The tvapp project downloads it again on the next build.", row.warning)
        self.assertEqual(row.tier, core.CAUTION)
        self.assertEqual(row.category, "Android")
        self.assertFalse(row.preselect)
        self.assertNotIn("tvapp", rows["ndk:27.0.12077973"].note)

    def test_groovy_and_properties_pins(self):
        self.ndk("26.1.10909125", "25.2.9519653")
        write(self.p("Documents", "Projects", "a", "android", "app", "build.gradle"),
              "android { ndkVersion '26.1.10909125' }\n")
        write(self.p("Documents", "Projects", "b", "android", "gradle.properties"),
              "org.x=1\nandroid.ndkVersion=25.2.9519653\n")
        rows = self.ndk_rows()
        self.assertEqual(rows["ndk:26.1.10909125"].note, "used by a")
        self.assertEqual(rows["ndk:25.2.9519653"].note, "used by b")

    def test_flutter_ndk_resolved_via_fvm(self):
        self.ndk(self.VER)
        self.flutter_project("shop_app", fvm="3.47.6")
        self.flutter_sdk(self.p("fvm", "versions", "3.47.6"))
        pf = self.pins()
        self.assertEqual(pf.flutter_projects, [("shop_app", "3.47.6")])
        row = self.ndk_rows(pins=pf)["ndk:" + self.VER]
        self.assertEqual(row.note, "used by shop_app")
        self.assertNotIn(self.FLUTTER_WARNING, row.warning)

    def test_fvm_version_from_parent_and_fvm_config(self):
        self.ndk(self.VER)
        write(self.p("Documents", "Projects", "mono", ".fvm", "fvm_config.json"),
              json.dumps({"flutterSdkVersion": "3.47.6"}))
        d = os.path.join(self.projects, "mono", "apps", "one")
        write(os.path.join(d, "pubspec.yaml"), "name: x\n")
        write(os.path.join(d, "android", "app", "build.gradle"), "ndkVersion flutter.ndkVersion\n")
        pf = self.pins()
        self.assertEqual(pf.flutter_projects, [(os.path.join("mono", "apps", "one"), "3.47.6")])

    def test_flutter_ndk_via_find_tool(self):
        self.ndk(self.VER)
        self.flutter_project("shop_app")
        binary = self.flutter_sdk(self.p("sdk", "flutter"))
        env = core.Env.fake(find_tool=lambda n: binary if n == "flutter" else None)
        row = self.ndk_rows(env)["ndk:" + self.VER]
        self.assertEqual(row.note, "used by shop_app")
        self.assertNotIn(self.FLUTTER_WARNING, row.warning)

    def test_flutter_ndk_follows_symlinked_binary(self):
        self.ndk(self.VER)
        self.flutter_project("shop_app")
        binary = self.flutter_sdk(self.p("sdk", "flutter"))
        link = self.p("bin", "flutter")
        os.makedirs(os.path.dirname(link))
        os.symlink(binary, link)
        env = core.Env.fake(find_tool=lambda n: link)
        self.assertEqual(self.ndk_rows(env)["ndk:" + self.VER].note, "used by shop_app")

    def test_unresolved_flutter_warns_all(self):
        self.ndk(self.VER, "27.0.12077973")
        self.flutter_project("shop_app")
        rows = self.ndk_rows(core.Env.fake(find_tool=lambda n: None))
        for row in rows.values():
            self.assertIn(self.FLUTTER_WARNING, row.warning)

    def test_unresolved_when_fvm_version_missing(self):
        self.ndk(self.VER)
        self.flutter_project("shop_app", fvm="9.9.9")
        row = self.ndk_rows()["ndk:" + self.VER]
        self.assertIn(self.FLUTTER_WARNING, row.warning)

    def test_newest_warning_and_older_has_none(self):
        self.ndk("27.0.12077973", self.VER, "9.1.0")
        rows = self.ndk_rows()
        self.assertEqual(rows["ndk:" + self.VER].warning, self.NEWEST_WARNING)
        self.assertEqual(rows["ndk:27.0.12077973"].warning, "")
        self.assertEqual(rows["ndk:9.1.0"].warning, "")      # numeric, not text, order

    def test_older_ndk_has_no_newest_warning(self):
        self.ndk("27.0.12077973", self.VER)
        self.assertNotIn("newest", self.ndk_rows()["ndk:27.0.12077973"].warning)

    def test_ndk_bundle_row_and_never_newest(self):
        self.ndk("27.0.12077973")
        write(os.path.join(self.sdk, "ndk-bundle", "source.properties"), "x")
        rows = self.ndk_rows()
        self.assertEqual(sorted(rows), ["ndk:27.0.12077973", "ndk:ndk-bundle"])
        self.assertEqual(rows["ndk:ndk-bundle"].path, os.path.join(self.sdk, "ndk-bundle"))
        self.assertEqual(rows["ndk:ndk-bundle"].warning, "")
        self.assertEqual(rows["ndk:27.0.12077973"].warning, self.NEWEST_WARNING)

    def test_no_sdk_no_rows(self):
        self.assertEqual(self.ndk_rows(), {})

    def test_symlinked_ndk_entry_not_offered(self):
        self.ndk("27.0.12077973")
        os.symlink(self.p("elsewhere"), os.path.join(self.sdk, "ndk", "28.0.1"))
        self.assertEqual(sorted(self.ndk_rows()), ["ndk:27.0.12077973"])

    def test_flutter_ndk_unresolved_returns_none(self):
        self.assertIsNone(devtools.flutter_ndk(self.p("nothing")))
        write(self.p("sdk", "packages", "flutter_tools", "gradle", "x.kt"), "val a = 1\n")
        self.assertIsNone(devtools.flutter_ndk(self.p("sdk")))

    def test_flutter_ndk_groovy_assignment(self):
        write(self.p("sdk", "packages", "flutter_tools", "gradle", "deep", "f.groovy"),
              'class F {\n  String ndkVersion = "27.0.1"\n}\n')
        self.assertEqual(devtools.flutter_ndk(self.p("sdk")), "27.0.1")

    def test_rescan_without_pins_passes(self):
        self.ndk(self.VER)
        write(self.p("Documents", "Projects", "tvapp", "android", "app", "build.gradle.kts"),
              f'ndkVersion = "{self.VER}"\n')
        res = core.scan(self.cfg, core.NoSimctl(), xcode_check=lambda: False, env=core.Env.fake(),
                        now=NOW)
        row = next(i for i in res.items if i.key == "ndk:" + self.VER)
        self.assertIn("tvapp", row.warning)
        self.assertEqual(row.cost_tag, core.human(row.size) + " DL")
        self.assertEqual(row.restore,
                         "Download it again in Android Studio › SDK Manager, or the next build does.")
        core.validate_item(row, self.cfg, core.NoSimctl(), core.Env.fake(), now=NOW)

    def test_rescan_without_pins_adds_no_flutter_warning(self):
        self.ndk(self.VER)
        self.flutter_project("shop_app")
        env = core.Env.fake(find_tool=lambda n: None)
        res = core.scan(self.cfg, core.NoSimctl(), xcode_check=lambda: False, env=env, now=NOW)
        row = next(i for i in res.items if i.key == "ndk:" + self.VER)
        self.assertIn(self.FLUTTER_WARNING, row.warning)
        core.validate_item(row, self.cfg, core.NoSimctl(), env, now=NOW)
        fresh = core.rescan_item(row, self.cfg, core.NoSimctl(), env, now=NOW)
        self.assertNotIn(self.FLUTTER_WARNING, fresh.warning)

    def test_rescan_forged_warning_free_row_still_matches_path(self):
        self.ndk(self.VER)
        res = core.scan(self.cfg, core.NoSimctl(), xcode_check=lambda: False, env=core.Env.fake(),
                        now=NOW)
        row = next(i for i in res.items if i.key == "ndk:" + self.VER)
        forged = dataclasses.replace(row, path=self.p("Documents"))
        with self.assertRaises(core.UnsafeTarget):
            core.validate_item(forged, self.cfg, core.NoSimctl(), core.Env.fake(), now=NOW)

    def test_gate_accepts_children_and_bundle_only(self):
        self.ndk(self.VER)
        write(os.path.join(self.sdk, "ndk-bundle", "x"), "x")
        write(os.path.join(self.sdk, "ndk", self.VER, "deep", "f"), "x")
        write(os.path.join(self.sdk, "platforms", "android-35", "f"), "x")
        for ok in (os.path.join(self.sdk, "ndk", self.VER), os.path.join(self.sdk, "ndk-bundle")):
            self.assertEqual(core.validate_path(ok, self.cfg), ok)
        for bad in (os.path.join(self.sdk, "ndk"), os.path.join(self.sdk, "ndk", self.VER, "deep"),
                    os.path.join(self.sdk, "platforms", "android-35"), self.sdk):
            with self.assertRaises(core.UnsafeTarget, msg=bad):
                core.validate_path(bad, self.cfg)

    def test_two_ndks_cleaned_together(self):
        # Newest largest: picked by size, it comes first. The older one must not become
        # "the newest" (a warning the user never saw) before its own delete.
        self.ndk("27.0.12077973", self.VER)
        write(os.path.join(self.sdk, "ndk", self.VER, "big"), "x" * 20000)
        write(os.path.join(self.sdk, "ndk-bundle", "x"), "x")
        res = core.scan(self.cfg, core.NoSimctl(), xcode_check=lambda: False, env=core.Env.fake(),
                        now=NOW)
        rows = sorted((i for i in res.items if i.key.startswith("ndk:")),
                      key=lambda i: -(i.size or 0))
        self.assertEqual(rows[0].key, "ndk:" + self.VER)
        order = core.execution_order(rows)
        self.assertEqual([i.key for i in order],
                         ["ndk:ndk-bundle", "ndk:27.0.12077973", "ndk:" + self.VER])
        out = list(core.execute_items(order, self.cfg, core.NoSimctl(), runner=core.fixture_runner,
                                      env=core.Env.fake(), now=NOW))
        self.assertEqual([(i.key, ok) for i, ok, _ in out], [(i.key, True) for i in order],
                         [m for _, _, m in out])
        self.assertFalse(os.path.exists(os.path.join(self.sdk, "ndk", self.VER)))

    def test_gate_needs_an_ndk_version_name(self):
        for name in ("anything-here", ".hidden", "_x"):
            os.makedirs(os.path.join(self.sdk, "ndk", name))
            with self.assertRaises(core.UnsafeTarget, msg=name):
                core.validate_path(os.path.join(self.sdk, "ndk", name), self.cfg)
        self.ndk("27.0.12077973", "26.1.10909125-beta1")
        for name in ("27.0.12077973", "26.1.10909125-beta1"):
            p = os.path.join(self.sdk, "ndk", name)
            self.assertEqual(core.validate_path(p, self.cfg), p)

    def test_gate_refuses_sdk_inside_documents(self):
        docs_sdk = self.p("Documents", "sdk")
        write(os.path.join(docs_sdk, "ndk", self.VER, "source.properties"), "x")
        os.makedirs(self.p("Library", "Android"))
        os.symlink(docs_sdk, self.p("Library", "Android", "sdk"))
        cfg = core.Config(home=self.home, project_roots=(self.projects,))
        self.assertEqual(cfg.android_sdk, docs_sdk)
        with self.assertRaises(core.UnsafeTarget):
            core.validate_path(os.path.join(docs_sdk, "ndk", self.VER), cfg)

    def test_gate_refuses_symlinked_ndk(self):
        self.ndk(self.VER)
        os.makedirs(self.p("Downloads", "x"))
        os.symlink(self.p("Downloads", "x"), os.path.join(self.sdk, "ndk", "99.0.1"))
        with self.assertRaises(core.UnsafeTarget):
            core.validate_path(os.path.join(self.sdk, "ndk", "99.0.1"), self.cfg)


class DartTests(DartToolsTestCase):
    def pub(self):
        for rel in ("hosted/pub.dev/a/lib.dart", "git/cache/b/lib.dart", "bin/dart-tool",
                    "global_packages/x/pubspec.lock", "credentials.json"):
            write(self.p(".pub-cache", rel), "x" * 100)
        return self.p(".pub-cache")

    def rows(self, pins=None):
        return {i.key: i for i in devtools.scan_dart(self.cfg, core.Env.fake(), pins)}

    def test_pubcache_never_touches_tools_or_login(self):
        root = self.pub()
        row = self.rows()["pubcache"]
        self.assertEqual(row.kind, "paths")
        self.assertEqual(row.argv, ["rm", "-rf", "--", os.path.join(root, "hosted"),
                                    os.path.join(root, "git")])
        self.assertEqual(row.tier, core.CAUTION)
        self.assertFalse(row.preselect)
        self.assertEqual(row.category, "Flutter")
        for ok in ("hosted", "git"):
            core.validate_path(os.path.join(root, ok), self.cfg)
        for bad in ("", "bin", "global_packages", "credentials.json", "hosted/pub.dev",
                    "git/cache"):
            with self.assertRaises(core.UnsafeTarget, msg=bad):
                core.validate_path(os.path.join(root, bad) if bad else root, self.cfg)

    def test_pubcache_lists_only_existing_folders(self):
        write(self.p(".pub-cache", "hosted", "x"), "x")
        write(self.p(".pub-cache", "credentials.json"), "{}")
        self.assertEqual(self.rows()["pubcache"].argv,
                         ["rm", "-rf", "--", self.p(".pub-cache", "hosted")])

    def test_pubcache_with_only_tools_has_no_row(self):
        write(self.p(".pub-cache", "bin", "dart"), "x")
        self.assertNotIn("pubcache", self.rows())

    def test_pubcache_symlinked_folder_refused(self):
        os.makedirs(self.p("Downloads", "x"))
        os.makedirs(self.p(".pub-cache"))
        os.symlink(self.p("Downloads", "x"), self.p(".pub-cache", "hosted"))
        self.assertNotIn("pubcache", self.rows())
        with self.assertRaises(core.UnsafeTarget):
            core.validate_path(self.p(".pub-cache", "hosted"), self.cfg)

    def test_dartserver_row_preselected(self):
        write(self.p(".dartServer", ".analysis-driver", "a", "db"), "x" * 50)
        write(self.p(".dartServer", "other", "f"), "x")
        row = self.rows()["dartserver"]
        self.assertEqual((row.tier, row.preselect, row.category, row.kind),
                         (core.SAFE, True, "Flutter", "path"))
        self.assertEqual(row.path, self.p(".dartServer", ".analysis-driver"))
        core.validate_path(row.path, self.cfg)
        for bad in (self.p(".dartServer"), self.p(".dartServer", "other")):
            with self.assertRaises(core.UnsafeTarget):
                core.validate_path(bad, self.cfg)

    def test_fvm_pinned_and_unpinned(self):
        write(self.p("fvm", "versions", "3.47.6", "bin", "flutter"), "x")
        write(self.p("fvm", "versions", "3.40.0", "bin", "flutter"), "x")
        write(self.p("fvm", "versions", "stray-file"), "x")
        write(self.p("Documents", "Projects", "habits", ".fvmrc"), json.dumps({"flutter": "3.47.6"}))
        rows = self.rows(self.pins())
        self.assertEqual(sorted(rows), ["fvm:3.40.0", "fvm:3.47.6"])
        self.assertEqual(rows["fvm:3.47.6"].note, "used by habits")
        self.assertEqual(rows["fvm:3.40.0"].note, "no project pins it")
        for row in rows.values():
            self.assertEqual((row.tier, row.preselect, row.category),
                             (core.CAUTION, False, "Flutter"))
        core.validate_path(self.p("fvm", "versions", "3.47.6"), self.cfg)
        for bad in (self.p("fvm"), self.p("fvm", "versions"),
                    self.p("fvm", "versions", "3.47.6", "bin")):
            with self.assertRaises(core.UnsafeTarget):
                core.validate_path(bad, self.cfg)

    GLOBAL_NOTE = "your global Flutter (`fvm global`)"
    GLOBAL_WARNING = "`flutter` on your PATH stops working until you run `fvm global` again."

    def test_fvm_global_version_warns(self):
        write(self.p("fvm", "versions", "3.47.6", "bin", "flutter"), "x")
        write(self.p("fvm", "versions", "3.40.0", "bin", "flutter"), "x")
        os.symlink(self.p("fvm", "versions", "3.47.6"), self.p("fvm", "default"))
        rows = self.rows(self.pins())
        g = rows["fvm:3.47.6"]
        self.assertEqual(g.note, self.GLOBAL_NOTE)
        self.assertEqual(g.warning, self.GLOBAL_WARNING)
        self.assertEqual((g.tier, g.preselect), (core.CAUTION, False))
        self.assertEqual(rows["fvm:3.40.0"].warning, "")
        # The rescan reads the filesystem, not the pins: same warning, so the gate passes.
        fresh = {i.key: i for i in devtools.scan_dart(self.cfg, core.Env.fake(), None)}
        self.assertEqual(fresh["fvm:3.47.6"].warning, self.GLOBAL_WARNING)
        res = core.scan(self.cfg, core.NoSimctl(), xcode_check=lambda: False, env=core.Env.fake(),
                        now=NOW)
        row = next(i for i in res.items if i.key == "fvm:3.47.6")
        self.assertEqual(row.warning, self.GLOBAL_WARNING)
        core.validate_item(row, self.cfg, core.NoSimctl(), core.Env.fake(), now=NOW)
        # A row scanned before `fvm global` pointed here is refused: a new warning.
        old = next(i for i in res.items if i.key == "fvm:3.40.0")
        os.remove(self.p("fvm", "default"))
        os.symlink(self.p("fvm", "versions", "3.40.0"), self.p("fvm", "default"))
        with self.assertRaises(core.UnsafeTarget):
            core.validate_item(old, self.cfg, core.NoSimctl(), core.Env.fake(), now=NOW)

    def test_fvm_global_and_pinned_note(self):
        write(self.p("fvm", "versions", "3.47.6", "bin", "flutter"), "x")
        os.symlink(self.p("fvm", "versions", "3.47.6"), self.p("fvm", "default"))
        write(self.p("Documents", "Projects", "habits", ".fvmrc"), json.dumps({"flutter": "3.47.6"}))
        self.assertEqual(self.rows(self.pins())["fvm:3.47.6"].note,
                         self.GLOBAL_NOTE + "; used by habits")

    def test_fvm_gate_needs_a_version_name(self):
        write(self.p("fvm", "versions", "3.47.6", "bin", "flutter"), "x")
        write(self.p("fvm", "versions", "-odd", "bin", "flutter"), "x")
        self.assertNotIn("fvm:-odd", self.rows())
        with self.assertRaises(core.UnsafeTarget):
            core.validate_path(self.p("fvm", "versions", "-odd"), self.cfg)
        p = self.p("fvm", "versions", "3.47.6")
        self.assertEqual(core.validate_path(p, self.cfg), p)

    def test_fvm_pin_names_every_project(self):
        write(self.p("fvm", "versions", "3.47.6", "bin", "flutter"), "x")
        write(self.p("Documents", "Projects", "b_app", ".fvmrc"), json.dumps({"flutter": "3.47.6"}))
        write(self.p("Documents", "Projects", "a_app", ".fvm", "fvm_config.json"),
              json.dumps({"flutterSdkVersion": "3.47.6"}))
        self.assertEqual(self.rows(self.pins())["fvm:3.47.6"].note, "used by a_app, b_app")

    def test_fvm_pin_with_path_in_version_is_ignored(self):
        write(self.p("Documents", "Projects", "x", ".fvmrc"), json.dumps({"flutter": "../../x"}))
        self.assertEqual(self.pins().fvm_pins, {})

    def test_costs_and_restores(self):
        self.pub()
        write(self.p(".dartServer", ".analysis-driver", "a"), "x")
        write(self.p("fvm", "versions", "3.47.6", "bin", "flutter"), "x")
        res = core.scan(self.cfg, core.NoSimctl(), xcode_check=lambda: False, env=core.Env.fake(),
                        now=NOW)
        rows = {i.key: i for i in res.items}
        pub = rows["pubcache"]
        self.assertEqual(pub.cost_tag, core.human(pub.size) + " DL")
        self.assertEqual(pub.cost, "Packages download again on the next `flutter pub get`.")
        self.assertEqual(pub.restore, "Run `flutter pub get`.")
        self.assertGreater(pub.size, 0)
        ds = rows["dartserver"]
        self.assertEqual((ds.cost_tag, ds.cost, ds.restore),
                         ("SLOWER", "The editor rebuilds it, slower the first time.",
                          "Rebuilt by the editor."))
        fv = rows["fvm:3.47.6"]
        self.assertEqual(fv.cost_tag, core.human(fv.size) + " DL")
        self.assertEqual(fv.restore, "Run `fvm install 3.47.6`.")
        core.validate_item(pub, self.cfg, core.NoSimctl(), core.Env.fake(), now=NOW)
        core.validate_item(ds, self.cfg, core.NoSimctl(), core.Env.fake(), now=NOW)
        core.validate_item(fv, self.cfg, core.NoSimctl(), core.Env.fake(), now=NOW)

    def test_pubcache_rescan_catches_new_symlink(self):
        self.pub()
        res = core.scan(self.cfg, core.NoSimctl(), xcode_check=lambda: False, env=core.Env.fake(),
                        now=NOW)
        pub = next(i for i in res.items if i.key == "pubcache")
        shutil.rmtree(self.p(".pub-cache", "git"))
        with self.assertRaises(core.UnsafeTarget):
            core.validate_item(pub, self.cfg, core.NoSimctl(), core.Env.fake(), now=NOW)


class ArgosTests(DartToolsTestCase):
    def make(self):
        write(self.p(".local", "share", "argos-translate", "packages", "translate-en_de", "model"),
              "m" * 100)
        write(self.p(".local", "share", "argos-translate", "packages", "translate-de_en", "model"),
              "m" * 100)
        write(self.p(".local", "cache", "argos-translate", "dl.argosmodel"), "c" * 100)
        write(self.p(".local", "share", "other-tool", "keep"), "k")

    def test_argos_rows(self):
        self.make()
        pk = self.p(".local", "share", "argos-translate", "packages")
        os.utime(os.path.join(pk, "translate-en_de"), (1_700_000_000, 1_700_000_000))
        newest = time.mktime((2025, 3, 4, 12, 0, 0, 0, 0, -1))
        os.utime(os.path.join(pk, "translate-de_en"), (newest, newest))
        res = core.scan(self.cfg, core.NoSimctl(), xcode_check=lambda: False, env=core.Env.fake(),
                        now=NOW)
        rows = {i.key: i for i in res.items}
        models, cache = rows["argos-models"], rows["argos-cache"]
        self.assertEqual((models.category, models.tier, models.preselect, models.path),
                         ("AI models", core.CAUTION, False, pk))
        self.assertEqual(models.note, "Last changed 2025-03-04.")
        self.assertEqual(models.cost,
                         "Offline translation stops working until the language packages are "
                         "installed again.")
        self.assertEqual(models.cost_tag, core.human(models.size) + " DL")
        self.assertNotIn("Hugging Face", models.cost + models.restore)
        self.assertEqual(models.restore,
                         "Install the language packages again in the tool that uses them.")
        self.assertEqual((cache.category, cache.tier, cache.preselect, cache.cost_tag),
                         ("Cache", core.SAFE, True, "NO COST"))
        self.assertEqual(cache.path, self.p(".local", "cache", "argos-translate"))
        self.assertEqual(cache.restore, "Downloaded again on demand.")
        core.validate_item(models, self.cfg, core.NoSimctl(), core.Env.fake(), now=NOW)
        core.validate_item(cache, self.cfg, core.NoSimctl(), core.Env.fake(), now=NOW)

    def test_gate_accepts_exactly_the_two_paths(self):
        self.make()
        for ok in (self.p(".local", "share", "argos-translate", "packages"),
                   self.p(".local", "cache", "argos-translate")):
            self.assertEqual(core.validate_path(ok, self.cfg), ok)
        for bad in (self.p(".local"), self.p(".local", "share"),
                    self.p(".local", "share", "argos-translate"),
                    self.p(".local", "share", "other-tool"),
                    self.p(".local", "share", "argos-translate", "packages", "translate-en_de")):
            with self.assertRaises(core.UnsafeTarget, msg=bad):
                core.validate_path(bad, self.cfg)

    def test_empty_or_symlinked_not_offered(self):
        os.makedirs(self.p(".local", "share", "argos-translate", "packages"))
        os.makedirs(self.p("elsewhere"))
        write(self.p("elsewhere", "f"), "x")
        os.makedirs(self.p(".local", "cache"))
        os.symlink(self.p("elsewhere"), self.p(".local", "cache", "argos-translate"))
        self.assertEqual(devtools.scan_argos(self.cfg), [])

    def test_symlinked_parent_not_offered_and_refused(self):
        write(self.p("elsewhere", "argos-translate", "packages", "m", "f"), "x")
        os.makedirs(self.p(".local"))
        os.symlink(self.p("elsewhere"), self.p(".local", "share"))
        self.assertEqual(devtools.scan_argos(self.cfg), [])
        with self.assertRaises(core.UnsafeTarget):
            core.validate_path(self.p(".local", "share", "argos-translate", "packages"), self.cfg)


class PinWalkTests(DartToolsTestCase):
    def test_models_visitor_still_runs_first_in_scan(self):
        order = []
        real = devtools.PinFinder.visit

        def spy(self_, root, dp, dn, fn):
            order.append("pins")
            return real(self_, root, dp, dn, fn)
        write(self.p("Documents", "Projects", "p", "pubspec.yaml"), "name: x\n")
        with mock.patch.object(devtools.PinFinder, "visit", spy):
            res = core.scan(self.cfg, core.NoSimctl(), xcode_check=lambda: False,
                            env=core.Env.fake(), now=NOW)
        self.assertTrue(order)
        self.assertIsNotNone(res)

    def test_files_in_pruned_folders_are_not_read(self):
        write(self.p("Documents", "Projects", "p", "node_modules", "x", "build.gradle"),
              'ndkVersion = "1.2.3"\n')
        self.assertEqual(self.pins().ndk_pins, {})

    def test_symlinked_gradle_file_not_read(self):
        write(self.p("secret.gradle"), 'ndkVersion = "1.2.3"\n')
        d = self.p("Documents", "Projects", "p", "app")
        os.makedirs(d)
        os.symlink(self.p("secret.gradle"), os.path.join(d, "build.gradle"))
        self.assertEqual(self.pins().ndk_pins, {})

    def test_search_dirs_know_flutter(self):
        import devclean_tools
        self.assertEqual(devclean_tools.SEARCH_DIRS["flutter"],
                         ["/opt/homebrew/bin", "/usr/local/bin", "~/fvm/default/bin",
                          "~/flutter/bin", "~/development/flutter/bin"])


class PrefixTests(unittest.TestCase):
    def test_texts_rescan_and_core_agree(self):
        self.assertEqual(set(devtools.TEXTS), set(devtools.RESCAN))
        home = os.path.realpath(tempfile.mkdtemp(prefix="dc-pfx-"))
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        cfg = cfg_for(home)
        for prefix in devtools.TEXTS:
            key = prefix + "x"
            it = core.Item(key=key, category="x", label="x", tier=core.CAUTION)
            self.assertTrue(devtools.owns(it), key)
            with mock.patch.object(devtools, "rescan", return_value=[]) as rescan:
                core.rescan_item(it, cfg, core.NoSimctl(), core.Env.fake(), now=NOW)
            rescan.assert_called_once()
            self.assertEqual(rescan.call_args[0][0], key)


if __name__ == "__main__":
    unittest.main()
