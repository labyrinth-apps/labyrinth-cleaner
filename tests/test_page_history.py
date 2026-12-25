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

    def test_a_row_that_shares_a_lot_is_not_folded(self):
        got = self.run_js("""
          S.data = base({ small_bytes: 2e7, rows: [row("a", { size: 10 }), row("b", { size: 10, shared: 4 * GB }), row("c", { size: 10, shared: 5 })] });
          const card = groupCard(GROUPS.find(g => g.id === "safe"), rowsOf("safe"));
          out.shown = find(card, x => x.attrs && x.attrs["data-row"]).map(x => x.attrs["data-row"]);
        """)
        self.assertEqual(got["shown"], ["b"])

    def test_confirming_models_that_share_files(self):
        got = self.run_js("""
          const say = async ids => { S.sel = new Set(ids); await openModal(); const t = textOf($("mSub")); closeModal(); return t; };
          S.data = base({ small_bytes: 2e7, rows: [row("a", { shared: 4 * GB }), row("b", { shared: 4 * GB }), row("c", { shared: 5 }), row("d")] });
          out.both = await say(["a", "b"]); out.one = await say(["a", "d"]); out.none = await say(["c", "d"]);
        """)
        more = "Models that share files can free more than this when you remove them together."
        self.assertIn(more, got["both"])
        self.assertNotIn(more, got["one"] + got["none"])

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



