# History and "what grew": design

Status: approved by the user, 2026-12-25. Target version: 0.7.0.

## Why

Two questions the app can't answer today:

1. **"Did Labyrinth Cleaner remove X?"** A clean's result lives in the server's memory (`UIServer._jobs`) and is gone when the app quits. The command line only prints it. An app that deletes files should be able to say what it deleted.
2. **"Why is my disk full again?"** The menu bar warns that space is low, but nothing says what filled it. Scans are never saved, so there is nothing to compare with.

The user picked these two from a list of possible improvements (2026-12-22), then chose to show growth on the main page **and** to have a History screen (2026-12-25).

What success looks like: a week after updating, the main page names the things that grew most, with sizes that match the scan. For any clean done since the update, the History screen shows each item, what happened to it, and when, including after a crash or a quit in the middle of the clean.

## Goals

### 1. Recording cleans

- Every clean is recorded, from the page and from the command line (interactive, `--select` and `--yes`). Dry runs aren't.
- **Per clean:** start time, where it was started (app, page or command line), free space before and after, and whether it finished.
- **Freed** is free space after minus before, never below 0. "After" is measured when the clean ends. If the page scans again right after, as it normally does, the record is updated with that scan's number, because macOS can release space late. The server works this out, and the page's banner shows the same number. The command line keeps its own end-of-clean number.
- **Per item:** key, category, label, path (when it has one), the `deletes` text, size at scan time, whether that size is an upper bound, outcome and message.
- **Outcomes** are the page's own: deleted, moved to Trash, refused, failed, cancelled. The command line uses the same mapping as `UIServer._finish`, moved to a shared place.
- **Written as it happens:** the list of chosen items before the first delete, each outcome as soon as it is known, then the end. If the app dies midway, the clean shows as "Interrupted", and items with no outcome say "Not known: the app stopped before this was recorded". They never say "deleted" or "not deleted". An interrupted clean shows no freed number and adds nothing to "You freed".
- **While it runs:** the clean holds a lock for its whole length, which the system drops if the process dies. That is how the app tells "In progress" from "Interrupted", also for a clean started in another process.
- A failed item says it may be partly deleted, because `rm -rf` can stop halfway.

### 2. Saving scans

- After a successful scan in the app or the page, a snapshot is saved: time, disk total and free, bytes per disk-map segment, project folders, a fingerprint of the scanner's code, and key, category, label and size for each item.
- It also saves **which areas were really measured**. Docker not answering, a locked browser, a failed Homebrew read or a folder macOS wouldn't let it read is "not measured", never 0 or empty. Scanners that return 0 or nothing on failure today must report the failure.
- One snapshot per calendar day (local time): a later scan that day replaces it.
- Command-line scans aren't saved, because `--dry-run` and `--json` should leave nothing behind.
- Not saved or compared: scans with `--projects` or `--no-simulators`, because they look at different things.

### 3. "What grew" on the main page

A card under the disk map:

    Since 18 Dec: 23 GB less free space. You freed 31 GB in that time.
      Xcode DerivedData     +18.0 GB   Show
      Docker build cache     +4.1 GB   Show
      Everything else        +0.9 GB
                                       See history

- **Compared with** the newest snapshot that is at least 7 days old. If there is none, the oldest one that is at least 1 day old. The card always names the date.
- **No snapshot old enough:** one quiet line, "From tomorrow, this shows what grew since today's scan."
- **Rows:** items that grew by at least 500 MB, largest first, at most 5. "Everything else" is the change in used space minus the listed rows, shown when it is at least 500 MB either way ("Everything else −6.0 GB" when other things shrank). So the rows always add up to the headline.
- **Nothing grew that much:** "Nothing grew by more than 500 MB since 18 Dec."
- **Show** clears the filters, scrolls to the row and highlights it. It never ticks it.
- Changes are net: something cleaned and grown back to less than its old size isn't listed.

**What doesn't count as growth.** These would be false alarms:

