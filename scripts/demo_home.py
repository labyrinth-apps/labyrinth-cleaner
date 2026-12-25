#!/usr/bin/env python3
"""Build a fake home folder for trying the page or a debug app by hand.

    python3 scripts/demo_home.py DIR [--history]

DIR must not exist yet. Prints the home folder to pass to --home / --fixture-home.
It is the tests' fixture home, with a few folders padded (about 180 MB in all), so
sizes, the disk map and the totals look like something.

--history adds a past: daily scans up to 8 days ago with a smaller DerivedData (padded to
600 MB, so it passes the growth threshold), one finished and one interrupted clean, and
Documents/Projects as a saved project folder. Run the page without --projects to see it:
that flag turns comparing off.
"""

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tests")]

import devclean_core as core  # noqa: E402
import devclean_growth as growth  # noqa: E402
import devclean_history as hist  # noqa: E402
import devclean_report as report  # noqa: E402
from test_devclean import fixture_sim, make_home  # noqa: E402

# One item each from the safe, "costs time" and "check first" groups.
PADDING_MB = {
    "Library/Developer/Xcode/DerivedData/App-abc": 80,
    "Documents/Projects/web_app/node_modules": 60,
    ".gradle/caches/9.10.0": 40,
}


DAY = 86400


def add_history(home: str) -> None:
    core.add_project_folder(home, os.path.join(home, "Documents", "Projects"))
    cfg = core.Config(home=home)
    res = core.scan(cfg, fixture_sim(), xcode_check=lambda: False, env=core.Env.fake())
    segments = report.disk_map(res, report.measure_extras(cfg))
    now, total = time.time(), res.total_bytes
    # Free space over the days, as a share of the disk; the last one is just above today's.
    shares = (0.06, 0.05, 0.045, 0.03, 0.02, 0.08, 0.075, 0.06, 0.03)
    history = hist.History(home)
    for n, share in enumerate(shares + (None,)):
        s = growth.snapshot(res, cfg, segments, now - (17 - n) * DAY)
        s["free"] = min(total, res.free_bytes + (900_000_000 if share is None else int(total * share)))
        for i in s["items"]:
            if i["k"] == "derived-data":
                i["s"] = 40_000_000
        history.save_scan(s)

    def item(key, category, label, size, kind="path", path=None):
        path = path or os.path.join(home, key)
        return core.Item(key=key, category=category, label=label, tier=core.SAFE, kind=kind,
                         size=size, path=path, deletes=core.tilde(path, home))
    done = [item("Library/Developer/Xcode/DerivedData", "Cache", "Xcode DerivedData", 18_000_000_000),
            item(".npm/_cacache", "Cache", "npm cache", 2_400_000_000),
            item("Downloads/Old-app.dmg", "Downloads", "Old-app.dmg", 1_200_000_000, "trash"),
            item("runtime", "Simulator", "iOS 18.2 (22C150)", 7_900_000_000, "runtime")]
    c = hist.History(home, clock=lambda: now - 12.1 * DAY).begin_clean("app", done, res.free_bytes)
    for i, status, message in zip(done, ("done", "done", "trashed", "refused"),
                                  ("", "", "", "REFUSED: a simulator on it is running")):
        c.outcome(i.key, status, message)
    c.end(res.free_bytes + 20_400_000_000)
    cut = [item(".gradle/caches/8.14", "Gradle", "Gradle caches 8.14", 900_000_000),
           item("Documents/Projects/web_app/node_modules", "Web", "web_app/node_modules", 700_000_000)]
    c = hist.History(home, clock=lambda: now - 3.3 * DAY).begin_clean("cli", cut, res.free_bytes)
    c.outcome(cut[0].key, "done")
    c.abandon()                             # as if the process died here


def main() -> int:
    args = sys.argv[1:]
    history = "--history" in args
    if history:
        args.remove("--history")
    if len(args) != 1 or args[0].startswith("-"):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    base = os.path.realpath(args[0])
    if os.path.lexists(base):
        print(f"demo_home: {base} already exists; pass a new folder", file=sys.stderr)
        return 1
    os.makedirs(base)
    home = make_home(base)
    padding = dict(PADDING_MB)
    if history:
        padding["Library/Developer/Xcode/DerivedData/App-abc"] = 600
    for rel, mb in padding.items():
        with open(os.path.join(home, rel, "padding.bin"), "wb") as f:
            for _ in range(mb):
                f.write(b"x" * 1_000_000)
    if history:
        add_history(home)
    print(home)
    return 0


if __name__ == "__main__":
    sys.exit(main())
