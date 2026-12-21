#!/usr/bin/env python3
"""Build a fake home folder for trying the page or a debug app by hand.

    python3 scripts/demo_home.py DIR

DIR must not exist yet. Prints the home folder to pass to --home / --fixture-home.
It is the tests' fixture home, with a few folders padded (about 180 MB in all), so
sizes, the disk map and the totals look like something.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tests")]

from test_devclean import make_home  # noqa: E402

# One item each from the safe, "costs time" and "check first" groups.
PADDING_MB = {
    "Library/Developer/Xcode/DerivedData/App-abc": 80,
    "Documents/Projects/web_app/node_modules": 60,
    ".gradle/caches/9.10.0": 40,
}


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    base = os.path.realpath(sys.argv[1])
    if os.path.lexists(base):
        print(f"demo_home: {base} already exists; pass a new folder", file=sys.stderr)
        return 1
    os.makedirs(base)
    home = make_home(base)
    for rel, mb in PADDING_MB.items():
        with open(os.path.join(home, rel, "padding.bin"), "wb") as f:
            for _ in range(mb):
                f.write(b"x" * 1_000_000)
    print(home)
    return 0


if __name__ == "__main__":
    sys.exit(main())