class HistoryScreenTests(PageCase):
    SETUP = """
      document.createElementNS = (_, t) => new Node(t);
      const it = (label, status, extra) => Object.assign({ key: label, category: "Cache", label, path: "/h/x/" + label, deletes: "~/x/" + label,
        kind: "path", size: 2 * GB, upper_bound: false, status, message: "" }, extra);
      const clean = extra => Object.assign({ id: "c1", t: at(YEAR, 1, 21, 14, 2), source: "app", state: "done", freed: 31.2 * GB, items: [
        it("DerivedData", "done"), it("npm", "done"), it("Old.dmg", "trashed", { kind: "trash" })] }, extra);
      const point = n => ({ t: at(YEAR, 1, n), free: n * GB, total: 100 * GB });
      const data = extra => Object.assign({ cleans: [clean()], chart: [], since: at(2026, 12, 25), folder: "~/L" }, extra);
      const heads = () => find($("histList"), cls("hc-head")).map(textOf);
      const items = () => find($("histList"), cls("hi")).map(r => [textOf(find(r, cls("hi-name"))[0]), textOf(find(r, cls("hi-out"))[0])]);
    """

    def js(self, body):
        return self.run_js(self.SETUP + body)

    def test_clean_lines(self):
        got = self.js("""
          const line = extra => { renderHistory(data({ cleans: [clean(extra)] }), ""); return heads()[0]; };
          out.done = line({});
          out.page = line({ source: "page" }); out.cli = line({ source: "cli" });
          out.mixed = line({ items: [it("a", "done"), it("b", "refused"), it("c", "failed"), it("d", "cancelled")] });
          out.trash = line({ freed: 0, items: [it("a", "trashed")] });
          out.running = line({ state: "running", freed: null, items: [it("a", "done"), it("b", null)] });
          out.cut = line({ state: "interrupted", freed: null, items: [it("a", "done"), it("b", null)] });
        """)
        self.assertEqual(got["done"], "21 Jan, 14:02 · App · freed 31.2 GB · 2 deleted, 1 to Trash")
        self.assertIn(" · Browser page · ", got["page"])
        self.assertIn(" · Command line · ", got["cli"])
        self.assertTrue(got["mixed"].endswith("1 deleted, 1 refused, 1 failed, 1 not deleted"), got["mixed"])
        self.assertEqual(got["trash"], "21 Jan, 14:02 · App · 1 to Trash")
        self.assertEqual(got["running"], "21 Jan, 14:02 · App · In progress · 1 deleted")
        self.assertEqual(got["cut"], "21 Jan, 14:02 · App · Interrupted · 1 deleted, 1 not known")

    def test_outcomes(self):
        got = self.js("""
          H.open.add("c1");
          const items_ = [it("a", "done"), it("b", "trashed"), it("c", "refused", { message: "REFUSED: in use" }),
            it("d", "failed", { message: "Permission denied" }), it("e", "failed", { kind: "docker", message: "no answer" }), it("f", "cancelled"), it("g", null)];
          renderHistory(data({ cleans: [clean({ state: "interrupted", freed: null, items: items_ })] }), "");
          out.cut = items();
          renderHistory(data({ cleans: [clean({ state: "running", freed: null, items: [it("g", null)] })] }), "");
          out.running = items();
        """)
        self.assertEqual(got["cut"], [
            ["a", "Deleted"], ["b", "Moved to Trash"], ["c", "Refused: in use"],
            ["d", "Failed: Permission denied. It may be partly deleted."], ["e", "Failed: no answer"],
            ["f", "Not deleted: stopped before this one"],
            ["g", "Not known: the app stopped before this was recorded"]])
        self.assertEqual(got["running"], [["g", "Waiting"]])

    def test_items_show_only_when_open(self):
        got = self.js("""
          renderHistory(data(), ""); out.closed = items().length;
          const head = find($("histList"), cls("hc-head"))[0];
          out.before = head.attrs["aria-expanded"];
          H.data = data(); head.handlers.click();
          out.opened = items().length; out.after = find($("histList"), cls("hc-head"))[0].attrs["aria-expanded"];
        """)
        self.assertEqual(got, {"closed": 0, "before": "false", "opened": 3, "after": "true"})

    def test_search(self):
        got = self.js("""
          const two = data({ cleans: [clean(), clean({ id: "c2", items: [it("x", "done", { path: "/h/Deep/Folder", deletes: "" })] })] });
          renderHistory(two, "deriveddata"); out.label = [heads().length, items().map(i => i[0])];
          renderHistory(two, "deep/fold"); out.path = [heads().length, items().map(i => i[0])];
          renderHistory(two, "~/x/npm"); out.deletes = items().map(i => i[0]);
          renderHistory(two, "zzz"); out.none = textOf($("histList"));
          renderHistory(data({ cleans: [], since: null }), "zzz"); out.empty_search = textOf($("histList"));
          renderHistory(data({ cleans: [] }), ""); out.empty = textOf($("histList"));
        """)
        self.assertEqual(got["label"], [1, ["DerivedData"]])
        self.assertEqual(got["path"], [1, ["x"]])
        self.assertEqual(got["deletes"], ["npm"])
        self.assertEqual(got["none"], "No record of this. History starts on 25 Dec 2026.")
        self.assertEqual(got["empty_search"], "No record of this. History is empty.")
        self.assertEqual(got["empty"], "No cleans yet. What you clean from now on is listed here.")

    def test_chart(self):
        got = self.js("""
          renderHistory(data({ chart: [point(1), point(2)] }), ""); out.two = $("histChart").hidden;
          renderHistory(data({ chart: [point(9), point(4), point(12)].sort((a, b) => a.t - b.t).map((p, i) => i === 1 ? { ...p, free: 2 * GB } : p) }), "");
          out.three = $("histChart").hidden;
          out.label = $("histSvg").attrs["aria-label"];
          out.dates = [textOf($("histFrom")), textOf($("histTo"))];
          out.nums = textOf($("histNums"));
        """)
        self.assertEqual((got["two"], got["three"]), (True, False))
        self.assertEqual(got["dates"], ["4 Jan", "12 Jan"])
        self.assertEqual(got["nums"], "Lowest 2.0 GB on 9 Jan · Latest 12.0 GB")
        self.assertEqual(got["label"], "Free space from 4 Jan to 12 Jan. Lowest 2.0 GB on 9 Jan. Latest 12.0 GB.")

    def test_clear_asks_first(self):
        got = self.js("""
          const calls = []; let answer = { status: 409, data: { error: "A clean is running. Try again when it has finished." } };
          api = async (m, p) => { calls.push(m + " " + p); return m === "POST" ? answer : { status: 200, data: data({ cleans: [] }) }; };
          $("histClear").handlers.click();
          out.asked = [calls.length, $("histConfirm").hidden];
          $("histNo").handlers.click();
          out.cancelled = [calls.length, $("histConfirm").hidden];
          $("histClear").handlers.click();
          await $("histYes").handlers.click();
          out.busy = [calls.splice(0), $("histErr").hidden, textOf($("histErr"))];
          answer = { status: 200, data: { ok: true } };
          await $("histYes").handlers.click();
          out.ok = [calls, $("histErr").hidden, $("histConfirm").hidden];
        """)
        self.assertEqual(got["asked"], [0, False])
        self.assertEqual(got["cancelled"], [0, True])
        self.assertEqual(got["busy"], [["POST /api/history/clear"], False,
                                       "A clean is running. Try again when it has finished."])
        self.assertEqual(got["ok"], [["POST /api/history/clear", "GET /api/history"], True, True])

    def test_back_while_clearing_leaves_history_closed(self):
        got = self.js("""
          api = async () => ({ status: 200, data: data() });
          await openHistory();
          let release; api = m => m === "POST" ? new Promise(r => { release = r; }) : Promise.resolve({ status: 200, data: data() });
          const done = $("histYes").handlers.click();
          closeHistory(); release({ status: 200, data: { ok: true } }); await done;
          out.shown = H.shown;
        """)
        self.assertIs(got["shown"], False)

    def test_open_load_error_and_close(self):
        got = self.js("""
          api = async () => ({ status: 500, data: null });
          await openHistory();
          out.open = [$("historyView").hidden, $("app").classList.contains("viewing-history"), textOf($("histList"))];
          closeHistory();
          out.closed = [$("historyView").hidden, $("app").classList.contains("viewing-history")];
        """)
        self.assertEqual(got["open"], [False, True, "Couldn't load history.Try again"])
        self.assertEqual(got["closed"], [True, False])

    def test_names_stay_text(self):
        got = self.js("""
          H.open.add("c1");
          renderHistory(data({ cleans: [clean({ items: [it("<img src=x>", "refused", { message: "<b>x</b>" })] })] }), "");
          out.items = items(); out.tags = find($("histList"), x => x.tag === "img" || x.tag === "b" && textOf(x) === "x").length;
        """)
        self.assertEqual(got["items"], [["<img src=x>", "Refused: <b>x</b>"]])
        self.assertEqual(got["tags"], 0)


if __name__ == "__main__":
    unittest.main()
