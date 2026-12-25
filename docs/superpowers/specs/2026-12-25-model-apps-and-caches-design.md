# Ollama, LM Studio and more developer caches: design

Status: approved by the user, 2026-12-25. Target version: 0.8.0.

## Why

Models in Ollama and LM Studio can take up a lot of space, and the app doesn't list them. The AI models design (2026-11-30) left them as "worth doing later". The 0.4.0 design named Cargo, Go, Yarn, Bun and Conda as the next caches.

The user's own Mac has only Yarn (512 MB) and Bun (229 MB) of these. Knowing that, they chose to build everything (2026-12-25), so this version is mostly for other people's Macs.

What success looks like: someone with these tools sees each model and cache with the space it would really free, and removing one never breaks a model, program or environment they kept.

## What the real tools do

Tested on 2026-12-25 on Apple Silicon in a throwaway folder: Ollama 0.40.26, Go 1.27.5, Cargo 1.101.0, conda 26.11.0 (Miniforge), Yarn 4.9.2, and the installed Bun. LM Studio was **not** run. Its folder layout comes from its documentation.

- **Ollama** copies share files. A model and its copy both report 91 MB, but removing one freed 4 KB. Removing the second freed the rest.
- **Ollama** keeps names in two places: `manifests/` (plain files) and, in this version, `manifests-v2/` (symlinks into `blobs/`). A copy was only in the second. For every model, the API's digest was the SHA-256 of the manifest, and its date was the entry's own date to the nanosecond. But a copy of the folder made with `cp -Rp` or `ditto` and used through `OLLAMA_MODELS` gave the same names, digests and dates. `/api/show` told them apart: the first `FROM` line is the full path of the model's file.
- **Ollama** deletes a model that is loaded without complaint. The API answers 200 for a delete and 404 for an unknown name. Nothing can be removed while its server is off.
- **Go**'s module files are read-only: `rm -rf` fails with "Permission denied". `go clean -modcache` works and leaves `~/go/bin` alone.
- **Conda**: `conda clean --packages --tarballs --dry-run --json` said 104 MB, and the real run freed about that. The whole `pkgs` folder was 458 MB. The environment still worked. The dry run also names the package folders it would clean.
- **Yarn**: a Plug'n'Play project stopped working without `~/.yarn/berry/cache` ("Required package missing from disk") until `yarn install`. A `node_modules` project kept working.
- **Cargo**: after removing `registry/cache` and `registry/src`, `cargo fetch` downloaded them again. Programs in `~/.cargo/bin` and the login (`credentials.toml`) are in other folders.
- **Bun**: after removing `~/.bun/install/cache`, a project and a global package kept working. Bun may share disk blocks between its cache and projects, so the cache can free less than its size. Bun's documentation describes an optional setting (`globalStore`) that makes projects use files inside the cache. I couldn't get it to happen in a test.

## Goals

Every row starts unticked on the page.

### AI models

| Row | How it's removed | Group |
|---|---|---|
| One per Ollama model | Ollama's own delete, through its local API | Check first |
| One per LM Studio model folder | Moved to the Trash | Review |