- **Items that appear because they got old.** Downloads files are listed after 14 days, logs after 7, temp entries after 2, and apps after 6 months unused. A single one of these missing from the older snapshot is never "new". Downloads is compared through its existing total row, Applications and Homebrew through their segment totals.
- **Items the app didn't look for before.** An item missing from the older snapshot counts as new growth only when the scanner fingerprint is the same, its project folder was already scanned, and its area was measured that day. Otherwise it is left out and falls under "Everything else". So a first 40 GB AI model is listed as new, but Docker's build cache isn't when Docker was off that day. The same goes for existing items and segment totals: both snapshots must have measured them.
- **Sizes that change without the disk filling up.** Docker images and stopped containers (Docker reports what is *reclaimable*, which rises when a container stops) and the Trash (it grows when this app moves files there). Docker's build cache does count: the app shows its reclaimable part too, but that leaves out only cache a build is using right now.
- **Unknown sizes, upper bounds** (pnpm), and rows another row already covers (an emulator's snapshots inside its wipe data).

An item that passes those checks is shown as "New, 5.2 GB".

### 4. The History screen

Opened by a **History** button in the header, next to "Scan again", and by "See history" on the card. It is a view in the same page and window, with a Back button. It works while a scan is running.

    ‹ Back                                         [ search ]
    Free space   ▁▂▂▅▅▃▂▇   18 Sep – 25 Dec

    21 Dec, 14:02 · App · freed 31.2 GB · 6 deleted, 2 to Trash
      ▸ DerivedData          18.0 GB   Deleted
        Old-app.dmg           1.2 GB   Moved to Trash
        iOS 18.2 runtime      7.9 GB   Refused: in use

    Kept on this Mac only, with names and paths.   [Clear history…]

- **Cleans**, newest first, each opening to its items.
- **Search** by name or path. No match says "No record of this. History starts on 25 Dec 2026", never "not deleted by Labyrinth Cleaner".
- **Free-space chart** from the snapshots, shown once there are 3 or more days.
- **Freed** uses the same number the page's banner shows after a clean.
- **Clear history** asks once, then deletes the clean records and the snapshots. It is refused while any clean runs, including one from the command line. The comparison starts again from the next scan.
- **Empty:** "No cleans yet. What you clean from now on is listed here."

## Constraints

- **Location:** `~/Library/Application Support/Labyrinth Cleaner/History/`, folder mode 0700, files 0600, always under the run's own `home`.
- **`--simctl-fixture` without `--home`** uses fake simulator data on the real home. Its scans are neither saved nor compared. *(Until 0.7.0 it could still delete ordinary folders there; since then every delete in that mode is refused, and the refusals are recorded.)*
- **Kept for:** clean records, until cleared. Snapshots, 90 days with items; after that only the disk and segment totals, for 2 years.
- **The app and the command line can write at once,** so writes take a file lock. A broken or half-written line is skipped, and the rest is still read.
- **API:** history is served behind the same token, Host and Origin checks as everything else. The page renders names and paths as text only.
- Python standard library only. No new entitlement, permission prompt or network request.
- The scan must not get noticeably slower: a snapshot reuses what the scan already measured.

## Non-goals

- Undo or restore from history. Trash items are put back in Finder.
- Background or scheduled scans, and growth in the menu bar or notifications. The README promises that nothing scans until the window is open.
- A `devclean history` command. Command-line cleans show on the page.
- Records of cleans from before this version.
- Explaining growth outside what the app scans.

## Anti-goals (failure even if it works)

- History influences what is offered, ticked or deleted, or is read by the safety gate.
- A history error (full disk, bad file, no permission) stops, delays or changes a clean or a scan. The user sees a small note that it couldn't be recorded.
- The record says something was deleted when it wasn't, or hides that the outcome is unknown.
- The card blames something for growth that didn't grow.
- A test or demo run writes to the real home.

## Approaches

- **Where it shows.** The user chose **A + B**: a growth card on the main page and a History screen. A alone was my suggestion, but it had no room for the chart and search. C, growth in the menu bar, needs background scans.
- **How it is stored.** **Append-only JSON lines files (chosen, my call).** They survive a crash midway and can be read in a text editor. SQLite would make queries easier, but there is little data and nothing else here uses it. The page's own browser storage can't work: the port changes on every start, and the command line can't write to it.

## Decided

- Growth card on the main page plus a History screen (the user).
- Everything else above is my call: the 7-day comparison, the 500 MB threshold, one snapshot a day, how long things are kept, and command-line cleans being recorded.
- After a reviewer's check, also my calls: how "freed" is measured, saving what wasn't measured, leaving Docker images, stopped containers and the Trash out of growth, the "In progress" state, and recording `--simctl-fixture` cleans.

## Left to the builder

- File names, line format, API shape and how the fingerprint is computed. It must change by itself when the scanner's code changes, so nobody has to remember to bump it.
- The module: a new `devclean_history.py`. `build_app.sh` already copies every `devclean_*.py`.
- Visual details, in the page's existing style, with keyboard and screen-reader support like the rest of it.

## Also in this release

- The README says the window and command line show strict free space in binary units, like `df -h`. Since 3a40ceb they show the same decimal number as the menu bar. Fix that paragraph, and document history and where it is stored.

## Checks that prove it's done

- Both test suites pass, with tests for: a crash after each step of a clean, an unwritable history folder, broken lines, two writers at once, each "doesn't count as growth" rule, areas that weren't measured, a clean running in another process, and `--home` runs leaving the real home alone.
- A run against a fake home with a prepared older snapshot, with screenshots of the card, the History screen (with data, empty, search without a match) and an interrupted clean.
