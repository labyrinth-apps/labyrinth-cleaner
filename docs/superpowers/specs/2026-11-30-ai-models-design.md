# Forgotten AI models — design

Status: draft, 2026-11-30.

## Why

The user freed about 50 GB by deleting two Flux image models that they had forgotten about, and Labyrinth Cleaner had never shown them. A project (`~/Documents/Projects/hitpoint-art-spike`) downloaded them with mflux into a Hugging Face cache of its own, inside the project at `hf/hub/models--black-forest-labs--flux-3-image-klein` (and one more). The app looks in only two places that could have held them, and recognises neither case:

- it looks for Hugging Face models only in `~/.cache/huggingface`, and shows that folder as one total ("Hugging Face models"), so a big model you've forgotten can't be told apart from the rest;
- in project folders it only offers the build folders of Flutter and web projects (`build`, `.dart_tool`, `node_modules`, `.next`). Everything else under a project root is walked past.

What success looks like: the next time a forgotten model sits in a project or in the Hugging Face cache, the app shows it as its own row, with its name, size and age, so the user can decide.

## Goals

1. **Hugging Face model folders, one row each.** Any Hugging Face cache entry (`models--<org>--<name>`, `datasets--…`, `spaces--…`) found in a project folder, under any parent name the project chose (`hf/hub`, `cache`, `.cache/huggingface/hub`, …), plus every entry of `~/.cache/huggingface/hub`.
2. **Loose model files, one row each.** Regular files in project folders with a model extension, larger than 500 MB (`core.LARGE_MIN_SIZE`).
3. **The page and the CLI show them** in a new "AI models" group, next to the other groups.

## Non-goals

- Searching the whole home folder, Desktop or Documents beyond the project folders (approach B below). The user can add any folder as a project folder in the app already.
- Spotlight search (approach C below).
- Ollama, LM Studio and other model apps' own stores (`~/.ollama`, `~/.lmstudio`, …). Ollama models share blobs and must be removed with `ollama rm`, so it's a separate piece of work. Worth doing later; it isn't what bit the user.
- Reading `HF_HOME` or `HF_HUB_CACHE`. The app starts from Finder or at login, without the user's shell variables, so it can't see them. The folder scan finds project-local caches without them.
- Python virtual environments (`.venv`). They're still walked past, as today.

## Anti-goals (failure even if it works)

- Pre-selecting a model, or deleting one in a "clean everything safe" pass. Every model row is "Check first" and starts unticked.
- Touching the Hugging Face login: `~/.cache/huggingface/token`, `stored_tokens` and anything else outside the download folders stays, as today.
- Offering generated output. A project's `out/` folder of images, for example, has no model extension and is never listed.
- Following a symlink into or out of a cache, or deleting through one.
- Counting the same bytes twice (a model listed both as a Hugging Face row and as a loose file, or by two overlapping project roots).
- New macOS permission prompts. The scan reads only folders it already reads.

## Approaches

- **A. Add it to the project scan (chosen).** `find_projects` already walks every project root to depth 6, pruning `PRUNE_DIRS` and symlinks. The same walk notes Hugging Face cache entries and large model files, and `~/.cache/huggingface/hub` gets per-entry rows. This costs almost no extra scan time and adds no new prompts. A model outside the project folders isn't found unless the user adds that folder.
- B. A separate walk of the whole home folder. It finds more, but it's slow and opens Desktop and Documents, which brings privacy prompts. Rejected.
- C. Spotlight (`mdfind`) for model extensions. It's fast, but Spotlight skips hidden folders (`.cache`, `hf/hub` content), and Hugging Face blobs have no extension. It would have missed the user's Flux models. Rejected.

The user picked A ("ok"), and asked for both kinds of row: Hugging Face folders and loose files ("ya lets do both").

## What gets listed

### Hugging Face entries

- **What counts as an entry:**
  - a directory named `models--*`, `datasets--*` or `spaces--*`;
  - not a symlink;
  - with a `snapshots` or `blobs` child directory, which distinguishes a real cache entry from a folder that merely has that name.
- **Where entries are found:**
  - **in a project root:** wherever the walk visits, including hidden folders that aren't in `PRUNE_DIRS`;
  - **in `~/.cache/huggingface/hub`:** every entry there.