**Ollama** (`~/.ollama/models`)
- Models, sizes and names are read from both manifest folders, so they are listed even when Ollama is closed. A symlinked manifest counts only if it points straight into the same `blobs` folder. Every name counts as a user of its files, including names Ollama hides from its own list and every build of a model with several.
- If any manifest can't be read or has an unknown format, no Ollama model is offered: the app couldn't know what shares files with it. The rows say "Couldn't read all of Ollama's models".
- **The size is what removing that one model frees:** the bytes no other model uses. When files are shared, the note says so: "Shares 4.1 GB with llama3:latest. That space is freed when both are gone."
- Ticking models that share files can free more than the page adds up. It never adds up to more than is freed. A row that shares a lot isn't folded away as a small item.
- **The disk map and the growth total** count each stored file once, separately from the rows.
- **Held back, with the reason:** Ollama isn't running ("Open Ollama first"), or the model is loaded ("In use now. Stop it with `ollama stop NAME`").
- **The right folder:** Ollama can be set to keep its models elsewhere, and the app can't see that setting. Port 11434 could even lead to another computer. So models are offered only when all three are true, and they are checked again right before each delete:
  - the program listening on 127.0.0.1:11434 is Ollama, run by this user on this Mac;
  - every model it lists has the same name, digest and date (to the microsecond) as an entry in this folder;
  - the file path Ollama gives for a model is in this folder's `blobs`. *(Added after the final review: without it, someone who had copied their models to another disk could have lost the copy in use.)*

  Otherwise the rows are held back: "Couldn't confirm that Ollama uses this folder".
- **What counts as changed:** the name and digest must be the same as in the scan. The size it frees may have grown, because a copy was removed first, but not shrunk.
- After a delete, the name must be gone from both folders, or the row counts as failed.
- Cost: the size as a download, "Ollama downloads it again when you pull it." A model whose name has no registry download, such as one made with `ollama create` or `ollama cp`, can't be told apart reliably. So every row also says "If you made or changed this model yourself, it can't be downloaded again."

**LM Studio** (`~/.lmstudio/models`, and `~/.cache/lm-studio/models` from older versions)
- One row per `<publisher>/<model>` folder, whatever the files inside are (GGUF or MLX). The whole folder moves, so Put Back restores it.
- Held back while LM Studio or its background service (`llmster`) runs ("Quit LM Studio first"), and when the app can't tell.
- The Trash helper gets one new rule: a real folder exactly two levels below one of those two folders. No symlink on the way, and owned by the user.
- Before the helper is called, the delete check compares the folder with the scan: same folder, same total size, same newest file date. A file added since then means "scan again".
- Models the user moved to another folder in LM Studio's settings aren't found. Adding that folder as a project folder lists its large model files, as today.

### Caches

| Row | What goes | How | Group |
|---|---|---|---|
| Bun cache | `~/.bun/install/cache` | delete | Safe |
| Conda packages | downloads and packages no environment uses | `conda clean --packages --tarballs -y` | Safe |
| Cargo downloads | `~/.cargo/registry/cache`, `~/.cargo/registry/src`, `~/.cargo/git/checkouts`, `~/.cargo/git/db` | delete | Check first |
| Go modules | `~/go/pkg/mod` | `go clean -modcache` | Check first |
| Yarn shared cache | `~/.yarn/berry/cache` | delete | Check first |

- **Safe or Check first:** the last three are used directly when projects build, like Gradle's libraries and the Dart package cache, which are already "Check first". Bun's and conda's aren't needed by what is already installed.
- **Command line:** only Bun joins what `--yes` cleans, like npm and uv.
- **Bun** shows "up to" and stays out of the totals, like pnpm. If the cache has a `links` folder with anything in it, projects may be using it: the row moves to "Check first", gets a warning like Yarn's, and `--yes` skips it. This is checked again right before the delete.
- **Conda** shows the dry run's size, never the whole folder's. One row per installation found in the usual places, and a folder two of them share is counted once. The row is shown but not offered when the dry run fails or takes over 20 seconds, when it names a folder other than that installation's or `~/.conda/pkgs`, or when conda is set to allow symlinked packages (`conda config --show allow_softlinks always_softlink --json`). The dry run is repeated right before cleaning. Nothing to clean means no row.
- **Yarn's warning:** "Projects that use Yarn Plug'n'Play stop working until you run `yarn install` in them."
- **Go** runs with the module folder set to exactly the one shown, ignoring the user's Go settings, and never downloads another Go version.
- **Tool not found:** the row is shown with the command to run, as for uv and pnpm.
- Go's build cache and Yarn 1's cache are in `~/Library/Caches` and already listed there. They get proper names and costs instead of "unknown".

