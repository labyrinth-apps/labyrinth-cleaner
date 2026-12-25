# History and "What Grew" Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Record every clean and one scan a day, show what grew on the main page, and add a History screen.

**Architecture:**
- `devclean_history.py` owns the files: clean records, daily snapshots, locks, clearing. It never raises into its callers.
- `devclean_growth.py` is pure: it turns a scan into a snapshot and compares two snapshots.
- `devclean_ui.py` and `devclean` call them around the existing scan and clean code. The safety gate and `execute_item` don't change.

**Tech Stack:** Python 3 standard library, `unittest`; `ui/index.html` (plain JS). No Swift changes.

**Spec:** `docs/superpowers/specs/2026-12-25-history-and-growth-design.md`. Read all of it first.

## Global Constraints

- **Test isolation:** fixture homes only (`make_home`, `cfg_for` from `tests/test_devclean.py`). Every manual run uses `--home`.
- **History never affects a clean:** no history call may raise, or wait more than 1 second for a lock. Nothing in `devclean_core.py` imports the history or growth module.
- **Location:** `<home>/Library/Application Support/Labyrinth Cleaner/History/`, folder 0700, files 0600.
- **Numbers:** `MIN_GROWTH = 500_000_000`, `MAX_ROWS = 5`, `BASELINE_DAYS = 7`, `ITEM_DAYS = 90`, `TOTAL_DAYS = 730`. Sizes display through the existing `human()`.
- **Ages are counted in local calendar days,** so a scan last night and one this morning are 1 day apart.
- **Page:** no `innerHTML`. Names and paths reach the page as text. The user sees "Labyrinth Cleaner", never "devclean". Don't name a page variable `history`: it shadows the browser's.
- **Commits** end with:
  `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`
  `Claude-Session: https://claude.ai/code/session_01U65UcWUCU3LP7enEqUMNHs`
- **Before a commit that changes code,** run the `verify` skill on what changed (repository rule; not for docs or tests).
- **Full suite:** `python3 -m unittest discover -s tests -q`, green before this work: 738 tests.

## Review Focus

1. **A new Mac or a different disk** (history copied over): no comparison across disks whose total size differs by more than 1%. Pinned in Task 3.
2. **The clock was wrong and got fixed:** snapshots dated in the future are never compared with. Pinned in Task 3.
3. **The History folder is a symlink, or a file is in its place:** nothing is recorded, and clearing deletes nothing. Pinned in Task 1.
4. **Lines written by a newer version** (after going back to an older app): skipped, the rest is read. Pinned in Task 1.
5. **Coming back after months:** the first scan compares with the last one, and so does a second scan that day. Pinned in Tasks 1 and 3.

---

### Task 1: The history files

**Files:** Create `devclean_history.py`, `tests/test_history.py`.

**Interfaces (produces):**

```python
def history_dir(home: str) -> str
def outcome_status(kind: str, ok: bool, msg: str) -> str   # done | trashed | refused | failed

class History:
    def __init__(self, home: str, clock=time.time)
    def begin_clean(self, source: str, items: list, free_before: int) -> "CleanRecord"  # source: app | page | cli
    def settle(self, clean_id: str, free_after: int) -> bool
    def cleans(self) -> list      # newest first
    def save_scan(self, snap: dict) -> bool
    def scans(self) -> list       # oldest first
    def clear(self) -> tuple      # (ok, error text)

class CleanRecord:
    id: str
    ok: bool                      # False once any write failed
    def outcome(self, key: str, status: str, message: str = "") -> None
    def end(self, free_after: int) -> None
```

A clean from `cleans()`: `{id, t, ended, source, state, free_before, free_after, freed, items}`. `state` is `done`, `running` or `interrupted`; `freed` is `max(0, after - before)`, or `None` unless done. Each item: `{key, category, label, path, deletes, kind, size, upper_bound, status, message}`, with `status` `None` when no outcome was written.

