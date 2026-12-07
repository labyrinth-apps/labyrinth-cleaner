# Audit Gaps Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** List the eight kinds of space the disk audit found and the app missed: Android emulators, leftover temp folders, the rest of Gradle, NDK versions, Dart and Flutter caches, Pods/venv/.gradle inside projects, argos-translate models, and Docker's build cache and stopped containers. Each gets an honest size, tier, cost and restore line.

**Architecture:**
- **New module.** `devclean_devtools.py` holds the emulators, temp folders, NDKs, Dart/Flutter and argos-translate. Core imports it lazily through a new `_devtools()`, like `_models()`. It gets hooks in `scan`, `validate_path`, `RESCANNERS`, `validate_item`, `cost_for` and `explain_for`.
- **Existing owners grow in place.**
  - The Gradle extras go in `devclean_core.py` next to `scan_gradle_versions`.
  - Pods, venv and the project `.gradle` go in core's project scan and gate rule 1.
  - The Docker fix goes in `devclean_general.scan_docker`.
- **Pins ride the existing project walk.** A `devtools.PinFinder.visit` hook on the walk collects NDK pins and fvm pins.

**Tech Stack:** Python 3 standard library, `unittest`; the page is `ui/index.html` (plain JS, no `innerHTML`).

**Spec:** `docs/superpowers/specs/2026-12-07-audit-gaps-design.md`. Read all of it, including the builder-check calls marked *(My call after the builder check.)* and the user's temp-folder choice.

## Global Constraints

- **Test isolation.**
  - Tests use fixture homes only: `os.path.realpath(tempfile.mkdtemp())`, with `cfg_for(home)` from `tests/test_devclean.py`, whose project root is `<home>/Documents/Projects`.
  - Tests never run real `docker`, `ps`, `xcrun`, `flutter` or `du` on real folders.
  - Tests never read the real `/private/tmp`, `~/.android`, `~/.gradle`, `~/.pub-cache`, `~/fvm` or `~/.local`.
- **Development never** runs a real `docker ... prune`, deletes from the real `/private/tmp`, or touches real emulators, Gradle, Dart, Flutter or argos folders. Read-only `docker buildx du` and `docker system df` are allowed for looking.
- **Tier words.**
  - "Check first" = `CAUTION`, not preselected.
  - "Opt-in" = `OPTIN`, not preselected.
  - "Preselected" = `SAFE` with `preselect=True`.
- **Keys** (`<rel>` is the path relative to home):

  | Area | Keys |
  |------|------|
  | Emulators | `avdsnap:<name>`, `avdwipe:<name>` |
  | Temp | `tmp:<entry name>` |
  | Gradle | `gradle-modules`, `gradlewrap:<dist name>`, `gradlejdk:<folder name>`, `gradle-jdk-archives` |
  | NDK | `ndk:<version>` |
  | Dart and Flutter | `pubcache`, `dartserver`, `fvm:<version>` |
  | Project folders | `pods:<rel>`, `venv:<rel>`, `projgradle:<rel>` (`<rel>` of the folder itself) |
  | argos-translate | `argos-models`, `argos-cache` |
  | Docker | `docker:containers` (new); `docker:builder` stays |

- **Categories.**

  | Category | Rows |
  |----------|------|
  | `"Android"` | emulators and NDK |
  | `"Temp"` | temp rows |
  | `"Gradle"` | Gradle rows and project `.gradle` |
  | `"Flutter"` | pubcache, dartserver and fvm |
  | `"CocoaPods"` | Pods |
  | `"Python"` | venv |
  | `"AI models"` | argos-models |
  | `"Cache"` | argos-cache |
  | `"Docker"` | Docker |

