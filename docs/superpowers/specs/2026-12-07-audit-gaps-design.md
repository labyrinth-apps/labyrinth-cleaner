# Audit gaps: what the app missed — design

Status: draft, 2026-12-07.

## Why

Before cleaning up, the user ran a read-only disk audit of their Mac. The disk was at 99.5 % (about 2 GB free of 460 GB). The app's own scan found about 64 GB it could clean, but the audit showed about 75 GB more of rebuildable or leftover data that the app never shows. The user wants all of it in the app ("i think we need all of them"), so the next audit isn't needed: the app should show everything rebuildable or forgotten, each with an honest size and cost.

The gaps, with the sizes measured on the user's Mac (decimal GB, rounded):

| # | Gap | Size | Where |
|---|-----|------|-------|
| 1 | Android emulators (AVDs) | ~29 GB, ~6.5 GB of it snapshots | `~/.android/avd/<name>.avd` |
| 2 | Leftover temp folders | ~20 GB | `/private/tmp/*` |
| 3 | Gradle beyond the per-version caches | ~8.6 GB | `~/.gradle/caches/modules-2`, `~/.gradle/jdks`, `~/.gradle/wrapper/dists` |
| 4 | Android NDK versions | ~8.2 GB, three versions | `<sdk>/ndk/<version>` |
| 5 | Dart and Flutter | ~15 GB | `~/.pub-cache`, `~/.dartServer`, `~/fvm/versions` |
| 6 | Folders inside projects that the walk skips | ~7 GB | `Pods`, `.venv`/`venv`, a project's `.gradle` |
| 7 | Offline translation models | ~6.7 GB | `~/.local/share/argos-translate/packages`, `~/.local/cache/argos-translate` |
| 8 | Docker | ~5 GB | build cache shown as 0 B (a bug); stopped containers not offered |

What success looks like: on the user's Mac, a scan lists every row above with a size within a few percent of what `du` (or `docker buildx du`) reports, and nothing in the anti-goals happens.

## Goals

Every row below starts unticked unless it says "preselected". "Check first" is the CAUTION tier; "opt-in" is OPTIN; "preselected" means SAFE with `preselect=True`.

### 1. Android emulators — two rows per emulator (the user chose A and B)

For each emulator folder directly in `~/.android/avd` (`<name>.avd`, not a symlink):

- **A. "Snapshots"** — `<name>.avd/snapshots`. Check first. Cost: "The emulator starts from a cold boot next time. Its apps and data stay." Shown only if the folder exists and isn't empty.
- **B. "Wipe data"** — the same set of files Android Studio's "Wipe Data" (and `emulator -wipe-data`) removes: the user-data image and its overlays, the cache image and its overlays, and `snapshots`. Check first. Cost: "Like a factory reset: installed apps, logins and files on the emulator are gone. It stays in Android Studio and boots as a new phone." The builder confirms the exact file list against the Android emulator's documented `-wipe-data` behaviour before coding it; it is an explicit allow-list of names, never a glob. Never `config.ini`, `*.ini`, `sdcard.img` (Studio's wipe keeps it), or the folder itself.
- Both rows are refused, at scan time and again at delete time, while that emulator runs. Detection must fail closed: if the app can't tell, the rows are shown but not offered, with a note saying why.
- If both rows of one emulator are ticked, the wipe already covers the snapshots: deleting must not fail or double-count.
- Emulators whose `.ini` points outside `~/.android/avd` are not offered (shown as info at most).
- `~/.android/avd` stays on the protected list. The exception is narrow: only the allow-listed names, directly inside a `<name>.avd` folder that sits directly in `~/.android/avd`, pass the gate. The emulator folder, the `.ini` files and anything else stay refused.
- The existing system-image rows keep working, and their "used by …" note still names these emulators.

### 2. Leftover temp folders

- One row per top-level entry of `/private/tmp` that is owned by the current user, isn't a symlink, and where nothing inside has changed for **2 days**. The age is the newest modification time of the entry and everything under it, using lstat and without following symlinks.
- The same walk also refuses an entry that contains a socket, a FIFO (named pipe), or anything on another filesystem (a mounted disk image: a different `st_dev` than the temp root). Those mean something may still be using it. No open-files (lsof) check. *(The user chose this, 2026-12-07.)*
- If that walk can't finish (permission error, more files than a bound the builder sets, a timeout), the entry is not offered. It fails closed.
- Check first. Cost: "Leftover files from tools and scripts. Something that is still using it may fail."
- At delete time the age and ownership are checked again. An entry that changed since the scan says "Situation changed".
- The temp root comes from the config (default `/private/tmp`), so tests use a fixture folder. Development never deletes from the real `/private/tmp`.
- This is the only allowed target outside home. The gate accepts only direct children of the configured temp root, by realpath, owned by the user.
- `$TMPDIR` (`/private/var/folders/...`) is not included.

### 3. Gradle, the rest

- **Downloaded libraries** — `~/.gradle/caches/modules-2`. Check first. Cost: "Every project downloads its libraries again on the next build."
- **Wrapper distributions** — each `~/.gradle/wrapper/dists/<name>`. The same rule as the per-version caches: the newest version is Check first with the existing newest-version warning, and older versions are preselected. Names that aren't a version (`gradle-REPLACEME-all` exists on the user's Mac) are Check first.
- **Downloaded JDKs** — one row per JDK folder in `~/.gradle/jdks`, together with its own `<folder>.reserved.lock`, which is named after the folder. These are different Java versions (17, 21, 25), not older copies, so there is no "newest" rule: every row is Check first. Cost: "Gradle downloads this Java version again when a project needs it."
- **JDK download archives** — the `*.tar.gz` / `*.zip` archives in `~/.gradle/jdks` and their `.lock` files, as one row (about 600 MB here). Opt-in. Their names don't match the folders, so they aren't paired with them. Gradle unpacks them once and doesn't read them again. *(My call after the builder check.)*