**File format:**
- `cleans.jsonl`, appended to, one event per line, each with `"v": 1` and the clean's `id`: `start` (all items), `item`, `end`, `settle`.
- `scans.jsonl`, one snapshot per line (Task 3 defines it), rewritten through a temp file and `os.replace`.
- `write.lock`: an exclusive `flock` around every write, tried for up to 1 second.
- `running-<id>.lock`: an exclusive `flock` held from `begin_clean` to `end`. A start with no end is `running` while that lock is held, otherwise `interrupted`.

- [ ] **Step 1: Write the failing tests**

| Test | Asserts |
|------|---------|
| `test_clean_round_trip` | begin with 2 items, outcomes `done` and `refused`, end: `state == "done"`, `freed == 300` for 100 → 400, messages kept |
| `test_freed_never_negative` | before 400, after 100: `freed == 0` |
| `test_settle_replaces_free_after` | end at 200, settle at 400: `freed == 300` |
| `test_stop_after_each_step` | for every prefix of the written lines, lock released: no exception, `interrupted` until the end line, `freed is None`, unwritten items have `status is None` |
| `test_running_in_another_process` | a child Python process begins a clean and waits: `running`, and `clear()` returns `(False, "A clean is running. Try again when it has finished.")`. After killing the child: `interrupted`, and `clear()` works |
| `test_broken_and_newer_lines_skipped` | a half line, `[]`, binary bytes and `"v": 2` between good lines: the good cleans are read, and the next append after a half line starts on its own line |
| `test_two_writers` | two processes each write 50 cleans at once: 100 complete cleans |
| `test_unwritable_folder` | folder mode 0500: `begin_clean().ok is False`; `outcome`, `end`, `save_scan` don't raise |
| `test_lock_busy_gives_up` | `write.lock` held elsewhere: `begin_clean` returns within 2 seconds with `ok False` |
| `test_symlinked_folder` | `History` is a symlink to a folder holding `cleans.jsonl`: nothing is written there, and `clear()` leaves that file alone |
| `test_modes` | folder 0700, both files 0600 |
| `test_one_scan_per_day` | two saves on one local day keep the later; the next day adds one |
| `test_thinning` | saving on day 0 sets `items` to `None` on snapshots over 90 days old and drops those over 730. The newest snapshot before today keeps its items at any age |
| `test_clear` | both files are gone, `cleans() == []`, `scans() == []`; an unknown file in the folder stays |
| `test_outcome_status` | `("path", True, "") → "done"`, `("trash", True, "")` and `("finder-trash", True, "") → "trashed"`, `("path", False, "REFUSED: x") → "refused"`, `("path", False, "x") → "failed"` |

- [ ] **Step 2:** Run `python3 -m unittest tests.test_history -v`. Expected: fails, no module `devclean_history`.
- [ ] **Step 3:** Implement the interface. `clear()` holds `write.lock` and unlinks only the file names above, never the folder tree. Every method checks that the folder is a real folder, not a symlink.
- [ ] **Step 4:** Run it again. Expected: OK.
- [ ] **Step 5:** Commit: `History: record cleans and daily scans on disk`.

### Task 2: Scans say what they couldn't measure

**Files:** Modify `devclean_core.py` (`ScanResult`, `scan`), `devclean_general.py`, `devclean_browsers.py`, `devclean_apps.py`, `devclean_brew.py`, `devclean_devtools.py`. Test: `tests/test_unmeasured.py`.

**Interfaces (produces):** `ScanResult.unmeasured: frozenset = frozenset()`. Each entry is an item category (`"Docker"`), an item key (`"downloads"`) or a key prefix ending in `:` (`"browser:com.google.Chrome:"`). Scanners that need it get a last parameter `unmeasured: Optional[set] = None`, like the existing `warnings`.