- **Once found, an entry is final.** The walk does not descend into it: no loose files are looked for inside, and no nested projects.
- **One row per entry:**
  - **label:** `<org>/<name>`, from the folder name split on `--`. Datasets get a "dataset " prefix and spaces a "space " prefix.
  - **where:** the project it sits in (relative path), or "Hugging Face cache" for `~/.cache`.
  - **size:** the bytes on disk, using the same measuring as other rows. Blobs are counted once, and the symlinks in `snapshots` are not followed.
- **Deletion:**
  - tier "Check first" (`CAUTION`), unticked;
  - deleted with `rm -rf` of the entry folder (it's re-downloadable), as the Hugging Face row is today;
  - cost text: "Downloaded again the next time something uses it, which can take a long time."
  - Restore text: as today's Hugging Face row.
- **What's left of `~/.cache/huggingface`:** the remaining download folders, `datasets` and `xet` (`HF_DOWNLOAD_DIRS` minus `hub`), stay as one row named "Hugging Face download cache". Any other leftovers in `hub` (for example `.locks`) aren't offered.

### Loose model files

- **Extensions, compared casefolded:** `.safetensors`, `.gguf`, `.ggml`, `.ckpt`, `.pt`, `.pth`, `.onnx`, `.mlmodel`. `.bin` is left out on purpose because it's too generic.
- **What counts:**
  - regular files only: no symlinks and no cloud-only files (`core.is_dataless`);
  - larger than 500 MB;
  - found anywhere the project walk visits, outside Hugging Face entries.
- **One row per file:**
  - **label:** the path relative to its project root;
  - **where:** that project root.
- **Deletion:** moved to the Trash (`kind="trash"`, through the existing trash helper), never `rm`, because the user may have downloaded it by hand and it may be hard to get again.
  - Tier: `REVIEW`, the same as large Downloads files, unticked.
  - Restore text: as the Downloads rows ("Put it back from the Trash").

### Age shown on rows

- **The rule:** "last used" is the newest of the Spotlight last-used date (`env.last_used`, as Downloads does) and the modification time, across the row's files. For a Hugging Face entry, that means the files in `blobs`.
- **Never "not used for months" without evidence.** If only the download date is known, the row says "downloaded <date>".
- **Rows are listed at any age.** Unlike Downloads, there's no 90-day minimum: a model is worth seeing whenever it's big, and the user decides.
- **Left to the builder:** reading atime as well, after checking in a temp folder on APFS whether a Python read updates it.

### Where the rows appear

- **Page:** a new segment "AI models" (id `models`) in `devclean_report.SEGMENTS`, between "Browsers" and "Docker". It is item-sized (`ITEM_SIZED`, `MEASURED`), with a new colour and icon in `ui/index.html`, following the browsers segment's pattern.
- **Order:** rows are sorted by size, largest first.
- **CLI:** the same rows appear in the CLI's table.
- **Item kinds:**
  - Hugging Face entries are `kind="path"`, with category "AI models" and key `hfmodel:<path relative to home>`;
  - loose files are `kind="trash"`, with category "AI models" and key `modelfile:<path relative to home>`.

## Safety rules (delete check)

- **`validate_path` accepts a Hugging Face entry only when all of these hold:**
  - its name matches `^(models|datasets|spaces)--.+`;
  - it is a real directory with a `snapshots` or `blobs` child;
  - no part of the path from home to it is a symlink;
  - it lies inside an accepted project root (`check_project_root`) or directly in `~/.cache/huggingface/hub`.
- **Narrower rule for `~/.cache/huggingface`:** rule 4e is narrowed so that `hub` itself is no longer deletable whole; only its entries are. `datasets` and `xet` stay deletable.
- **Loose files** go through the trash path's checks: a regular file, the extension in the list, larger than 500 MB, and inside an accepted project root.
- **Rescan before delete:** `validate_item` compares each new key against a fresh rescan (new `RESCANNERS` entries `hfmodel:` and `modelfile:`), as other kinds do. A file or folder that changed or disappeared since the scan is refused ("Situation changed").
- **Overlapping roots:** dedupe uses `realpath`, as `scan_projects` does.

## Other constraints (from the project, unchanged)

- Tests use fixture homes in temp dirs only. They never read the real `~/.cache` or real project folders, and never run real deletions.
- Development never deletes the user's real models.
- No `innerHTML` in `ui/index.html`.
- The README documents the new group: what is listed, the exact extensions, the 500 MB threshold, and that the Hugging Face login is kept.
- VERSION goes to 0.5.0. Releasing is the user's call.

## Calls made after the builder check (2026-11-30)

1. **"Project root" always means an entry of `cfg.project_roots`.** Examples are `~/Documents/Projects` and a folder the user added.
   - **No project marker needed.** A finding needs no `pubspec.yaml` or `package.json`. Any folder the walk visits counts. The user's Flux project was a Python project with neither.
   - **Labels and "where" are measured from the project folder.** That's the first folder level under the root (e.g. `hitpoint-art-spike`).
   - **Rescan looks at one path only.** Rescanning a model key re-checks that one path, together with its chain of parents up to the root. It doesn't walk the whole root again.
2. **The leftover row keeps its current identity.** It is still key `dotcache:huggingface` in the Caches segment, `kind="paths"`.
   - **Label:** "Hugging Face download cache".
   - **What it deletes:** only `datasets` and `xet` (whichever exist), no longer `hub`.
   - **When it appears:** if neither exists, there is no row.
3. **No double counting across sources or segments.**
   - **One shared `seen` set.** The `~/.cache/huggingface/hub` scan and the project walk share a set of `realpath`s, and the first finding wins.
   - **What the walk never descends into:** `~/.cache`, `~/Downloads`, `~/Library` and `~/.Trash`, in case a project root contains them. Those have their own scanners.
   - **Already-offered folders stay out.** Folders already offered as build folders are pruned today (`PRUNE_DIRS`), so their contents are never offered twice.
4. **Size floor for Hugging Face entries: 10 MB.** Smaller entries (tokenizers, configs) aren't listed. They stay on disk, which costs little.
5. **Loose files get the same check as Downloads.**
   - **Same file, unchanged:** the inode, size and modification time from the scan must still match at delete time.
   - **Plus:** the file must be inside an accepted project root.
6. **Age for Hugging Face entries comes from two cheap reads:**
   - the newest modification time over the files in `blobs` (stat only);
   - plus one `env.last_used` call, on the largest blob.
7. **An old selection of the combined row is refused.** A selection made before this change, where the combined `dotcache:huggingface` row still includes `hub`, is refused with "Situation changed", because the fresh rescan builds a different argv.

## Left to the builder

- **The walk:** how it carries the extra findings. Extend `find_projects` to yield model findings, or add a sibling walker that shares its prune rules. It must still be one pass over the tree.
- **Copy:** exact wording of row notes and of the segment's empty state, in the app's existing voice.
- **Look:** icon and colour for the segment.
- **atime:** whether to use it (see "Age shown on rows").

## Changes after the final review (2026-11-30)

1. **The Trash helper moves model files (user-approved).** The shipped helper (`labyrinth-trash`, rules in `app/Sources/LabyrinthKit/TrashCheck.swift`) accepted only Downloads files, Xcode archives and apps, so every `modelfile:` row ended "REFUSED". It gains one target, `TrashTarget.modelFile`, checked only when no application root, Downloads or Archives rule matches. It is accepted only when all of these hold:
   - the path is below home (never the system Applications branch), with at least one folder between home and the file;
   - the file name ends in `.safetensors`, `.gguf`, `.ggml`, `.ckpt`, `.pt`, `.pth`, `.onnx` or `.mlmodel`, compared case-insensitively on ASCII (never `.bin`);
   - the first folder below home is not `Library`, `.cache`, `.Trash`, `Downloads`, `Applications`, nor a home folder of `protected_paths` (`Desktop`, `Pictures`, `Movies`, `Music`, `.ssh`), and the path is not under `.android/avd`, all compared case-insensitively;
   - every component is lstat'ed with no symlink, every folder is a folder, and the leaf is a regular file;
   - its lstat size is strictly larger than 500 MB (`core.LARGE_MIN_SIZE`);
   - `realpath` gives the path back unchanged (as for the other targets).
   The Python gate (`validate_file` and `project_chain`) stays the authority; the helper is a second, independent check.
2. **A Hugging Face entry that changed since the scan is refused.** `validate_item` compares the fresh rescan of an `hfmodel:` key with the item the user saw: a different size or last-used/modified time is "Situation changed", and so is a size or time that wasn't known at scan time.
3. **Nested project roots.** A Hugging Face entry whose parent folder is any configured project root is never listed (`Finder.visit`) and never deletable (`allowed_path`, the one-path rescan), wherever the roots are. Before, with roots `~/Projects` and `~/Projects/art`, an entry directly in `art` was deletable outside `~/Documents` and a refused row under it.
4. **Cloud-only model files.** `validate_file` refuses a file that became cloud-only (`core.is_dataless`) since the scan, as defense in depth.