- **Copy from the spec, verbatim** (used as each row's cost text):
  - Snapshots: `"The emulator starts from a cold boot next time. Its apps and data stay."`
  - Wipe: `"Like a factory reset: installed apps, logins and files on the emulator are gone. It stays in Android Studio and boots as a new phone."`
  - Temp: `"Leftover files from tools and scripts. Something that is still using it may fail."`
  - modules-2: `"Every project downloads its libraries again on the next build."`
  - JDK: `"Gradle downloads this Java version again when a project needs it."`
  - Pub cache: `"Packages download again on the next \`flutter pub get\`."`
  - Dart server: `"The editor rebuilds it, slower the first time."`
  - Pods: `"needs \`pod install\` again"`
  - venv: `"needs its packages installed again (for example \`uv sync\` or \`pip install\`)"`
  - Project `.gradle`: `"Gradle rebuilds it"`
  - argos models: `"Offline translation stops working until the language packages are installed again."`
  - Containers warning: `"A stopped container can hold data, such as a database. It is gone with the container."`
  - Unresolved-Flutter NDK warning: `"A Flutter project may use this NDK."`
- **Cost and restore are chosen by key, not by category.** The devtools hook in `cost_for` and `explain_for` runs first, right after `FIXED_COSTS`, so `"Android"` and `"AI models"` rows from devtools never get the system-image or Hugging Face text.
- **Temp:**
  - age `TMP_MIN_AGE = 2 * 86400`;
  - the temp root is `Config.tmp_root`: default `"/private/tmp"` only when `is_real_home(home)`, else `<home>/.fixture-root/tmp`;
  - the only allowed target outside home.
- **The `.android/avd` exception is narrow.** These names only, directly inside `<avd_dir>/<name>.avd`: `AVD_WIPE_NAMES`, defined in Task 4. Everything else under `.android/avd` stays refused.
- **Commits:** end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` and `Claude-Session: https://claude.ai/code/session_01U65UcZjQqUz3mkd3jHk55q`.
- **Full suite:** `python3 -m unittest discover -s tests -q`. It is green before this work: 591 tests.
- **No `innerHTML`** in `ui/index.html`. The node harness DOM has no `cloneNode`.

## Review Focus

1. **A running emulator, or one whose running state can't be read.** Neither of its rows is offered, at scan time or at delete time. *Tests: Task 4 `test_running_avd_not_offered`, `test_running_unknown_fails_closed`.*
2. **A temp folder written to between the scan and the delete.** It is refused with "Situation changed", even if it's still older than 2 days. *Test: Task 5 `test_tmp_changed_after_scan_refused`.*
3. **Both rows of one emulator ticked.** The clean neither fails nor counts the snapshots twice. *Test: Task 4 `test_snapshot_covered_by_wipe`.*
4. **A symlink planted where an allowed name should be.** Examples: `<avd>/snapshots` pointing at `~/Documents`, or a temp entry that is a symlink. These are never listed and never pass the gate. *Tests: Task 4 `test_symlinked_snapshots_refused`; Task 5 `test_tmp_symlink_not_listed`.*
5. **A venv-looking folder without `pyvenv.cfg`, or `Pods` without a `Podfile`.** Not listed, and refused by the gate. *Test: Task 3 `test_markers_required`.*

---

### Task 1: Docker build cache size and stopped containers

**Files:**
- Modify: `devclean_general.py`: `DOCKER_ARGV` (about line 63), `scan_docker` (about line 411), plus new copy constants next to `DOCKER_BUILDER_COST`
- Modify: `devclean_core.py`: `cost_for` (about line 1374, the `docker:` branches) and `explain_for` (restore for `docker:containers`)
- Test: `tests/test_general.py`

**Interfaces:**
- Produces:
  - `DOCKER_ARGV["docker:builder"] == ["docker", "builder", "prune", "-a", "-f"]`
  - `DOCKER_ARGV["docker:containers"] == ["docker", "container", "prune", "-f"]`
  - `DOCKER_CONTAINERS_WARNING` (the spec's warning)
  - `DOCKER_CONTAINERS_COST = "Stopped containers are removed. Starting the project again creates them."`
  - `parse_buildx_reclaimable(text: str) -> Optional[int]`

- [ ] **Step 1: Write the failing tests.** Fake `env.docker` runners that answer by argv. Tests:
  - `test_builder_size_from_buildx_du`: `system df` JSON reports Build Cache Reclaimable `"0B"`, and `docker buildx du` returns lines ending in `Reclaimable:\t3.999GB` and `Total:\t3.999GB`. Expect `size == 3_999_000_000` and `argv == ["docker","builder","prune","-a","-f"]`.
  - `test_builder_size_falls_back`: `buildx du` exits 1 → size comes from `system df` as today.
  - `test_stopped_containers_row`: Containers Reclaimable `"1.114GB"` → item `docker:containers`, tier `CAUTION`, kind `"docker"`, size `1_114_000_000`, warning `== DOCKER_CONTAINERS_WARNING`, not preselected.
  - `test_no_containers_row_when_zero`: reclaimable `"0B"` → no `docker:containers` row.
  - `test_validate_accepts_new_argv`: `validate_item` on a scanned `docker:containers` item passes; a forged argv is refused with "unexpected docker command".
- [ ] **Step 2: Run them and see them fail:** `python3 -m unittest tests.test_general -q`.
- [ ] **Step 3: Implement.**
  - `parse_buildx_reclaimable` finds the `Reclaimable:` line and reuses `parse_docker_size`.
  - `scan_docker` runs `["docker","buildx","du"]` with `DOCKER_TIMEOUT` only when `"Build Cache"` is in the rows. On any failure it keeps the `system df` value.
  - Add the containers row when its reclaimable is > 0.
  - Cost: `("~1 MIN", DOCKER_CONTAINERS_COST)`. Restore: `"Run the project again (for example \`docker compose up\`)."`
- [ ] **Step 4: Run** `python3 -m unittest tests.test_general -q`, then the full suite. All green.
- [ ] **Step 5: Commit** `Docker: build cache sized by buildx du and pruned with -a; stopped containers row`.

### Task 2: Gradle extras

**Files:**
- Modify: `devclean_core.py`: new `scan_gradle_extras(cfg) -> list` after `scan_gradle_versions`; wire it into `scan()` after `scan_gradle_versions`; gate rules in `validate_path` after rule 3; `RESCANNERS`; `cost_for` and `explain_for`; `execution_order` (wrappers ascending, like `gradle:`)
- Modify: `devclean_report.py`: drop `"gradle_modules"` from `measure_extras` and the `size["caches"] +=` line, because modules-2 is now an item in the Caches segment
- Test: `tests/test_devclean.py` (new class `GradleExtrasTests`), `tests/test_report.py`

**Interfaces:**
- Produces: `scan_gradle_extras(cfg: Config) -> list[Item]`, and `GRADLE_WRAPPER_RE = re.compile(r"^gradle-(\d+(?:\.\d+)+(?:-[\w.]+)?)-(bin|all)$")`.

- [ ] **Step 1: Write the failing tests.** Fixture `~/.gradle` with:
  - `caches/modules-2/files-2.1/x`;
  - `wrapper/dists/gradle-8.14.0-all`, `gradle-9.9.3-bin` and `gradle-REPLACEME-all`;
  - `jdks/eclipse_adoptium-17-aarch64-os_x.2/` with `jdks/eclipse_adoptium-17-aarch64-os_x.2.reserved.lock`;
  - `jdks/OpenJDK17U-x.tar.gz` and `jdks/OpenJDK17U-x.tar.gz.lock`;
  - `jdks/CACHEDIR.TAG`.

  Tests:
  - `test_modules_row`: `gradle-modules` is CAUTION, kind path, path `.gradle/caches/modules-2`, with the spec's cost.
  - `test_wrapper_rows`: `gradlewrap:gradle-9.9.3-bin` is CAUTION with warning `GRADLE_NEWEST_WARNING`. `gradlewrap:gradle-8.14.0-all` is SAFE and preselected. `gradlewrap:gradle-REPLACEME-all` is CAUTION with no warning.
  - `test_jdk_row_pairs_reserved_lock`: `gradlejdk:eclipse_adoptium-17-aarch64-os_x.2` is kind `"paths"`, with argv `["rm","-rf","--", <folder>, <folder>.reserved.lock]`, CAUTION.
  - `test_jdk_archives_row`: `gradle-jdk-archives` is OPTIN, kind `"paths"`, with argv listing both archive files and nothing else. `CACHEDIR.TAG` is never listed.
  - `test_gate_refuses_gradle_neighbours`: `validate_path` refuses `.gradle/gradle.properties`, `.gradle/init.d`, `.gradle/jdks` itself and `.gradle/wrapper/dists` itself.
  - `test_disk_map_counts_modules_once` (test_report): the Caches segment size equals the item sizes, with no extra modules-2 measurement added.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.**
  - Wrappers use the same newest-version logic as `scan_gradle_versions` (`version_key` on the captured version). Names that aren't versions are CAUTION with no warning.
  - Archives are files in `jdks` ending in `.tar.gz` or `.zip`, plus their `.lock`. They aren't symlinks.
  - Gate:
    - the exact `modules-2` path;
    - a direct child of `wrapper/dists`;
    - a direct child of `jdks` that is a directory, or a file ending in `.reserved.lock`, `.tar.gz`, `.zip` or `.lock`.
    - The gate never accepts `.gradle` itself or anything else.
  - Rescanner `"gradlewrap:"`, `"gradlejdk:"`, `"gradle-jdk-archives"`, `"gradle-modules"` → `scan_gradle_extras(cfg)`.
  - Restore:
    - wrappers: "Downloaded again by the next build that needs it."
    - JDKs and archives: "Downloaded again when a project needs that Java version."
    - modules-2: "Downloaded again by the next build."
- [ ] **Step 4: Run** the tests and the full suite. All green.
- [ ] **Step 5: Commit** `Gradle: downloaded libraries, wrapper distributions and JDKs`.

### Task 3: Pods, venv and project .gradle inside projects

**Files:**
- Modify: `devclean_core.py`:
  - new `PROJECT_EXTRAS` table;
  - new `_extra_items(cfg, root, d, filenames) -> list`;
  - `scan_projects` calls it for every walked folder through its own visit wrapper, which also calls the caller's `visit`, and dedupes by `realpath` with the existing `seen`;
  - `_rescan_projects` handles the new prefixes;
  - gate rule 1;
  - `cost_for` and `explain_for`;
  - `RESCANNERS` for `"pods:"`, `"venv:"`, `"projgradle:"`.
- Test: `tests/test_devclean.py` (new class `ProjectExtrasTests`)

**Interfaces:**
- Produces: `PROJECT_EXTRAS = {"Pods": ("pods", "CocoaPods", OPTIN), ".venv": ("venv", "Python", OPTIN), "venv": ("venv", "Python", OPTIN), ".gradle": ("projgradle", "Gradle", SAFE)}`, and `extra_marker_ok(parent: str, name: str) -> bool`, used by both the scan and the gate.
  - `Pods`: `Podfile` is a file in `parent`.
  - venv: `pyvenv.cfg` is a file in `parent/name`.
  - `.gradle`: any of `settings.gradle`, `settings.gradle.kts`, `build.gradle`, `build.gradle.kts`, `gradlew` is a file in `parent`.

- [ ] **Step 1: Write the failing tests.**
  - `test_pods_in_expo_ios`: `Projects/app/packages/mobile/ios/{Podfile,Pods/x}` → `pods:Documents/Projects/app/packages/mobile/ios/Pods`, OPTIN, category CocoaPods, label `app/packages/mobile/ios/Pods`, `meta["project_dir"]` = the ios folder. Found with no `package.json` anywhere.
  - `test_venv_in_python_project`: `Projects/spike/.venv/pyvenv.cfg` → `venv:…/spike/.venv`, OPTIN, category Python.
  - `test_project_gradle`: `Projects/svc/{settings.gradle.kts,.gradle/x}` → `projgradle:…/svc/.gradle`, SAFE, preselected.
  - `test_markers_required`: `.venv` without `pyvenv.cfg`, `Pods` without `Podfile`, and `.gradle` with no marker → no rows, and `validate_path` refuses each.
  - `test_extras_not_in_root_itself`: a `.venv` directly in the project root isn't listed. This is rule 1's existing "never directly in a root".
  - `test_symlinked_venv_not_listed`.
  - `test_rescan_extra`: `validate_item` on a scanned `venv:` item passes. After `pyvenv.cfg` is removed, it is refused.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.** In the visit wrapper, check the three names with `os.path.isdir(join(dp, name))` and `not islink`. The walk has already pruned them from `dirnames`, so use the filesystem, not `dirnames`. The gate's rule 1 adds `if base in PROJECT_EXTRAS and extra_marker_ok(parent, base): return real`, placed before the models hook. Each row's cost tag is `"~2 MIN"`, with the spec text.
- [ ] **Step 4: Run** the tests and the full suite. All green.
- [ ] **Step 5: Commit** `Projects: Pods, venv and project .gradle rows`.

### Task 4: devtools module and Android emulators

**Files:**
- Create: `devclean_devtools.py`
- Modify: `devclean_core.py`:
  - add `_devtools()` next to `_models()`;
  - `Env.running_avds: Callable[[], set] = lambda: set()`, which raises when unknown, plus the real implementation `_real_running_avds()` in `Env.real`;
  - `scan()` adds `_devtools().scan_avds(cfg, env)`;
  - `validate_path`: an avd allowance placed **before** the deny loop;
  - `RESCANNERS`;
  - the `validate_item` still-exists tuple gets `"avdsnap:"` and `"avdwipe:"`;
  - `cost_for` and `explain_for` get the devtools hook first;
  - `execute_items` skips covered rows.
- Modify: `devclean_report.py` and `devclean_ui.py`: the row dicts carry `"covered_by": it.meta.get("covered_by")`.
- Modify: `ui/index.html`: `sum(rows)` skips a row whose `covered_by` is also selected.
- Test: `tests/test_devtools.py` (new)

**Interfaces:**
- Produces in `devclean_devtools.py`:
  - `owns(it) -> bool`: true for every key prefix this module makes.
  - `cost(it) -> tuple` and `restore(it) -> str`.
  - `AVD_WIPE_NAMES: tuple`. The provisional list is `("userdata-qemu.img", "userdata-qemu.img.qcow2", "cache.img", "cache.img.qcow2", "encryptionkey.img", "encryptionkey.img.qcow2", "snapshots")`. Before coding, confirm it against the Android emulator's documented `-wipe-data` behaviour (developer.android.com emulator command-line docs and/or the emulator/Studio source). Drop any name you can't confirm the emulator recreates. Put the source link in the task report. Never `sdcard.img`, `*.ini`, `config.ini` or the `.avd` folder.
  - `scan_avds(cfg, env) -> list[Item]`.
  - `avd_allowed(real: str, cfg) -> bool`.
  - `rescan(key, cfg, env, now) -> list[Item]` for every devtools prefix. Later tasks extend it.
  - `covered_keys(items) -> set`: keys of selected items whose `meta["covered_by"]` is also among them.
- `_real_running_avds()`:
  - Runs `ps -axo command=` (timeout 3 s).
  - Returns the names given by `-avd <name>` or `@<name>` on lines whose program basename starts with `qemu-system` or is `emulator`.
  - Raises on any failure.

- [ ] **Step 1: Write the failing tests.** Fixture `~/.android/avd`:
  - `Pixel.avd/{config.ini, sdcard.img, userdata-qemu.img, userdata-qemu.img.qcow2, cache.img, snapshots/default_boot/x}` and `Pixel.ini`;
  - `TV.avd/` with no snapshots.

  Tests:
  - `test_snapshot_row`: `avdsnap:Pixel` is CAUTION, kind path, path `…/Pixel.avd/snapshots`, label `"Pixel: snapshots"`, category Android, with the spec's cost.
  - `test_no_snapshot_row_when_empty`: TV has no `avdsnap:` row.
  - `test_wipe_row`: `avdwipe:Pixel` is kind `"paths"`. Its argv is `["rm","-rf","--"]` plus exactly the existing `AVD_WIPE_NAMES` paths, sorted, never `sdcard.img` or `config.ini`. Size = the sum of file and folder sizes. Label `"Pixel: wipe data"`.
  - `test_running_avd_not_offered`: `env.running_avds = lambda: {"Pixel"}` → both Pixel rows PROTECTED, kind info, note `"Running: close the emulator first."`. At delete time a scanned row is refused after the emulator starts.
  - `test_running_unknown_fails_closed`: `running_avds` raises → rows PROTECTED, note `"Couldn't tell whether this emulator is running."`.
  - `test_avd_outside_dir_not_offered`: an `.ini` whose `path=` points outside `avd_dir` → no offerable row.
  - `test_gate_only_allowlisted_names`:
    - `validate_path` accepts `…/Pixel.avd/snapshots` and `…/Pixel.avd/userdata-qemu.img`;
    - it refuses `…/Pixel.avd/config.ini`, `…/Pixel.avd/sdcard.img`, `…/Pixel.avd`, `~/.android/avd` and `…/Pixel.avd/snapshots/default_boot`.
  - `test_symlinked_snapshots_refused`: `snapshots` is a symlink to a folder in `Documents` → no row, and the gate refuses it.
  - `test_snapshot_covered_by_wipe`: the snapshot row has `meta["covered_by"] == "avdwipe:Pixel"`. Run `execute_items` with both, using a fake runner. The wipe runs; the snapshot row yields `ok=True` with message `"Included in Pixel: wipe data"` and runs no command; the runner is called once.
  - `test_android_cost_not_system_image_text`: `cost_for(avd row)` is not the SDK Manager text.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.**
  - Gate: in `validate_path`, right after the home check, add `if _devtools().avd_allowed(real, cfg): return real`. It holds when:
    - `basename(real)` is in `AVD_WIPE_NAMES`;
    - `parent` ends in `.avd`;
    - `dirname(parent) == realpath(cfg.avd_dir)`.

    The existing `realpath == normpath` check already rules out symlinks in the chain.
  - `execute_items` skips keys in `covered_keys(items)` with the message above.
  - The page's `sum` skips a row when `covered_by` is selected too.
- [ ] **Step 4: Run** the tests and the full suite. All green.
- [ ] **Step 5: Commit** `Emulators: snapshot and wipe-data rows per AVD`.

### Task 5: Leftover temp folders

**Files:**
- Modify: `devclean_core.py`:
  - `Config.tmp_root: Optional[str] = None`, resolved in `__post_init__` as in Global Constraints;
  - `scan()` adds `_devtools().scan_tmp(cfg, env, now)`;
  - `validate_path`: `if _devtools().tmp_allowed(real, cfg): return real` placed **before** the home check;
  - `RESCANNERS["tmp:"]`;
  - the still-exists tuple gets `"tmp:"`;
  - `validate_item` calls `_devtools().validate_fresh(it, fresh)` for `tmp:` (refuses `SITUATION_CHANGED` when `fresh.mtime != it.mtime` or `fresh.size != it.size`).
- Modify: `devclean_devtools.py`: `TMP_MIN_AGE`, `TMP_MAX_ENTRIES = 50_000`, `tmp_check(path, root_dev, now) -> Optional[tuple[int, float]]` (size, newest mtime) or None when refused, `scan_tmp`, `tmp_allowed`, `validate_fresh`, cost and restore
- Test: `tests/test_devtools.py`

**Interfaces:**
- `tmp_check` walks with lstat and never follows symlinks. It returns None when it finds any of:
  - a socket;
  - a FIFO;
  - an `st_dev` different from `root_dev`;
  - more than `TMP_MAX_ENTRIES` entries;
  - an `OSError`;
  - a newest mtime later than `now - TMP_MIN_AGE`.

  Size = the sum of `st_blocks * 512`.

- [ ] **Step 1: Write the failing tests.** Fixture temp root = `cfg.tmp_root` inside the fixture home. Set mtimes with `os.utime`.
  - `test_old_folder_listed`: a folder with every mtime 3 days old → `tmp:<name>`, CAUTION, kind path, category Temp, with the spec's cost and its size.
  - `test_recent_file_inside_blocks`: one file inside touched 1 hour ago → no row.
  - `test_socket_blocks`: a Unix socket bound inside (`socket.AF_UNIX` in the fixture) → no row.
  - `test_fifo_blocks`: an `os.mkfifo` inside → no row.
  - `test_other_owner_not_listed`: `env.user_uid = lambda: os.getuid() + 1` → no rows.
  - `test_tmp_symlink_not_listed`: a top-level symlink → no row, and the gate refuses it.
  - `test_too_many_entries_not_listed`: patch `TMP_MAX_ENTRIES = 3` with 5 files → no row.
  - `test_tmp_changed_after_scan_refused`: scan, then write a file inside with an mtime of 3 days ago + 1 s → `validate_item` raises `SITUATION_CHANGED`.
  - `test_gate_outside_home_only_tmp_children`: `validate_path` accepts `<tmp_root>/x` and refuses `<tmp_root>` itself, `<tmp_root>/x/y`, and a path outside both home and the temp root.
  - `test_real_home_default`: `Config(home=<real home>)` has `tmp_root == "/private/tmp"`. This constructs the config only and reads nothing.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.**
  - `tmp_allowed(real, cfg)`: `dirname(real) == realpath(cfg.tmp_root)`, not a symlink, and `lstat(real).st_uid == os.getuid()`.
  - Cost tag `"CHECK"`, with the spec text. Restore: `"Can't be restored. The tool that made it creates it again if it needs it."`
  - The item's `mtime` is the newest mtime.
- [ ] **Step 4: Run** the tests and the full suite. All green.
- [ ] **Step 5: Commit** `Temp: leftover folders in /private/tmp, two days untouched and nothing live inside`.

### Task 6: NDK versions, Dart and Flutter, argos-translate

**Files:**
- Modify: `devclean_devtools.py`:
  - `class PinFinder(cfg)` with `.visit(root, dp, dn, fn)`, `.ndk_pins: dict[str, list[str]]` and `.fvm_pins: dict[str, list[str]]` (version → project labels), plus `.flutter_projects: list[tuple[label, Optional[fvm_version]]]`;
  - `flutter_ndk(flutter_root: str) -> Optional[str]`;
  - `scan_ndk(cfg, env, pins: Optional[PinFinder])`, `scan_dart(cfg, env, pins)`, `scan_argos(cfg)`;
  - gate helpers extended in a new `allowed_path(real, cfg)` that covers NDK, pub, dartServer, fvm and argos;
  - cost and restore.
- Modify: `devclean_core.py`:
  - `scan()` builds `pf = _devtools().PinFinder(cfg)` and passes a visit wrapper calling both `mf.visit` and `pf.visit` to `scan_projects`, then adds the three scans;
  - `validate_path`: `if _devtools().allowed_path(real, cfg): return real` placed next to the models hook, inside home, after the deny loop;
  - `RESCANNERS` for `ndk:`, `pubcache`, `dartserver`, `fvm:`, `argos-` (rescans pass `pins=None`).
- Modify: `devclean_tools.py`: `SEARCH_DIRS["flutter"] = ["/opt/homebrew/bin", "/usr/local/bin", "~/fvm/default/bin", "~/flutter/bin", "~/development/flutter/bin"]`
- Test: `tests/test_devtools.py`

**Interfaces:**
- Pins:
  - `ndkVersion\s*=?\s*["']([\d.]+)["']` in `build.gradle` / `build.gradle.kts`, and `android.ndkVersion=([\d.]+)` in `gradle.properties`, are literal pins.
  - `ndkVersion\s*=?\s*flutter\.ndkVersion` marks a Flutter project. Its fvm version comes from `.fvmrc` (`{"flutter": "<v>"}`) or `.fvm/fvm_config.json` (`flutterSdkVersion`), searched in this folder and its parents up to the root.
  - Read only files the walk lists in `fn`, plus `android/app/` files the walk reaches itself.
- `flutter_ndk(root)`: searches `packages/flutter_tools/gradle/` recursively for `ndkVersion` with a `= "x.y.z"` assignment (Kotlin `val ndkVersion: String = "…"` or Groovy `… ndkVersion = "…"`). Returns the first match.
  - With an fvm version, the root is `~/fvm/versions/<v>`.
  - Without one, the root is `dirname(dirname(realpath(env.find_tool("flutter"))))`.
  - Unresolved → `None`.
- NDK rows:
  - `ndk:<version>` for each directory in `<sdk>/ndk`, plus `ndk:ndk-bundle` for `<sdk>/ndk-bundle` if present.
  - All CAUTION.
  - The newest (by `version_key`) gets the warning `"The newest NDK. It downloads again on the next build that needs it."`.
  - Pinned or resolved versions get the note `"used by a, b"` and the warning `"The a, b project(s) download it again on the next build."`.
  - If any Flutter project couldn't be resolved, every NDK row also gets `"A Flutter project may use this NDK."`.
- Dart and Flutter rows:
  - `pubcache`: kind paths, argv `rm -rf --` plus the existing ones of `~/.pub-cache/hosted` and `~/.pub-cache/git`. CAUTION.
  - `dartserver`: path `~/.dartServer/.analysis-driver`. SAFE, preselected.
  - `fvm:<v>` for each `~/fvm/versions/<v>`: CAUTION, note `"used by …"` or `"no project pins it"`.
- argos rows:
  - `argos-models`: `~/.local/share/argos-translate/packages`, CAUTION, category AI models. The note is `"Last changed YYYY-MM-DD."` from the newest mtime of its direct children.
  - `argos-cache`: `~/.local/cache/argos-translate`, SAFE, preselected, category Cache.

- [ ] **Step 1: Write the failing tests.**
  - `test_literal_ndk_pin`: the project `tvapp/android/app/build.gradle.kts` contains `ndkVersion = "28.2.13676358"`. Expect `ndk:28.2.13676358` with note `"used by tvapp"`.
  - `test_flutter_ndk_resolved_via_fvm`: the project has `.fvmrc` `{"flutter":"3.47.6"}` and `android/app/build.gradle.kts` with `ndkVersion = flutter.ndkVersion`. Fixture `~/fvm/versions/3.47.6/packages/flutter_tools/gradle/src/main/kotlin/FlutterExtension.kt` contains `val ndkVersion: String = "28.2.13676358"`. The row names the project.
  - `test_flutter_ndk_via_find_tool`: there is no fvm pin, and `env.find_tool` returns a fixture flutter binary path. The version is resolved through it.
  - `test_unresolved_flutter_warns_all`: `find_tool` returns None → every `ndk:` row carries `"A Flutter project may use this NDK."`.
  - `test_older_ndk_has_no_newest_warning`.
  - `test_pubcache_never_touches_tools_or_login`: the fixture has `bin/`, `global_packages/` and `credentials.json`. The argv lists only `hosted` and `git`. The gate refuses `~/.pub-cache` itself, `bin`, `global_packages` and `credentials.json`.
  - `test_dartserver_row_preselected`.
  - `test_fvm_pinned_and_unpinned`.
  - `test_argos_rows`: the models row is category AI models with the spec cost (not the Hugging Face text); the cache row is preselected.
  - `test_rescan_without_pins_passes`: `validate_item` on a scanned pinned `ndk:` row passes, because the fresh warning is a subset.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.**
  - The gate's `allowed_path` accepts exactly:
    - a direct child of `<sdk>/ndk`;
    - `<sdk>/ndk-bundle`;
    - `~/.pub-cache/hosted` and `~/.pub-cache/git`;
    - `~/.dartServer/.analysis-driver`;
    - a direct child of `~/fvm/versions`;
    - the two argos paths.

    None of these may be reached through a symlink, which the existing realpath check covers.
  - Costs:
    - NDK `f"{human} DL"`;
    - pubcache `f"{human} DL"`;
    - dartserver `"SLOWER"`;
    - fvm `f"{human} DL"`;
    - argos-models `f"{human} DL"`;
    - argos-cache `"NO COST"`.
  - Restores:
    - NDK: `"Download it again in Android Studio › SDK Manager, or the next build does."`
    - pubcache: `"Run \`flutter pub get\`."`
    - dartserver: `"Rebuilt by the editor."`
    - fvm: `"Run \`fvm install <v>\`."`
    - argos-models: `"Install the language packages again in the tool that uses them."`
    - argos-cache: `"Downloaded again on demand."`
- [ ] **Step 4: Run** the tests and the full suite. All green.
- [ ] **Step 5: Commit** `NDK versions, Dart and Flutter caches, fvm versions, argos-translate`.

### Task 7: Disk map, page, README, version

**Files:**
- Modify: `devclean_report.py`: `segment_of`:
  - `"Temp"` → `"other"`;
  - `"CocoaPods"` and `"Python"` → `"caches"`;
  - `ndk:` and AVD rows stay `"android"` through the category;
  - `argos-models` → `"models"` through the category.
- Modify: `ui/index.html`: `ICON` gets `Temp: "Tm", CocoaPods: "Po", Python: "Py"`. The project-folders copy mentions Pods and virtual environments.
- Modify: `README.md`: the new areas and tiers; the protection rules (the `.android/avd` exception and its names; the temp root as the only target outside home, with its rules); the Docker build cache prune `-a`.
- Modify: `VERSION`: `0.6.0`
- Test: `tests/test_report.py`

- [ ] **Step 1: Write the failing tests.**
  - `test_new_categories_segments`: each new key goes to the segment above.
  - `test_reclaim_counts_wipe_once`: two AVD rows, both offerable → the android reclaim counts the wipe row and not the covered snapshot row. `disk_map` uses `covered_by` only when both are present in the offerable list.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.** Also check the page once in a browser against a fixture server on a temp home: the rows render with icons and the totals are right. Use browser-tool screenshots only, and never press Delete.
- [ ] **Step 4: Run** the full suite. All green.
- [ ] **Step 5: Commit** `Disk map, page icons, README and version 0.6.0 for the audit gaps`.
