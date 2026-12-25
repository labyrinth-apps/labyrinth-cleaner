"""Tests for the history files. Everything runs in a temp folder used as $HOME."""

import fcntl
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import devclean_core as core  # noqa: E402
import devclean_history as hist  # noqa: E402

DAY = 86400
NOON = time.mktime((2026, 12, 25, 12, 0, 0, 0, 0, -1))


def item(key, size=100, kind="path"):
    return core.Item(key=key, category="Cache", label=key.upper(), tier=core.SAFE, kind=kind,
                     path="/x/" + key, size=size, deletes="~/" + key)


def snap(t, items=True):
    return {"v": 1, "t": t, "fp": "f", "total": 1000, "free": 100, "segments": {}, "roots": [],
            "unmeasured": [], "items": [{"k": "a", "c": "Cache", "l": "A", "s": 1, "p": None}] if items else None}


class HistoryTestCase(unittest.TestCase):
    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="devclean-hist-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.now = NOON
        self.h = hist.History(self.home, clock=lambda: self.now)
        self.dir = hist.history_dir(self.home)

    def path(self, name):
        return os.path.join(self.dir, name)

    def child(self, code):
        """A second process with `h` = History(home). Its stdin/stdout are pipes."""
        src = ("import sys; sys.path[:0] = [%r, %r]\n"
               "import devclean_history as hist\nfrom test_history import item\n"
               "h = hist.History(%r)\n" % (ROOT, HERE, self.home)) + code
        p = subprocess.Popen([sys.executable, "-c", src], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.stdin.close)
        return p


