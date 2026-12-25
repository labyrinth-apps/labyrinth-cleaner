# Model Apps and Caches Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** List Ollama and LM Studio models and the Cargo, Go, Yarn, Bun and Conda caches, each with the space it really frees, and remove them without breaking anything kept.

**Architecture:**
- `devclean_modelapps.py`: Ollama (store reader, local API client, delete) and LM Studio (rows for the Trash).
- `devclean_pkgcaches.py`: Cargo, Bun, Yarn (deleted folders), Go and conda (their own commands).
- Core imports both on first use and gets the usual hooks: scan, `validate_path`, `RESCANNERS`, `validate_item`, `execute_item`, cost and restore.
- The Trash helper (Swift) gets one new target.

**Tech Stack:** Python 3 standard library, `unittest`; Swift for the helper; `ui/index.html` (plain JS).

**Spec:** `docs/superpowers/specs/2026-12-25-model-apps-and-caches-design.md`. Read all of it, including "What the real tools do".

## Global Constraints

- **Test isolation:** fixture homes and fake clients only. No test opens port 11434 or runs `lsof`, `go` or `conda`.
- **Fixture mode:** `fixture_env` sets `ollama=None` and `tool_runner=None`, and `find_conda` finds nothing for a fixture home.
- **Fixed commands:** `[go, "clean", "-modcache"]` with `GOENV=off`, `GOTOOLCHAIN=local`, `GOMODCACHE=<home>/go/pkg/mod`; `[conda, "clean", "--packages", "--tarballs", "-y"]`; the read-only `[conda, "clean", "--packages", "--tarballs", "--dry-run", "--json"]` and `[conda, "config", "--show", "allow_softlinks", "always_softlink", "--json"]`.
- **Ollama:** only `127.0.0.1:11434`, through `http.client` (it ignores proxy settings). 2 seconds for reads, 60 for a delete.
- **Copy:** exactly as in the spec, in the constants of each module.
- **Commits** end with the two attribution lines used since 0.7.0. Run `verify` before a commit that changes code.
- **Full suite:** green before this work: 833 Python tests, 100 Swift tests.

## Review Focus

1. **Only an old Ollama** (just `manifests/`, no `manifests-v2/`): models are listed and match the API. Task 4.
2. **`~/.ollama`, `~/.lmstudio`, `~/go`, `~/.cargo`, `~/.yarn` or `~/.bun` is a symlink** (people move them to another disk): nothing is listed or deleted through it. Tasks 2 to 4.
3. **A model name with odd characters,** or a manifest name that tries to leave the folder: shown as text, never used as a path. Task 4.
4. **An LM Studio models folder that is also a project folder:** its files aren't listed twice. Task 3.
5. **Ollama quits between two deletes of one clean:** the second is refused with "Open Ollama first", the first stays recorded. Task 4.

---

### Task 1: Never offer `~/.cache/lm-studio` as a cache

**Files:** Modify `devclean_general.py` (`DOT_CACHE_SKIP`), `README.md`. Test: `tests/test_general.py`.

- [ ] Failing test `test_lm_studio_folder_is_never_a_cache`: a fixture `~/.cache/lm-studio/models/a/b/m.gguf`, also spelled `LM-Studio`: no `dotcache:` row, and `validate_path` raises for the folder.
- [ ] Add `"lm-studio"` to `DOT_CACHE_SKIP` (the scan and the delete check both use it). Run the suite.
- [ ] Commit on its own, so it can be released alone: `Fix: never delete ~/.cache/lm-studio as a cache`.

### Task 2: Package caches

**Files:** Create `devclean_pkgcaches.py`, `tests/test_pkgcaches.py`. Modify `devclean_core.py`, `devclean_general.py` (names for `go-build` and `Yarn`), `devclean_tools.py` (`SEARCH_DIRS["go"]`).

**Interfaces (produces):**

```python
def start_conda(env) -> Future                      # the dry runs, alongside the scan
def scan(cfg, env, conda=None, unmeasured=None) -> list
def rescan(key, cfg, env) -> list
def allowed_path(real: str, cfg) -> bool            # exactly the folders in the table
def owns(it) -> bool; def cost(it) -> tuple; def restore(it) -> str
def validate(it, fresh, env, cfg) -> None           # kind "pkgtool"
def run_item(it, env, cfg) -> tuple
# core.Env.find_conda: Callable[[], list]           # existing installation folders
```

| Key | Kind | Tier | Preselected | Path |
|---|---|---|---|---|
| `bun-cache` | `path` | SAFE, or CAUTION with a non-empty `links` | SAFE only | `.bun/install/cache`, `upper_bound` |
| `cargo-cache` | `paths` | CAUTION | no | the existing ones of `.cargo/registry/{cache,src}`, `.cargo/git/{checkouts,db}` |
| `yarn-cache` | `path` | CAUTION | no | `.yarn/berry/cache` |
| `gomod-cache` | `pkgtool` | CAUTION | no | `go/pkg/mod` |
| `conda:<folder>` | `pkgtool` | SAFE | no | none; the size is the dry run's |