| When | Entry |
|------|-------|
| Docker missing, not answering, or its answer unreadable | `Docker` |
| `buildx du` failed | `docker:builder` |
| Running apps can't be listed | `App cache`, `Browser`, `Applications` (each scanner its own) |
| `~/Library/Caches` can't be listed | `App cache` |
| A browser is locked | `browser:<bundle id>:` |
| Homebrew couldn't be read, or belongs to another account and wasn't sized | `Homebrew` |
| A project folder couldn't be read | `flutter:`, `web:`, `pods:`, `venv:`, `projgradle:`, `hfmodel:`, `modelfile:` |
| `simctl` failed | `Simulator` |
| The temp scan hit its deadline | `Temp` |
| A folder being sized can't be listed | that item's key |

Homebrew simply not being installed is measured: it is really 0. The displayed sizes, notes and offers don't change.

- [ ] **Step 1:** Write one failing test per table row, plus `test_healthy_scan_is_fully_measured` (a fixture scan with working fake Docker and brew: `unmeasured == frozenset()`) and `test_no_homebrew_is_measured`.
- [ ] **Step 2:** Run `python3 -m unittest tests.test_unmeasured -v`. Expected: fails, `ScanResult` has no `unmeasured`.
- [ ] **Step 3:** Implement the table.
- [ ] **Step 4:** Run it and the full suite. Expected: OK, with no existing test edited.
- [ ] **Step 5:** Commit: `Scan: report what couldn't be measured`.

### Task 3: Snapshots and the comparison

**Files:** Create `devclean_growth.py`, `tests/test_growth.py`.

**Interfaces:**
- Consumes: `ScanResult.unmeasured`; snapshots and cleans as Task 1 returns them.
- Produces:

```python
def fingerprint() -> str
def snapshot(res: core.ScanResult, cfg: core.Config, segments: list, now: float) -> dict
def compare(current: dict, scans: list, cleans: list, now: float) -> dict
```

- **Snapshot:** `{"v": 1, "t", "fp", "total", "free", "segments": {id: bytes}, "roots": [...], "unmeasured": [...], "items": [{"k", "c", "l", "s", "p"}]}` (key, category, label, size, path). Left out: items with no size, upper bounds, and items whose `meta["covered_by"]` is also in the scan.
- **`fingerprint()`:** the first 16 hex digits of a SHA-256 over the names and contents of `devclean_*.py` next to the module, except `ui`, `report`, `menubar`, `history` and `growth`. Computed once per process.
- **`compare` returns** `{"state": "waiting"}`, or `{"state": "ok", "since": t, "free_delta": int, "freed": int, "rows": [{"key", "label", "delta", "new"}], "other": int}`. `free_delta` is now minus then. `other` is the change in used space minus the listed rows. `freed` sums the `freed` of cleans that started after the older snapshot.

**Rules for `compare`:**
1. Candidates have items, are from an earlier local day than `now`, and have a `total` within 1% of the current one.
2. Use the newest candidate at least 7 days old, else the oldest one. None: `waiting`.
3. Never listed as items: categories `Downloads`, `Applications`, `Homebrew`, `Trash`, and keys `docker:images`, `docker:containers`. Applications and Homebrew are compared by segment total, as rows `segment:apps` and `segment:homebrew`.
4. Anything unmeasured in either snapshot is skipped.
5. An item missing from the older snapshot is `new` only if the fingerprints match, its category isn't `Logs` or `Temp`, and its path isn't in a project folder the older scan didn't have.
6. Rows with `delta >= MIN_GROWTH`, largest first, at most `MAX_ROWS`.

- [ ] **Step 1: Write the failing tests**

