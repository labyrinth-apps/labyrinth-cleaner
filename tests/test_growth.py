"""What grew between two scans. Pure data: nothing here reads the disk except fingerprint()."""

import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import devclean_core as core  # noqa: E402
import devclean_growth as growth  # noqa: E402

DAY = 86400
GB = 10 ** 9
NOW = time.mktime((2026, 12, 25, 12, 0, 0, 0, 0, -1))
ROOT = "/h/Projects"


def it(key, gb, cat="Cache", path=None):
    return {"k": key, "c": cat, "l": key.upper(), "s": int(gb * GB), "p": path}


def snap(days_ago=0, items=(), used=100, total=500, **kw):
    s = {"v": 1, "t": NOW - days_ago * DAY, "fp": "f1", "total": total * GB,
         "free": int((total - used) * GB), "segments": {}, "roots": [ROOT], "unmeasured": [],
         "items": list(items)}
    s.update(kw)
    return s


def compare(cur, *old, cleans=(), now=NOW):
    return growth.compare(cur, list(old), list(cleans), now)


class CompareTests(unittest.TestCase):
    def rows(self, old_items, new_items, old_kw=None, new_kw=None):
        return compare(snap(0, new_items, **(new_kw or {})), snap(8, old_items, **(old_kw or {})))["rows"]

    def test_grew(self):
        self.assertEqual(self.rows([it("dd", 10)], [it("dd", 28)]),
                         [{"key": "dd", "label": "DD", "delta": 18_000_000_000, "new": False}])

    def test_rows_add_up(self):
        cases = ((snap(0, [it("a", 20)], used=112), snap(8, [it("a", 10)])),
                 (snap(0, [it("a", 20), it("b", 1)], used=104), snap(8, [it("a", 10), it("b", 7)])),
                 (snap(0, [it(str(n), n + 1) for n in range(1, 8)], used=140),
                  snap(8, [it(str(n), 1) for n in range(1, 8)])))
        for cur, old in cases:
            g = compare(cur, old)
            self.assertEqual(sum(r["delta"] for r in g["rows"]) + g["other"], -g["free_delta"])
        self.assertEqual([r["key"] for r in g["rows"]], ["7", "6", "5", "4", "3"])
        self.assertEqual(compare(*cases[1])["other"], -6 * GB)

    def test_threshold(self):
        old = [dict(it("a", 0), s=0), dict(it("b", 0), s=0)]
        new = [dict(it("a", 0), s=499_999_999), dict(it("b", 0), s=500_000_000)]
        self.assertEqual([r["key"] for r in self.rows(old, new)], ["b"])

    def test_picks_week_old(self):
        got = compare(snap(), snap(20), snap(8), snap(6), snap(1))
        self.assertEqual((got["state"], got["since"]), ("ok", NOW - 8 * DAY))
        self.assertEqual(compare(snap(), snap(6), snap(1))["since"], NOW - 6 * DAY)

    def test_last_night_counts(self):
        late = time.mktime((2026, 12, 24, 23, 50, 0, 0, 0, -1))
        early = time.mktime((2026, 12, 25, 0, 10, 0, 0, 0, -1))
        self.assertEqual(compare(snap(t=early), snap(t=late), now=early)["state"], "ok")
        self.assertEqual(compare(snap(), snap(t=early)), {"state": "waiting"})
        self.assertEqual(compare(snap()), {"state": "waiting"})

    def test_other_disk(self):
        self.assertEqual(compare(snap(total=1000), snap(8)), {"state": "waiting"})
        self.assertEqual(compare(snap(total=502), snap(8))["state"], "ok")

    def test_future_snapshot_ignored(self):
        self.assertEqual(compare(snap(), snap(-1)), {"state": "waiting"})

    def test_back_after_months(self):
        self.assertEqual(compare(snap(), snap(200))["since"], NOW - 200 * DAY)
        self.assertEqual(compare(snap(), dict(snap(200), items=None)), {"state": "waiting"})

    def test_aged_items_not_new(self):
        new = [it("download:x.dmg", 5, "Downloads"), it("log:x", 5, "Logs"), it("tmp:x", 5, "Temp"),
               it("app:/A.app", 5, "Applications")]
        self.assertEqual(self.rows([], new), [])

    def test_downloads_total_counts(self):
        rows = self.rows([it("downloads", 5, "Protected")], [it("downloads", 9, "Protected")])
        self.assertEqual([(r["key"], r["delta"]) for r in rows], [("downloads", 4 * GB)])

    def test_first_model_is_new(self):
        rows = self.rows([], [it("hfmodel:x", 40, "AI models", ROOT + "/x")])
        self.assertEqual([(r["delta"], r["new"]) for r in rows], [(40 * GB, True)])

    def test_new_scanner_not_new(self):
        g = compare(snap(0, [it("cargo", 40)], used=140, fp="f2"), snap(8))
        self.assertEqual((g["rows"], g["other"]), ([], 40 * GB))

    def test_added_project_folder_not_new(self):
        new = [it("web:x", 5, "Web", "/h/work/x/node_modules")]
        kw = {"roots": [ROOT, "/h/work"]}
        self.assertEqual(self.rows([], new, new_kw=kw), [])
        self.assertEqual(len(self.rows([], new, old_kw=kw, new_kw=kw)), 1)

    def test_renamed_project_is_not_growth(self):
        old = [it("web:a", 5, "Web", ROOT + "/a/node_modules")]
        self.assertEqual(self.rows(old, [it("web:b", 5.1, "Web", ROOT + "/b/node_modules")]), [])
        # Only the difference counts, and one gone item excuses one new item.
        rows = self.rows([it("web:a", 20, "Web")], [it("web:b", 21, "Web"), it("web:c", 20.5, "Web")])
        self.assertEqual([(r["key"], r["new"]) for r in rows], [("web:b", True), ("web:c", False)])
        self.assertEqual(rows[1]["delta"], GB // 2)
        # Another category, or a very different size, is something else.
        self.assertEqual(len(self.rows(old, [it("hfmodel:b", 5, "AI models")])), 1)
        self.assertEqual(len(self.rows(old, [it("web:b", 9, "Web")])), 1)

    def test_unmeasured_skipped(self):
        old, new = [it("browser:c:caches", 1, "Browser")], [it("browser:c:caches", 9, "Browser")]
        for entry in ("Browser", "browser:c:caches", "browser:c:"):
            for kw in ("old_kw", "new_kw"):
                self.assertEqual(self.rows(old, new, **{kw: {"unmeasured": [entry]}}), [], (entry, kw))
        self.assertEqual(len(self.rows(old, new, old_kw={"unmeasured": ["browser:c", "Docker"]})), 1)

    def test_segment_totals(self):
        a = {"segments": {"apps": 10 * GB, "homebrew": 1 * GB, "other": 1}}
        b = {"segments": {"apps": 17 * GB, "homebrew": 9 * GB, "other": 90 * GB}}
        pkg = [it("brew:pkg:x", 5, "Homebrew")]
        self.assertEqual([(r["key"], r["label"], r["delta"]) for r in self.rows([], pkg, a, b)],
                         [("segment:homebrew", "Homebrew", 8 * GB), ("segment:apps", "Applications", 7 * GB)])
        self.assertEqual([r["key"] for r in self.rows([], pkg, dict(a, unmeasured=["Homebrew"]), b)],
                         ["segment:apps"])

    def test_docker_and_trash_ignored(self):
        keys = (("docker:images", "Docker"), ("docker:containers", "Docker"), ("empty-trash", "Trash"),
                ("simctl-unavailable", "Simulator"), ("docker:builder", "Docker"))
        rows = self.rows([it(k, 1, c) for k, c in keys], [it(k, 6, c) for k, c in keys])
        self.assertEqual([r["key"] for r in rows], ["docker:builder"])

    def test_freed_since(self):
        def clean(days, freed, state="done"):
            return {"t": NOW - days * DAY, "freed": freed, "state": state}
        g = compare(snap(), snap(8), cleans=[clean(1, 5), clean(3, 7), clean(9, 100),
                                            clean(2, None, "interrupted")])
        self.assertEqual(g["freed"], 12)

    def test_broken_items_skipped(self):
        g = compare(snap(0, [it("a", 9)]), snap(8, [None, {}, {"k": "a", "s": "x"}, it("a", 1)]))
        self.assertEqual(g["rows"][0]["delta"], 8 * GB)


class SnapshotTests(unittest.TestCase):
    def snapshot(self, *items, **kw):
        res = core.ScanResult(items=list(items), warnings=[], free_bytes=5, total_bytes=9,
                              xcode_running=False, **kw)
        cfg = core.Config(home="/nonexistent-home", project_roots=())
        return growth.snapshot(res, cfg, [{"id": "apps", "bytes": 7}], 123.0)

    def item(self, key, size, **kw):
        return core.Item(key=key, category="Cache", label=key, tier=core.SAFE, size=size, path="/x", **kw)

    def test_fields(self):
        s = self.snapshot(self.item("a", 3), unmeasured=frozenset({"Docker"}))
        self.assertEqual(s, {"v": 1, "t": 123.0, "fp": growth.fingerprint(), "total": 9, "free": 5,
                             "segments": {"apps": 7, "ollama": 0}, "roots": [], "unmeasured": ["Docker"],
                             "items": [{"k": "a", "c": "Cache", "l": "a", "s": 3, "p": "/x"}]})

    def test_left_out_items_are_unmeasured(self):
        """Covered rows, upper bounds and unknown sizes: absent, and never "new" later."""
        s = self.snapshot(self.item("avdwipe:x", 9), self.item("avdsnap:x", 3, meta={"covered_by": "avdwipe:x"}),
                          self.item("tool:pnpm", 9, meta={"upper_bound": True}), self.item("big", None))
        self.assertEqual([i["k"] for i in s["items"]], ["avdwipe:x"])
        self.assertEqual(s["unmeasured"], ["avdsnap:x", "big", "tool:pnpm"])

    def test_fingerprint(self):
        self.assertRegex(growth.fingerprint(), r"^[0-9a-f]{16}$")
        self.assertEqual(growth.fingerprint(), growth.fingerprint())


if __name__ == "__main__":
    unittest.main()