- [ ] **Failing tests:** one per table row (tier, kind, preselect, path or argv, warning, cost); every folder that must stay is refused by `validate_path` (`.cargo`, `.cargo/bin`, `.cargo/registry`, `.cargo/credentials.toml`, `.bun`, `.bun/install/global`, `.yarn/berry`, `go/bin`, `go/pkg`, `go/pkg/mod`); a symlink anywhere on the way means no row; `links` appearing after the scan refuses the delete; Go's exact command and environment, and a failure when the folder is still there afterwards; Go missing shows the command; conda: size from the JSON, no row for 0, held back for a failed or slow dry run, another package folder, symlinks allowed; two installations sharing `~/.conda/pkgs` count it once; `--yes` picks only Bun.
- [ ] Implement, run the suite, commit: `Caches: Cargo, Go, Yarn, Bun and conda`.

### Task 3: LM Studio

**Files:** Create `devclean_modelapps.py`, `tests/test_modelapps.py`. Modify `devclean_core.py` (`validate_trash` and hooks), `devclean_models.py` (`_skip_dirs`), `app/Sources/LabyrinthKit/TrashCheck.swift`, `TrashCheckTests.swift`.

**Interfaces (produces):** `lmstudio_items(cfg, env)`, `validate_lmstudio(it, cfg)`, key `lmstudio:<path below home>`, kind `trash`, tier REVIEW, `meta` with `st_ino`, `tree_size`, `tree_newest`; Swift `TrashTarget.lmStudioModel`.

- [ ] **Failing Python tests:** GGUF and MLX folders in both places; folders below 10 MB and hidden ones skipped; held back while LM Studio runs or the running apps can't be listed; refused after a file was added, removed or rewritten; wrong depth, symlinks and another owner refused; not listed twice when the folder is a project folder.
- [ ] **Failing Swift tests:** accepted at `.lmstudio/models/p/m` and `.cache/lm-studio/models/p/m` and moved whole; refused one level higher or deeper, for a file, a symlink on the way, another owner, and any other folder in `.cache`.
- [ ] Implement, run both suites, commit: `Models: LM Studio, moved to the Trash`.

### Task 4: Ollama

**Files:** Modify `devclean_modelapps.py`, `devclean_core.py` (`Env.ollama`, kind `ollama`). Test: `tests/test_modelapps.py`.

**Interfaces (produces):**

```python
class OllamaClient:                                  # Env.ollama; None = never contacted
    def owner_ok(self) -> bool                       # lsof: only this user's ollama listens
    def models(self) -> dict                         # name -> (digest, microseconds)
    def loaded(self) -> set
    def delete(self, name: str) -> None              # raises on anything but 200
def read_store(cfg) -> "Store | None"                # .models, .complete, .total_bytes
def ollama_items(cfg, env, unmeasured=None) -> tuple # (items, total bytes)
def run_ollama(it, cfg, env) -> tuple
# ScanResult.ollama_bytes: int = 0
```

- Key `ollama:<name>`, kind `ollama`, tier CAUTION, `argv = ["ollama", "rm", name]` for display only: the API does it.
- Names: `registry.ollama.ai` and `ollama.com` drop the host, `library` drops the namespace, as Ollama shows them.
- A name in both manifest folders is one user of its files. The digest and date come from `manifests-v2` when it is there.
- A model with several builds counts as a user of all its files, is shown but not offered, and needs only its name to match the API.

- [ ] **Failing tests:** old and new layout; sizes for one, two and three models sharing files; a hidden name keeps its files counted; a broken, too large, unknown or outward-pointing manifest holds everything back; Ollama off, slow, nonsense, wrong owner, another date, another digest, a model missing here; a loaded model; deleting two sharing models in one clean; a digest that changed refuses; success only when the name is gone; Ollama quitting midway; fixture mode never calls the client; `owner_ok` on real `lsof` output samples (ollama, ssh, docker, two listeners, none).
- [ ] Implement, run the suite, commit: `Models: Ollama, removed through its local API`.

### Task 5: Page, map, growth, demo

**Files:** Modify `devclean_report.py`, `devclean_growth.py`, `ui/index.html`, `devclean_ui.py` (`--fake-ollama`), `scripts/demo_home.py` (`--models`). Tests: `test_report.py`, `test_growth.py`, `test_page_history.py`.

- [ ] **Failing tests:** the map's "AI models" counts each stored file once; growth compares "Ollama models" as one total and never a single row; a row sharing 20 MB or more isn't folded; `--fake-ollama` needs `--home` and never deletes.
- [ ] Implement. Check with `verify` on a `--models` home, with screenshots of offered and held-back rows. Commit: `Page: model app rows, map and growth`.

### Task 6: The real tools, README, version

**Files:** Create `scripts/check_real_tools.py`. Modify `README.md`, `VERSION`, the `verify` skill.

- [ ] `check_real_tools.py LAB`: refuses to start if anything listens on 11434; starts its own Ollama on LAB's home; runs the real scan and delete code there for Ollama (two models sharing files), Go, Cargo, conda, Yarn and Bun; checks what went, what stayed and that sizes match what was freed.
- [ ] README: what it can clean, tiers, protection rules, layout. `VERSION` 0.8.0.
- [ ] Both suites, the script, a debug build. Commit, whole-branch review, fixes, pull request.