| Test | Asserts |
|------|---------|
| `test_grew` | 10 GB → 28 GB: one row, `delta == 18_000_000_000`, `new False` |
| `test_rows_add_up` | `sum(deltas) + other == -free_delta`, also when other things shrank (`other` negative) and with 7 growing items |
| `test_threshold` | 499,999,999 isn't listed, 500,000,000 is |
| `test_picks_week_old` | snapshots 1, 6, 8 and 20 days old: `since` is the 8-day one; with only 1 and 6: the 6-day one |
| `test_last_night_counts` | 23:50 and 00:10 the next day compare; two scans on one day give `waiting` |
| `test_other_disk` | total 500 GB then 1 TB: `waiting` |
| `test_future_snapshot_ignored` | dated tomorrow: `waiting` |
| `test_back_after_months` | the only older snapshot is 200 days old, with items: compared |
| `test_aged_items_not_new` | a new Downloads, Logs, Temp or Applications item of 5 GB: no row |
| `test_downloads_total_counts` | `downloads` 5 → 9 GB: one row |
| `test_first_model_is_new` | no AI models before, a 40 GB one now, same fingerprint: `new True` |
| `test_new_scanner_not_new` | the same with another fingerprint: no row, the bytes are in `other` |
| `test_added_project_folder_not_new` | an item in a folder missing from the older `roots`: no row |
| `test_unmeasured_skipped` | by category, key and prefix, in either snapshot; `Homebrew` unmeasured also skips `segment:homebrew` |
| `test_docker_and_trash_ignored` | images, containers and Trash up 5 GB: no rows; `docker:builder` up 5 GB: one row |
| `test_covered_and_upper_bound_left_out` | an emulator's snapshots and pnpm aren't in the snapshot |
| `test_freed_since` | cleans before the older snapshot and interrupted ones aren't counted |

- [ ] **Step 2:** Run `python3 -m unittest tests.test_growth -v`. Expected: fails, no module `devclean_growth`.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run it again. Expected: OK.
- [ ] **Step 5:** Commit: `Growth: compare a scan with an earlier one`.

### Task 4: Record from the page and the command line, and serve history

**Files:** Modify `devclean_ui.py` (`__init__`, `_do_scan`, `_finish`, `_run_job`, `_dispatch`, `main`), `devclean` (around `execute_items`). Test: `tests/test_history_server.py`, `tests/test_history.py` (command line).

**Interfaces:**
- Consumes: everything from Tasks 1 and 3.
- Produces for the page:
  - `GET /api/scan` adds `growth` (`compare`'s result, or `null` when scans aren't tracked or comparing failed), `history_saved` (`false` only when saving was tried and failed) and `settled` (`{"free_before", "free_after", "freed"}` on the first scan after a clean, else `null`).
  - `GET /api/job/<id>` adds `recorded`.
  - `GET /api/history` → `{"cleans", "chart": [{"t", "free", "total"}], "since", "folder"}`; `since` is the oldest record's time or `null`, `folder` is written with `~`.
  - `POST /api/history/clear` with `{}` → 200 `{"ok": true}`, 409 while a clean runs, or 500 with `error`.
- `UIServer(..., track_scans: bool = True)`. `main` and `_run_app` pass `False` for `--projects`, `--no-simulators`, or `--simctl-fixture` without `--home`.

**Order of events:**
- `_run_job` calls `begin_clean` before the first delete, writes each outcome after its final status and message are set and outside `self._lock`, then calls `end`.
- The next successful scan calls `settle`. `settled` is worked out from the job, so the banner is right even if recording failed.
- `_do_scan` compares first and saves second.
- The command line does the same around `execute_items`. Ctrl-C there writes no end, so it shows as interrupted.
- If recording failed, the command line prints `note: this clean couldn't be saved to History.`

- [ ] **Step 1: Write the failing tests**

