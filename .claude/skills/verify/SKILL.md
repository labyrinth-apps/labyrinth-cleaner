---
name: verify
description: Checks a Labyrinth Cleaner change by running the page, the devclean command or a debug build of the Mac app against a fake home folder, with screenshots. Use after changing the UI, scanning, cleaning or the app, before committing or saying the change works, and when asked to run, try, demo or screenshot the app.
---

# Verify a change

Everything here runs against a fake home, so nothing real is scanned or deleted. Don't leave out `--home` or `--fixture-home`: without it, the real home is used. Run the commands from the repository root.

## 1. Make a fake home

```sh
python3 scripts/demo_home.py DIR
```

`DIR` is a new folder in your scratch space. It prints `HOME_DIR`, used below. If the change needs something the fake home lacks, add it to that folder by hand.

For history or the "what grew" card, add `--history`: the home gets older scans, a finished and an interrupted clean, and its project folder saved in the settings. Then run the page **without** `--projects`, which turns comparing off.

For Ollama, LM Studio or the package caches, add `--models` and run the page with `--fake-ollama NAMES` (the models in use, may be empty). If the Ollama, Go, Cargo, Bun, Yarn or conda code changed, also run `scripts/check_real_tools.py LAB`: it needs the real tools in a throwaway folder and says where they go.

## 2. Run the part that changed

**The page.** Keep it running in the background and open the URL it prints:

```sh
python3 devclean ui --no-open --home HOME_DIR --projects HOME_DIR/Documents/Projects --simctl-fixture tests/fixtures/real_2026-11-11
```

Add `--fake-brew tests/fixtures/brew` for Homebrew rows. Stop it with Ctrl-C or SIGTERM when done.

**The command line:**

```sh
python3 devclean --dry-run --select all --min-size 0 --home HOME_DIR --projects HOME_DIR/Documents/Projects --no-simulators
```

**The Mac app**, for changes in `app/`:

```sh
scripts/build_app.sh --debug
"build/Labyrinth Cleaner.app/Contents/MacOS/LabyrinthCleaner" --fixture-home HOME_DIR
```

Build first every time: `build/` may hold a release build, which ignores `--fixture-home` and scans the real home. `HOME_DIR` must be absolute, or the flag is ignored. The app doesn't scan `Documents/Projects` by default, so those rows are missing.

## 3. Look at it

- Go through the whole flow the change touches: scan, tick, **Review & clean**, the result after cleaning.
- Try one thing that should be refused or fail, such as an item that changed after the scan.
- Take a screenshot of each screen that changed, at a normal and a narrow window width, and look at it before showing it. Check for:
  - content bunched into one corner, or large empty areas
  - text that is hard to read against its background
  - "devclean" where the user should see "Labyrinth Cleaner"
  - a wait with no loading indicator
  - a refused or locked item that doesn't say how to fix it

## 4. Report

Run both test suites (see `CLAUDE.md`). Show their result, the screenshots, what you tried that should fail, and anything you couldn't check.