### 4. Android NDK versions

- One row per `<sdk>/ndk/<version>`. The newest is Check first with a newest-version warning; older ones are Check first too.
- A version pinned by a project the walk sees gets a "used by <project>" note and warning, like system images. A pin is a literal `ndkVersion` in `build.gradle`/`build.gradle.kts` (or `android.ndkVersion` in `gradle.properties`). On the user's Mac `labryinth-iptv` pins 28.2.13676358 literally.
- `ndkVersion = flutter.ndkVersion` is resolved through that project's Flutter SDK: the fvm version it pins (`.fvmrc` or `.fvm/fvm_config.json`) when there is one, otherwise the Flutter the app finds through `env.find_tool("flutter")`. If that can't be resolved, every NDK row carries the warning "A Flutter project may use this NDK." (fail closed). On the user's Mac three Flutter projects resolve to 28.2.13676358, so that row names all four projects. *(My call after the builder check.)*
- The delete-time recheck trusts the pins the scan found. The NDK rows are Check first anyway, and a pinned NDK downloads again on the next build.
- The `ndk-bundle` legacy folder, if present, is one more row, Check first.

### 5. Dart and Flutter

- **Pub package cache** — `~/.pub-cache/hosted` and `~/.pub-cache/git` as one row (kind "paths"). Check first. Cost: "Packages download again on the next `flutter pub get`." Never `bin`, `global_packages` or `credentials.json`: those are installed tools and logins.
- **Dart analysis cache** — `~/.dartServer/.analysis-driver`. Preselected. Cost: "The editor rebuilds it, slower the first time."
- **Old Flutter versions (fvm)** — each `~/fvm/versions/<version>`. A version pinned by a project the walk sees (`.fvmrc` or `.fvm/fvm_config.json`) is Check first with "used by <project>". Otherwise it's Check first with "no project pins it". On the user's Mac the one version (3.47.6) is pinned by one of the projects.

### 6. Folders inside projects

The walk already prunes these names and never enters them. It now also offers them as rows next to the project's other build folders, one row each:

| Folder | Only when | Tier | Category |
|--------|-----------|------|----------|
| `Pods` | a `Podfile` sits next to it | opt-in | CocoaPods |
| `.venv` or `venv` | it contains `pyvenv.cfg` | opt-in | Python |
| `.gradle` | a `settings.gradle`, `settings.gradle.kts`, `build.gradle`, `build.gradle.kts` or `gradlew` sits next to it | preselected | Gradle |

Costs: Pods: "needs `pod install` again". venv: "needs its packages installed again (for example `uv sync` or `pip install`)". Project `.gradle`: "Gradle rebuilds it".

- These rows are found in any folder the walk visits, not only in Flutter or web projects. A `Pods` folder can sit inside an Expo project and a `.venv` inside a Python project.
- The gate's rule 1 learns the same three names with the same marker checks. The rescan for one row repeats them.

