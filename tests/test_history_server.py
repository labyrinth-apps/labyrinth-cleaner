"""The server records cleans and scans, and serves them to the page."""

import json
import os
import subprocess
import sys
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import devclean_core as core  # noqa: E402
import devclean_growth as growth  # noqa: E402
import devclean_history as hist  # noqa: E402
import devclean_ui as ui  # noqa: E402
from test_devclean import cfg_for, make_home  # noqa: E402
from test_ui_server import Blocking, Recorder, ServerTestCase  # noqa: E402

CLI = os.path.join(os.path.dirname(HERE), "devclean")
DAY = 86400


class HistoryServerTests(ServerTestCase):
    def history(self):
        status, data, _ = self.req("GET", "/api/history")
        self.assertEqual(status, 200, data)
        return data

    def dir(self, *name):
        return os.path.join(hist.history_dir(self.home), *name)

    def run_clean(self, keys):
        status, data = self.clean(self.scan()["scan_id"], keys)
        self.assertEqual(status, 200, data)
        return self.wait_job(data["job_id"])

    def test_clean_is_recorded(self):
        self.start()
        scan_id = self.scan()["scan_id"]
        # Gone since the scan: refused by the gate.
        os.rename(self.P("web_app/.next"), self.P("web_app/.next-moved"))
        web = next(k for r in self.scan_keys(scan_id) for k in r if k.endswith("web_app/.next"))
        status, data = self.clean(scan_id, ["derived-data", web])
        self.assertEqual(status, 200, data)
        job = self.wait_job(data["job_id"])
        self.assertTrue(job["recorded"])
        h = self.history()
        (c,) = h["cleans"]
        self.assertEqual((c["source"], c["state"]), ("page", "done"))
        self.assertEqual({i["key"]: i["status"] for i in c["items"]},
                         {"derived-data": "done", web: "refused"})
        self.assertEqual([i["message"] for i in c["items"]], [i["message"] for i in job["items"]])
        self.assertEqual(h["folder"], "~/Library/Application Support/Labyrinth Cleaner/History")

    def scan_keys(self, scan_id):
        self.assertEqual(self.srv._latest[0], scan_id)
        return [[k for k in self.srv._latest[1]]]

    def test_source_app(self):
        self.start(app_mode=True)
        self.run_clean(["derived-data"])
        self.assertEqual(self.history()["cleans"][0]["source"], "app")

    def test_cancelled_items_recorded(self):
        run = Blocking()
        self.start(runner=run)
        payload = self.scan()
        keys = self.safe_keys(payload)[:3]
        _, data = self.clean(payload["scan_id"], keys)
        self.assertTrue(run.started.wait(10))
        self.srv._cancel.set()
        run.release.set()
        self.srv.finish_jobs()
        self.wait_job(data["job_id"])
        (c,) = self.history()["cleans"]
        self.assertEqual(c["state"], "done")
        self.assertEqual([i["status"] for i in c["items"]], ["done", "cancelled", "cancelled"])

    def test_running_clean_listed_and_clear_refused(self):
        run = Blocking()
        self.start(runner=run)
        payload = self.scan()
        _, data = self.clean(payload["scan_id"], ["derived-data"])
        self.assertTrue(run.started.wait(10))
        self.assertEqual(self.history()["cleans"][0]["state"], "running")
        status, err, _ = self.req("POST", "/api/history/clear", {})
        self.assertEqual((status, err["error"]), (409, hist.CLEAR_BUSY))
        run.release.set()
        self.wait_job(data["job_id"])
        self.assertEqual(self.req("POST", "/api/history/clear", {})[:2], (200, {"ok": True}))
        self.assertEqual(self.history()["cleans"], [])
        self.assertIsNone(self.history()["since"])

    def test_settled_matches_history(self):
        self.start(runner=Recorder())
        payload = self.scan()
        self.assertIsNone(payload["settled"])
        free = iter([1000, 1500, 4000])
        with mock.patch.object(core, "free_space", lambda p: next(free, 4000)):
            _, data = self.clean(payload["scan_id"], ["derived-data"])
            self.wait_job(data["job_id"])
            settled = self.scan()["settled"]
            self.assertEqual(settled, {"free_before": 1000, "free_after": 4000, "freed": 3000})
            self.assertEqual(self.history()["cleans"][0]["freed"], 3000)
            self.assertIsNone(self.scan()["settled"])

    def test_history_failure_changes_nothing(self):
        def run():
            self.start()
            payload = self.scan()
            _, data = self.clean(payload["scan_id"], self.safe_keys(payload))
            job = self.wait_job(data["job_id"])
            after = self.scan()
            self.srv.shutdown()
            left = sorted(os.path.relpath(os.path.join(d, n), self.home)
                          for d, dn, fn in os.walk(self.home) for n in dn + fn if "History" not in d + n)
            return [(i["key"], i["status"], i["message"]) for i in job["items"]], left, job, after
        good = run()
        self.assertTrue(good[2]["recorded"])
        self.assertTrue(good[3]["history_saved"])
        base = os.path.join(self.tmp, "second")
        os.makedirs(base)
        self.home = make_home(base)
        os.makedirs(self.dir())
        os.chmod(self.dir(), 0o500)
        self.addCleanup(lambda: os.path.isdir(self.dir()) and os.chmod(self.dir(), 0o700))
        bad = run()
        os.chmod(self.dir(), 0o700)
        self.assertEqual(bad[:2], good[:2])
        self.assertIs(bad[2]["recorded"], False)
        self.assertIs(bad[3]["history_saved"], False)
        self.assertEqual(bad[3]["settled"]["free_before"], bad[2]["free_before"])

    def test_clean_finishes_when_free_space_fails_at_the_end(self):
        self.start(runner=Recorder())
        payload = self.scan()
        real = core.free_space

        def free(path):
            if threading.current_thread() is self.srv._job_thread:
                raise OSError("gone")
            return real(path)
        with mock.patch.object(core, "free_space", free):
            _, data = self.clean(payload["scan_id"], ["derived-data"])
            job = self.wait_job(data["job_id"])
        self.assertEqual(job["items"][0]["status"], "done")
        self.assertIs(job["recorded"], False)
        self.assertEqual(self.history()["cleans"][0]["state"], "interrupted")
        self.assertEqual(self.req("POST", "/api/history/clear", {})[0], 200)
        self.assertFalse(self.srv._job_running)

    def test_any_error_at_the_end_still_finishes_the_job(self):
        self.start(runner=Recorder())
        payload = self.scan()
        with mock.patch.object(hist.CleanRecord, "end", side_effect=RuntimeError("x")):
            _, data = self.clean(payload["scan_id"], ["derived-data"])
            self.wait_job(data["job_id"])
        self.assertFalse(self.srv._job_running)

    def test_late_scan_does_not_rewrite_what_was_freed(self):
        self.start(runner=Recorder())
        payload = self.scan()
        free = [1000]
        with mock.patch.object(core, "free_space", lambda p: free[0]):
            _, data = self.clean(payload["scan_id"], ["derived-data"])
            self.wait_job(data["job_id"])
            before = self.history()["cleans"][0]["freed"]
            self.srv._unsettled = self.srv._unsettled[:2] + (self.srv._unsettled[2] - 3600,)
            free[0] = 9000
            self.assertIsNone(self.scan()["settled"])
        self.assertEqual(self.history()["cleans"][0]["freed"], before)

    def test_growth_error_keeps_scan(self):
        self.start()
        with mock.patch.object(growth, "compare", side_effect=RuntimeError("x")):
            self.assertIsNone(self.scan()["growth"])

    def test_growth_from_older_snapshot(self):
        self.start()
        self.assertEqual(self.scan()["growth"], {"state": "waiting"})
        with open(self.dir("scans.jsonl")) as f:
            old = json.loads(f.read())
        old["t"] -= 8 * DAY
        for i in old["items"]:
            if i["k"] == "derived-data":
                i["s"] -= 700_000_000
        with open(self.dir("scans.jsonl"), "w") as f:
            f.write(json.dumps(old) + "\n")
        g = self.scan()["growth"]
        self.assertEqual((g["state"], g["since"]), ("ok", old["t"]))
        self.assertEqual([(r["key"], r["delta"]) for r in g["rows"]], [("derived-data", 700_000_000)])
        self.assertEqual(len(self.history()["chart"]), 2)
        self.assertEqual(self.history()["since"], old["t"])

    def test_untracked_scans(self):
        self.start(track_scans=False)
        self.run_clean(["derived-data"])
        payload = self.scan()
        self.assertIsNone(payload["growth"])
        self.assertTrue(payload["history_saved"])
        self.assertFalse(os.path.exists(self.dir("scans.jsonl")))
        self.assertEqual(len(self.history()["cleans"]), 1)

    def test_history_needs_token_and_origin(self):
        self.start()
        self.assertEqual(self.req("GET", "/api/history", token=False)[0], 403)
        self.assertEqual(self.req("POST", "/api/history/clear", {}, token=False)[0], 403)
        self.assertEqual(self.req("POST", "/api/history/clear", {},
                                  headers={"Origin": "http://evil.example"})[0], 403)

    def test_main_sets_track_scans(self):
        fixture = os.path.join(HERE, "fixtures", "real_2026-11-11")
        cases = (([], True), (["--projects", self.home], False), (["--no-simulators"], False),
                 (["--simctl-fixture", fixture], True))
        for extra, want in cases:
            for app in ([], ["--app"]):
                with mock.patch.object(ui, "UIServer", side_effect=RuntimeError("stop")) as srv:
                    with self.assertRaises(RuntimeError):
                        ui.main(["--home", self.home, "--no-open", *app, *extra])
                self.assertEqual(srv.call_args.kwargs["track_scans"], want, (extra, app))
        with mock.patch.dict(os.environ, {"HOME": self.home}), \
                mock.patch.object(ui, "UIServer", side_effect=RuntimeError("stop")) as srv:
            with self.assertRaises(RuntimeError):
                ui.main(["--no-open", "--app", "--simctl-fixture", fixture])
            self.assertIs(srv.call_args.kwargs["track_scans"], False)


