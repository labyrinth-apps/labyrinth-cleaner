"""The growth card and the History screen, run in node against the page tests' small DOM."""

import json
import os
import re
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from test_ui_server import PAGE_HARNESS, ROOT  # noqa: E402

HELPERS = r"""
const textOf = n => n.text !== undefined ? n.text : (n.textContent || "") + (n.kids || []).map(k => typeof k === "string" ? k : textOf(k)).join("");
const find = (n, f) => { const out = []; (function w(x) { if (!x || typeof x === "string") return; if (f(x)) out.push(x); (x.kids || []).forEach(w); })(n); return out; };
const cls = c => x => (x.className || "").split(" ").includes(c);
const row = (id, extra) => Object.assign({ id, group: "safe", kind: "path", keys: [id], size: 1, warning: "", segment: "caches", category: "Cache",
  members: [{ key: id, label: id, size: 1, deletes: "" }], label: id, cost: "", restore: "", deletes: "", path: "" }, extra);
const at = (y, m, d, h = 12, min = 0) => new Date(y, m - 1, d, h, min).getTime() / 1000;
const YEAR = new Date().getFullYear();
const base = extra => Object.assign({ scan_id: "s", home: "/h", trash_helper: true, disk: { free: 10, total: 100 }, small_bytes: 0, segments: [],
  rows: [row("dd"), row("a", { size: 0 })], warnings: [], growth: null, history_saved: true, settled: null }, extra);
const GB = 1e9;
"""


@unittest.skipUnless(shutil.which("node"), "needs node")
class PageCase(unittest.TestCase):
    def run_js(self, body):
        with open(os.path.join(ROOT, "ui", "index.html"), encoding="utf-8") as f:
            script = re.search(r"<script>(.*)</script>", f.read(), re.S).group(1)
        js = (PAGE_HARNESS.split("/*PAGE*/")[0] + script + "\n;(async () => {\n" + HELPERS
              + "await new Promise(r => setTimeout(r, 0));\nconst out = {};\n" + body
              + "\nconsole.log(JSON.stringify(out)); process.exit(0);\n})()"
              ".catch(e => { console.error(e && e.stack || e); process.exit(1); });")
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.strip().splitlines()[-1])


class GrowthCardTests(PageCase):
    def card(self, growth, extra="{}"):
        return self.run_js("""
          S.data = base(Object.assign({ growth: %s }, %s));
          renderGrowth(S.data);
          out.hidden = $("growth").hidden;
          out.title = textOf($("growthTitle"));
          out.rows = find($("growthRows"), cls("grow-row")).map(r => (r.kids || []).filter(k => typeof k !== "string").map(textOf));
          out.note = $("growthNote").hidden ? "" : textOf($("growthNote"));
        """ % (growth, extra))

    def ok(self, **kw):
        g = dict(state="ok", since="@", free_delta=-23 * 10**9, freed=0, rows=[], other=0)
        g.update(kw)
        return json.dumps(g).replace('"@"', "at(YEAR, 1, 8)")

    def test_titles(self):
        for delta, want in ((-23 * 10**9, "Since 8 Jan: 23.0 GB less free space."),
                            (4 * 10**9, "Since 8 Jan: 4.0 GB more free space."),
                            (-499_999_999, "Since 8 Jan: about the same free space."),
                            (499_999_999, "Since 8 Jan: about the same free space.")):
            self.assertEqual(self.card(self.ok(free_delta=delta))["title"], want)

    def test_freed(self):
        self.assertEqual(self.card(self.ok(freed=31 * 10**9))["title"],
                         "Since 8 Jan: 23.0 GB less free space. You freed 31.0 GB in that time.")
        self.assertNotIn("You freed", self.card(self.ok(freed=499_999_999))["title"])

    def test_other_year(self):
        g = self.ok().replace("at(YEAR, 1, 8)", "at(2024, 12, 18)")
        self.assertIn("Since 18 Dec 2024: ", self.card(g)["title"])

    def test_rows(self):
        rows = [dict(key="dd", label="Xcode DerivedData", delta=18 * 10**9, new=False),
                dict(key="gone", label="Model", delta=5_200_000_000, new=True)]
        got = self.card(self.ok(rows=rows, other=900_000_000))
        self.assertEqual(got["rows"], [["Xcode DerivedData", "+18.0 GB", "Show"], ["Model", "New, 5.2 GB", ""],
                                       ["Everything else", "+900.0 MB", ""]])
        self.assertEqual(self.card(self.ok(rows=rows, other=-6 * 10**9))["rows"][-1],
                         ["Everything else", "−6.0 GB", ""])
        self.assertEqual(len(self.card(self.ok(rows=rows, other=-499_999_999))["rows"]), 2)

    def test_nothing_grew(self):
        self.assertEqual(self.card(self.ok())["note"], "Nothing grew by more than 500 MB since 8 Jan.")

    def test_waiting_hidden_and_unsaved(self):
        got = self.card('{"state": "waiting"}')
        self.assertEqual((got["hidden"], got["title"], got["note"]),
                         (False, "", "From tomorrow, this shows what grew since today's scan."))
        self.assertTrue(self.card("null")["hidden"])
        unsaved = "This scan couldn't be saved, so it can't be compared later."
        self.assertEqual(self.card("null", "{ history_saved: false }")["note"], unsaved)
        self.assertIn(unsaved, self.card(self.ok(), "{ history_saved: false }")["note"])
        self.assertEqual(self.card('{"state": "waiting"}', "{ history_saved: false }")["note"], unsaved)

    def test_show_never_ticks(self):
        got = self.run_js("""
          S.data = base({ small_bytes: 1e7, rows: [row("web", { members: [{ key: "web:x/node_modules", label: "n", size: 1, deletes: "" }] }), row("b"),
            row("app", { group: "apps", segment: "apps" })] });
          S.sel = new Set(["b"]); S.filter = "check"; S.seg = "xcode";
          showRow("web:x/node_modules");
          out.after = [[...S.sel], S.filter, S.seg, S.expanded.has("safe")];
          out.marked = find($("groups"), x => x.attrs && x.attrs["data-row"] === "web").length;
          showRow("segment:apps");
          out.segment = [[...S.sel], S.filter, S.seg];
          out.can = [canShow("web:x/node_modules"), canShow("gone"), canShow("segment:apps"), canShow("segment:homebrew")];
        """)
        self.assertEqual(got["after"], [["b"], "all", None, True])
        self.assertEqual(got["marked"], 1)
        self.assertEqual(got["segment"], [["b"], "all", "apps"])
        self.assertEqual(got["can"], [True, False, True, False])

    def test_banner_uses_settled(self):
        got = self.run_js("""
          const job = { free_before: 1000 * GB, free_now: 1000 * GB, recorded: true, items: [
            { key: "a", label: "a", size: 5 * GB, status: "done", message: "" }] };
          scan = async () => ({ disk: { free: 1 }, settled: { free_before: 100 * GB, free_after: 131 * GB, freed: 31 * GB } });
          S.job = "j"; await finishJob(job);
          out.settled = [textOf($("bTitle")), textOf($("bSub"))];
          scan = async () => ({ disk: { free: 1003 * GB }, settled: null });
          job.recorded = false;
          S.job = "j"; await finishJob(job);
          out.fallback = [textOf($("bTitle")), textOf($("bSub"))];
        """)
        self.assertEqual(got["settled"], ["Freed 31.0 GB", "100.0 GB → 131.0 GB free"])
        self.assertEqual(got["fallback"][0], "Freed 3.0 GB")
        self.assertIn("This clean couldn't be saved to History.", got["fallback"][1])


if __name__ == "__main__":
    unittest.main()
