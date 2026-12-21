# Labyrinth Cleaner

This app deletes people's files. The worst bug is one that deletes something the user didn't pick, or that the protection rules in the README should have kept.

## Tests

```sh
python3 -m unittest discover -s tests   # over a minute; needs node, or the page's script tests skip
swift test --package-path app
```

## Things the code doesn't tell you

- Try changes only against a fake home (`--home`, or `--fixture-home` on a debug build), because without it a scan reads the real home and a clean deletes from it. Release builds ignore `--fixture-home`, so don't launch one to test. The `verify` skill has the steps.
- The user runs the release build and the publish step, because they need the unlocked keychain and a published version reaches every installed copy through Sparkle. The `release` skill has the steps.
- Changes reach `main` through a pull request, so CI runs on them first.
- The app is called Labyrinth Cleaner everywhere the user can see. `devclean` is only the name of the command and the source files.

## Working together

- Before a long or unattended run, agree on what done means and which checks prove it. If a check looks wrong or something is out of reach, stop and say so instead of working around it.
- Report back with the test output, and with screenshots for anything visible.
- After a merge, offer to remove the branch and its worktree, since they pile up otherwise.