### Fix: `~/.cache/lm-studio`

0.7.0 lists this folder as an unknown cache under "Check first", and deletes it for good, including models and anything else LM Studio keeps there. It is no longer listed as a cache, and the delete check refuses it. Only its model folders are offered, through the Trash.

### What grew

- Ollama is compared as one total, "Ollama models". A single row's size can jump from 0 to 4 GB just because a copy was removed.
- The rest works as it is. Nothing counts as new after this update, because the scanner changed.

## Constraints

- The delete check rules stay: each item is looked at again right before it is removed, and refused if it changed.
- Ollama is contacted only at `127.0.0.1:11434`, with a short timeout, never through a proxy or another address. No other network use. The app never starts or stops Ollama, LM Studio or any other tool.
- Fixture runs never contact Ollama or run `go` or `conda`. No flag changes that. The check against the real tools is a separate developer script that calls the code directly with a temporary home, and refuses to start if anything is listening on Ollama's port.
- Commands are fixed word for word, like Docker's, and run from the home folder with a minimal environment.
- Python standard library only. No new permission prompts.
- The scan doesn't wait more than 4 seconds for Ollama, all questions together. Conda's dry run happens alongside other work.

## Non-goals

- Starting Ollama, or unloading a model for the user.
- Removing Ollama or LM Studio themselves, their chats or settings.
- Custom locations set through `OLLAMA_MODELS`, `CARGO_HOME`, `GOPATH`, `BUN_INSTALL` or `CONDA_PKGS_DIRS`. The app can't see shell variables.
- Conda environments, Rust toolchains (`~/.rustup`), programs installed with Cargo, Go or Bun.
- Other model apps (Jan, GPT4All, Msty and so on).

## Anti-goals (failure even if it works)

- A model the user kept stops working.
- A size that promises more than is freed, without "up to".
- An LM Studio model is deleted for good.
- A login, installed program or environment is removed.
- A model is removed from an Ollama on another computer or in another folder than the one shown.

## Approaches

- **Ollama.** **Its local API (chosen).** It is the same delete as `ollama rm`, which I had proposed, but it doesn't need to find the `ollama` program and can't launch the app by accident. Deleting the files ourselves would work with Ollama closed, but one mistake with shared files breaks another model.
- **LM Studio.** **The Trash (chosen),** because the user may have added models by hand. Deleting for good would free space at once.
- **Go and conda** use their own commands because a plain delete fails (Go) or would remove packages still in use (conda). **Cargo, Bun and Yarn** are plain folders, so no command is needed.

## Decided

- Everything in one version, and the approaches above (the user, 2026-12-25).
- After the builder check, also my calls: how Ollama's folder is confirmed, what counts as changed, holding back when something can't be read, Bun's `links` rule, conda staying out of `--yes`, and the developer script.
- My calls: the groups, what `--yes` includes, the wording, and holding models back while they are in use.

## Left to the builder

- Where the code goes. Ollama and LM Studio probably need a module of their own next to `devclean_models.py`; Go and conda fit `devclean_tools.py`.
- Item keys, and the list of usual conda locations.
- How the page explains shared files when both models are ticked.

## Checks that prove it's done

- Both test suites pass, with tests for: shared files (one, both, three models), both manifest layouts, a hidden name, an unreadable manifest, Ollama off, busy, listing other models, listing the same models with other dates, a listener that isn't Ollama, answering slowly or with nonsense, a loaded model, each command word for word, a Go cache that `rm` can't delete, every folder that must stay, and the Trash helper's new rule with symlinks, wrong depths and other owners.
- A run of the real code against the real Ollama, Go, Cargo, conda, Yarn and Bun in a throwaway home, through the developer script.
- Screenshots of the new rows, including held-back ones, with a fake Ollama.
- **Can't be checked here:** a real LM Studio with real models. The pull request says so.
