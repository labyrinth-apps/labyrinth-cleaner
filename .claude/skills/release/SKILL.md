---
name: release
description: Prepares and checks a Labyrinth Cleaner release, covering the version bump, the build and publish commands for the user to run, checking the published files, and cleanup. Use when asked to release, publish or ship a new version, build the signed installer or DMG, or when build_app.sh reports a notary or publishing error.
---

# Release a version

The user runs the build and publish commands in their own terminal: they need the unlocked keychain, and publishing updates every installed copy. A deny rule stops Claude from publishing. The README's "Build and release" section explains the options and the one-time setup.

## 1. Prepare

1. Pick the version with the user: minor for new features, patch for fixes. Minor and patch stay below 100.
2. Set `VERSION` on a branch, with README changes if needed, and open a pull request.
3. After it is merged and CI passed on `main`, confirm the local `main` is clean and matches `origin/main`. The release tag points at the built commit only if that commit is on GitHub.

## 2. Hand over the commands

Give the user these, with the real version filled in:

```sh
git switch main && git pull
scripts/build_app.sh
```

```sh
LABYRINTH_SKIP_BUILD=1 scripts/build_app.sh --publish vX.Y.Z
```

The Mac has to stay unlocked while the first one notarizes. Suggest opening the DMG and trying the app before the second.

## 3. Check what was published

```sh
gh release view vX.Y.Z --json tagName,targetCommitish,isDraft,assets --jq '{tagName,targetCommitish,isDraft,assets:[.assets[].name]}'
curl -fsSL https://github.com/labyrinth-apps/labyrinth-cleaner/releases/latest/download/appcast.xml
```

Expect three files (the DMG, its `.sha256` and `appcast.xml`), the built commit as the target, and the new version in the appcast. Installed copies read that appcast.

## 4. Clean up

List merged branches, local and on GitHub, and leftover worktrees. Remove them once the user agrees.

## Problems

- **"no notary profile 'labyrinth-notary'"** also appears when the profile exists but Apple rejects its password (HTTP 401). See Apple's real error first:

  ```sh
  xcrun notarytool history --keychain-profile labyrinth-notary
  ```

  For a 401, the user creates a new app-specific password at account.apple.com and stores it again with the `store-credentials` command in the README.
- **"HEAD is not on the remote"** means the tag would land on another commit. Push or pull first, then publish.