class CleanTests(HistoryTestCase):
    def one(self, before=100, after=400):
        c = self.h.begin_clean("page", [item("a"), item("b")], before)
        c.outcome("a", "done")
        c.outcome("b", "refused", "REFUSED: in use")
        c.end(after)
        return c

    def test_clean_round_trip(self):
        c = self.one()
        self.assertTrue(c.ok)
        (got,) = self.h.cleans()
        self.assertEqual((got["id"], got["state"], got["source"], got["freed"], got["t"]),
                         (c.id, "done", "page", 300, NOON))
        a, b = got["items"]
        self.assertEqual((a["key"], a["category"], a["label"], a["path"], a["deletes"], a["kind"],
                          a["size"], a["upper_bound"], a["status"]),
                         ("a", "Cache", "A", "/x/a", "~/a", "path", 100, False, "done"))
        self.assertEqual((b["status"], b["message"]), ("refused", "REFUSED: in use"))

    def test_newest_first(self):
        first = self.one()
        self.now += 60
        second = self.one()
        self.assertEqual([c["id"] for c in self.h.cleans()], [second.id, first.id])

    def test_freed_never_negative(self):
        self.one(400, 100)
        self.assertEqual(self.h.cleans()[0]["freed"], 0)

    def test_settle_replaces_free_after(self):
        c = self.one(100, 200)
        self.assertTrue(self.h.settle(c.id, 400))
        self.assertEqual(self.h.cleans()[0]["freed"], 300)

    def test_stop_after_each_step(self):
        self.one()
        with open(self.path("cleans.jsonl"), encoding="utf-8") as f:
            lines = f.readlines()
        self.assertEqual(len(lines), 4)
        for n in range(1, 4):
            with open(self.path("cleans.jsonl"), "w", encoding="utf-8") as f:
                f.writelines(lines[:n])
            (got,) = self.h.cleans()
            self.assertEqual((got["state"], got["freed"]), ("interrupted", None))
            self.assertEqual([i["status"] for i in got["items"]],
                             ["done" if n > 1 else None, "refused" if n > 2 else None])

    def test_running_in_another_process(self):
        p = self.child("h.begin_clean('cli', [item('a')], 1)\nprint('ready', flush=True)\nsys.stdin.read()\n")
        self.assertEqual(p.stdout.readline().strip(), "ready")
        self.assertEqual(self.h.cleans()[0]["state"], "running")
        self.assertEqual(self.h.clear(), (False, "A clean is running. Try again when it has finished."))
        p.kill()
        p.wait()
        self.assertEqual(self.h.cleans()[0]["state"], "interrupted")
        self.assertEqual(self.h.clear(), (True, ""))
        self.assertEqual(self.h.cleans(), [])

    def test_running_in_this_process(self):
        c = self.h.begin_clean("page", [item("a")], 1)
        self.assertEqual(self.h.cleans()[0]["state"], "running")
        self.assertFalse(self.h.clear()[0])
        c.end(2)
        self.assertEqual(self.h.cleans()[0]["state"], "done")
        self.assertEqual([n for n in os.listdir(self.dir) if n.startswith("running-")], [])

    def test_broken_and_newer_lines_skipped(self):
        self.one()
        with open(self.path("cleans.jsonl"), "ab") as f:
            f.write(b'[]\n\xff\xfe\x00\n{"v": 2, "ev": "start", "id": "n", "t": 1, "items": []}\n'
                    b'{"v": 1, "ev": "start", "id": 5}\n{"v": 1, "ev": "sta')
        self.now += 60
        self.one()
        self.assertEqual([c["state"] for c in self.h.cleans()], ["done", "done"])

    def test_two_writers(self):
        code = ("for i in range(50):\n"
                "    c = h.begin_clean('cli', [item('a')], 1)\n    c.outcome('a', 'done')\n    c.end(2)\n"
                "    assert c.ok\n")
        ps = [self.child(code), self.child(code)]
        self.assertEqual([p.wait(60) for p in ps], [0, 0])
        got = self.h.cleans()
        self.assertEqual(len(got), 100)
        self.assertTrue(all(c["state"] == "done" and c["items"][0]["status"] == "done" for c in got))

    def test_unwritable_folder(self):
        os.makedirs(self.dir)
        os.chmod(self.dir, 0o500)
        self.addCleanup(os.chmod, self.dir, 0o700)
        c = self.one()
        self.assertFalse(c.ok)
        self.assertFalse(self.h.save_scan(snap(NOON)))
        self.assertFalse(self.h.settle(c.id, 5))

    def test_file_in_place_of_the_folder(self):
        os.makedirs(os.path.dirname(self.dir))
        with open(self.dir, "w") as f:
            f.write("mine")
        self.assertFalse(self.one().ok)
        self.h.clear()
        with open(self.dir) as f:
            self.assertEqual(f.read(), "mine")

    def test_lock_busy_gives_up(self):
        self.one()
        with open(self.path("write.lock"), "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            t0 = time.time()
            c = self.h.begin_clean("page", [item("a")], 1)
            self.assertFalse(c.ok)
            for n in range(5):
                c.outcome("a", "done")
            self.assertLess(time.time() - t0, 2)

    def test_symlinked_folder(self):
        other = os.path.join(self.home, "other")
        os.makedirs(other)
        with open(os.path.join(other, "cleans.jsonl"), "w") as f:
            f.write("mine")
        os.makedirs(os.path.dirname(self.dir))
        os.symlink(other, self.dir)
        self.assertFalse(self.one().ok)
        self.assertFalse(self.h.save_scan(snap(NOON)))
        self.h.clear()
        self.assertEqual(os.listdir(other), ["cleans.jsonl"])
        with open(os.path.join(other, "cleans.jsonl")) as f:
            self.assertEqual(f.read(), "mine")

    def test_modes(self):
        self.one()
        self.h.save_scan(snap(NOON))
        self.assertEqual(stat.S_IMODE(os.stat(self.dir).st_mode), 0o700)
        for n in ("cleans.jsonl", "scans.jsonl"):
            self.assertEqual(stat.S_IMODE(os.stat(self.path(n)).st_mode), 0o600)

    def test_outcome_status(self):
        for args, want in ((("path", True, ""), "done"), (("trash", True, ""), "trashed"),
                           (("finder-trash", True, ""), "trashed"),
                           (("path", False, "REFUSED: x"), "refused"), (("path", False, "x"), "failed")):
            self.assertEqual(hist.outcome_status(*args), want)


class ScanTests(HistoryTestCase):
    def test_one_scan_per_day(self):
        for t in (NOON, NOON + 3600, NOON + DAY):
            self.now = t
            self.assertTrue(self.h.save_scan(snap(t)))
        self.assertEqual([s["t"] for s in self.h.scans()], [NOON + 3600, NOON + DAY])

    def write_scans(self, *days_ago):
        os.makedirs(self.dir, exist_ok=True)
        with open(self.path("scans.jsonl"), "w") as f:
            for d in days_ago:
                f.write(json.dumps(snap(NOON - d * DAY)) + "\n")

    def kept(self):
        return [(round((NOON - s["t"]) / DAY), s["items"] is not None) for s in self.h.scans()]

    def test_thinning(self):
        self.write_scans(800, 200, 89)
        self.h.save_scan(snap(NOON))
        self.assertEqual(self.kept(), [(200, False), (89, True), (0, True)])

    def test_thinning_keeps_the_last_scan_before_today(self):
        self.write_scans(300, 200)
        self.h.save_scan(snap(NOON))
        self.h.save_scan(snap(NOON))
        self.assertEqual(self.kept(), [(300, False), (200, True), (0, True)])

    def test_clear(self):
        self.h.begin_clean("page", [item("a")], 1).end(2)
        self.h.save_scan(snap(NOON))
        with open(self.path("keep.txt"), "w") as f:
            f.write("x")
        self.assertEqual(self.h.clear(), (True, ""))
        self.assertEqual((self.h.cleans(), self.h.scans()), ([], []))
        self.assertFalse(os.path.exists(self.path("cleans.jsonl")))
        self.assertFalse(os.path.exists(self.path("scans.jsonl")))
        self.assertTrue(os.path.exists(self.path("keep.txt")))

    def test_reading_creates_nothing(self):
        self.assertEqual((self.h.cleans(), self.h.scans()), ([], []))
        self.assertEqual(self.h.clear(), (True, ""))
        self.assertEqual(os.listdir(self.home), [])


if __name__ == "__main__":
    unittest.main()