| Test | Asserts |
|------|---------|
| `test_clean_is_recorded` | one deleted and one refused item: `/api/history` shows both, `source == "page"`; with `app_mode=True`, `"app"` |
| `test_cancelled_items_recorded` | `finish_jobs()` midway (the `Blocking` runner): later items are `cancelled`, `state == "done"` |
| `test_running_clean_listed_and_clear_refused` | while blocked: `running`, and clear answers 409 |
| `test_settled_matches_history` | `settled.freed` equals the clean's `freed`; a second scan has `settled` `null` |
| `test_history_failure_changes_nothing` | History folder unwritable: the same items are deleted with the same statuses, `recorded` is `false`, the scan answers 200 with `history_saved` `false` |
| `test_growth_error_keeps_scan` | `compare` raises: 200, `growth` `null` |
| `test_growth_from_older_snapshot` | an 8-day-old snapshot written by hand: `growth.rows` names the grown item |
| `test_untracked_scans` | `track_scans=False`: `growth` `null`, no `scans.jsonl`, cleans still recorded |
| `test_main_sets_track_scans` | the three flag cases above, and `--home` alone gives `True` |
| `test_history_needs_token_and_origin` | both endpoints: 403 without the token; clear: 403 with a foreign Origin |
| `test_cli_records` | `devclean --home H --yes`: `source == "cli"`; `--dry-run` and `--json` create no History folder |
| `test_real_home_untouched` | with `HOME` pointing at a second fake home, `--home H` runs write nothing in it |

- [ ] **Step 2:** Run `python3 -m unittest tests.test_history_server tests.test_history -v`. Expected: the new tests fail.
- [ ] **Step 3:** Implement. `_finish` uses `outcome_status`.
- [ ] **Step 4:** Run the full suite. Expected: OK.
- [ ] **Step 5:** Commit: `History: record cleans and scans, and serve them to the page`.

### Task 5: The growth card

**Files:** Modify `ui/index.html`, `scripts/demo_home.py`. Test: `tests/test_ui_server.py` (`PageTests`, node harness).

**Interfaces:**
- Consumes: `growth`, `history_saved`, `settled`, `recorded` from Task 4.
- Produces: `renderGrowth(data)`, card `#growth` under the disk map with button `#growthHistory`; `showRow(key)`; `python3 scripts/demo_home.py DIR --history`.

**Exact copy:**

| When | Text |
|------|------|
| Less free space | `Since 18 Dec: 23.0 GB less free space.` |
| More free space | `Since 18 Dec: 4.0 GB more free space.` |
| Changed by under 500 MB | `Since 18 Dec: about the same free space.` |
| Freed at least 500 MB | adds `You freed 31.0 GB in that time.` |
| A row | the row's label, `+18.0 GB` or `New, 5.2 GB`, button `Show` |
| Other, 500 MB or more either way | `Everything else` with `+0.9 GB` or `−6.0 GB` |
| No rows | `Nothing grew by more than 500 MB since 18 Dec.` |
| Waiting | `From tomorrow, this shows what grew since today's scan.` |
| `history_saved` false | `This scan couldn't be saved, so it can't be compared later.` |
| `recorded` false, in the banner | `This clean couldn't be saved to History.` |

- `growth` `null` hides the card. Dates from another year include the year.
- `showRow` clears the filters, opens the "small items" fold if the row is in it, scrolls to the row and highlights it for 2 seconds. It never changes `S.sel`. `segment:` rows filter the map to that segment instead. A row that isn't on the page has no Show button.
- The banner takes its numbers from `settled`, and falls back to today's calculation when it is `null`.
- `demo_home.py --history` adds: a `settings.json` with `Documents/Projects` as project folder; 10 daily snapshots, the newest 8 days old and with a smaller DerivedData; one finished clean with deleted, trashed and refused items; and one interrupted clean. DerivedData's padding grows to 600 MB with this option, so it passes the 500 MB threshold.

- [ ] **Step 1:** Write failing node tests: each line of the copy table, `showRow` leaves `S.sel` unchanged, and the banner uses `settled`.
- [ ] **Step 2:** Run `python3 -m unittest tests.test_ui_server.PageTests -v`. Expected: the new tests fail.
- [ ] **Step 3:** Implement the card, the banner change and the demo option.
- [ ] **Step 4:** Run the full suite. Expected: OK.
- [ ] **Step 5:** Check it with the `verify` skill on a `--history` home **without** `--projects` (that flag turns comparing off). Screenshots at normal and narrow width.
- [ ] **Step 6:** Commit: `Page: show what grew since an earlier scan`.