### 7. Offline translation models (argos-translate)

- **Installed models** — `~/.local/share/argos-translate/packages`. One row. Check first. Category "AI models". The note gives the newest modification date. Cost: "Offline translation stops working until the language packages are installed again."
- **Download cache** — `~/.local/cache/argos-translate`. Preselected. Category "Cache".

### 8. Docker

- **Build cache size bug.** `docker system df` reports the build cache's reclaimable size as 0 B when its records are shared, while `docker buildx du` shows 4 GB reclaimable. The row must show what its command frees. The size comes from `docker buildx du` (the `Reclaimable:` total), falling back to today's value when that fails. The command becomes `docker builder prune -a -f`, because the reclaimable total counts all unused cache, not just dangling records.
- **Stopped containers** — a new row, `docker container prune -f`. Check first. The size is the Containers row's reclaimable value from `docker system df`. Warning: "A stopped container can hold data, such as a database. It is gone with the container."

### Shared

- Every new row has a cost line and a restore line, like the existing rows, in the page and the CLI.
- The disk map: emulator rows and NDK rows go to the Android segment; the Gradle and Dart rows go to "Caches & builds"; the argos models row goes to "AI models"; temp rows go to "System, apps & other files" (or a new segment, the builder's call); Docker rows go to Docker.
- The disk map's Caches segment already adds the `gradle_modules` measurement. Once `modules-2` is a row it must not be counted twice.
- Cost and restore text is chosen by row key, not by category. The argos models row (category "AI models") must not pick up the Hugging Face text.
- README: the new areas, tiers, and the changed protection rules (the emulator exception and the temp root).
- VERSION 0.6.0.

## Non-goals

- `$TMPDIR` under `/private/var/folders`. macOS manages it.
- Deleting a whole emulator (option C). Wipe data frees all but about 0.5 GB of it.
- Session history of Codex, Claude Code and Antigravity (`~/.codex`, `~/.claude`, `~/.gemini`), and the Claude desktop app's virtual machine. Those are the user's data or in use.
- Generated output in projects, such as a project's `out` folder. That's the user's work.
- The Trash's size (macOS doesn't let the app read it without Full Disk Access; the row already says so).
- Reading `PUB_CACHE`, `GRADLE_USER_HOME` or `ANDROID_HOME` from the shell. The app can't see shell variables. It uses the default locations (plus the SDK location it already resolves).

## Anti-goals (failure even if it works)

- Deleting anything in `/private/tmp` that something running still uses. The age rule, the owner rule and the delete-time recheck exist for this.
- Touching an emulator's settings, its `sdcard.img`, or a running emulator.
- Deleting Dart global tools, the pub login (`credentials.json`), or the Gradle login and settings (`gradle.properties`, `init.d`).
- A Docker row whose size differs from what its command frees.
- Any target outside home other than direct children of the temp root.
- New macOS permission prompts.
- Development or tests running a real `docker ... prune`, deleting from the real `/private/tmp`, or touching real emulators. Tests use fixture homes and fake command runners, as today.

## Approaches

- **1. A new module for the new areas (chosen).** A new `devclean_devtools.py` holds the emulators, NDKs, Dart and Flutter, temp folders and argos-translate, with the same lazy-import hooks into core that `devclean_models.py` uses (scan, gate, rescan, cost and restore text). Code grows inside existing files only where it already owns the area: the three project folders in core's project scan and rule 1, the Gradle extras next to `scan_gradle_versions`, and the Docker fix in `scan_docker`. This keeps the 2,200-line core from growing much, and it's the pattern the AI models work used.
- 2. Spread everything over the existing files. Less new structure, but core grows by several hundred lines and each area is harder to review. Not chosen.

## Decided

- Emulators: A and B as two rows each, both Check first (the user).
- Temp folders: 2 days unchanged, plus no sockets, pipes or mounted disks inside; no lsof (the user).
- One design and one piece of work for all eight areas, Docker first (the builder may reorder the plan).
- The tiers, costs and age threshold above: my calls, which the user saw and didn't change.

## Left to the builder

- The exact wipe file list (confirmed against the emulator's documented behaviour), and how running emulators are detected (fail closed).
- The bound on the temp-age walk.
- Item keys, the module's internal structure, and the segment for temp rows.
- How the shared `seen` set and `counted_size` avoid double counting where rows overlap (an emulator's snapshots inside its wipe row; the Gradle extras next to the existing `gradle-build-cache` and per-version rows).