class CliHistoryTests(ServerTestCase):
    def cli(self, *args, **kw):
        env = dict(os.environ, HOME=os.path.join(self.tmp, "real"))
        os.makedirs(env["HOME"], exist_ok=True)
        return subprocess.run([sys.executable, CLI, "--home", self.home, "--min-size", "0", *args],
                              capture_output=True, text=True, env=env, timeout=120, **kw)

    def test_cli_records(self):
        r = self.cli("--yes")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        (c,) = hist.History(self.home).cleans()
        self.assertEqual((c["source"], c["state"]), ("cli", "done"))
        self.assertTrue(c["items"])
        self.assertEqual({i["status"] for i in c["items"]}, {"done"})
        self.assertEqual(hist.History(self.home).scans(), [])

    def test_dry_run_and_json_leave_nothing(self):
        self.cli("--dry-run", "--select", "all")
        self.cli("--json")
        self.assertFalse(os.path.exists(hist.history_dir(self.home)))

    def test_cli_says_when_it_could_not_record(self):
        os.makedirs(os.path.dirname(hist.history_dir(self.home)))
        with open(hist.history_dir(self.home), "w"):
            pass
        r = self.cli("--yes")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("note: this clean couldn't be saved to History.", r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.home, "Library/Developer/Xcode/DerivedData")))

    def test_real_home_untouched(self):
        self.cli("--yes")
        self.start()
        self.assertEqual(os.listdir(os.path.join(self.tmp, "real")), [])


if __name__ == "__main__":
    unittest.main()