### Task 6: The History screen

**Files:** Modify `ui/index.html`. Test: `tests/test_ui_server.py` (`PageTests`).

**Interfaces:** Consumes `/api/history`, `/api/history/clear` and `#growthHistory`. Produces `openHistory()`, `closeHistory()`, `renderHistory(data, query)`; elements `#histBtn` in the header and section `#historyView`.

- **Switching:** a class on `body` hides everything but the header and `#historyView`, so a running scan keeps updating its own hidden parts. Focus moves to Back on opening, and returns to the button that opened it. Escape goes back. `#histBtn` is hidden during the first-run welcome.
- **A clean's line:** `21 Dec, 14:02 · App · freed 31.2 GB · 6 deleted, 2 to Trash`, plus `1 refused`, `1 failed`, `1 not deleted` when there are any. Sources read `App`, `Browser page`, `Command line`. Running says `In progress`; interrupted says `Interrupted`, with no freed number. It is a button with `aria-expanded`.
- **Item outcomes:**

| Status | Text |
|--------|------|
| `done` | `Deleted` |
| `trashed` | `Moved to Trash` |
| `refused` | `Refused: <message>` |
| `failed` | `Failed: <message>`, plus `It may be partly deleted.` for kinds `path` and `paths` |
| `cancelled` | `Not deleted: stopped before this one` |
| none, running | `Waiting` |
| none, interrupted | `Not known: the app stopped before this was recorded` |

- **Search** matches label, path and `deletes`, ignoring case. Matching cleans open and show only the matching items. No match: `No record of this. History starts on 25 Dec 2026.`, or `No record of this. History is empty.`
- **Chart:** free space over time as one SVG line, shown from 3 snapshots, with first and last dates, the lowest and latest values labelled, and a text summary for screen readers. Load the `dataviz` skill before writing it.
- **Clear history…** asks in the page: `Clear history? This removes the record of past cleans and scans. It doesn't delete or restore any files.` with `Cancel` and `Clear history`. An error shows next to the button.
- **Footer:** `Kept on this Mac only, with the names and paths of what was cleaned.` **Empty:** `No cleans yet. What you clean from now on is listed here.` **Loading:** `Loading history…` **Error:** `Couldn't load history.` with `Try again`.

- [ ] **Step 1:** Write failing node tests: every outcome text, the clean's line for all three states, search with a match, without one and on empty history, the chart hidden with 2 snapshots and shown with 3, clear calls the API only after confirming, a 409 shows its error, and a label of `<img src=x>` stays text.
- [ ] **Step 2:** Run `python3 -m unittest tests.test_ui_server.PageTests -v`. Expected: the new tests fail.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the full suite. Expected: OK.
- [ ] **Step 5:** Check it with the `verify` skill: History with data, empty, search without a match, an interrupted clean, opened during a scan, and after a real clean of the fake home. Screenshots at normal and narrow width.
- [ ] **Step 6:** Commit: `Page: History screen`.

### Task 7: README, verify skill and version

**Files:** Modify `README.md`, `.claude/skills/verify/SKILL.md`, `VERSION`.

- [ ] **Step 1:** README:
  - a "History and what grew" section: what is recorded, where, for how long, how to clear it, and what doesn't count as growth;
  - line 9: the window and command line show the same decimal "available" number as the menu bar;
  - Layout: the two new modules.
- [ ] **Step 2:** `verify` skill: mention `demo_home.py DIR --history`, and that it needs a run without `--projects`.
- [ ] **Step 3:** `VERSION`: `0.7.0`.
- [ ] **Step 4:** Run `python3 -m unittest discover -s tests -q` and `swift test --package-path app`. Expected: both OK.
- [ ] **Step 5:** Build with `scripts/build_app.sh --debug`, run it with `--fixture-home` on a `--history` home, and check the card, History and a clean recorded as `App`.
- [ ] **Step 6:** Commit: `0.7.0: history and what grew`. Then open a pull request. The user does the release build and publishing.
