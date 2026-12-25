"""Cargo, Bun, Yarn, Go and conda caches. Never runs a real tool: fake runners only."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import devclean_core as core  # noqa: E402
import devclean_pkgcaches as pkg  # noqa: E402
from test_devclean import cfg_for  # noqa: E402

GO = "/fake/bin/go"


def write(path, text="x" * 4096):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    return path


class Runner:
    """Answers conda's read-only commands from `dry` and `config`; records every call."""

    def __init__(self):
        self.calls, self.dry, self.config, self.fail, self.on_run = [], {}, {}, {}, None

    def __call__(self, argv, **kw):
        self.calls.append((list(argv), kw))
        if self.on_run:
            self.on_run(argv)
        if "--dry-run" in argv:
            out = self.dry.get(argv[0], self.answer({}))
        elif "config" in argv:
            out = json.dumps(self.config.get(argv[0], {"allow_softlinks": False, "always_softlink": False}))
        else:
            out = ""
        if isinstance(out, Exception):
            raise out
        return subprocess.CompletedProcess(argv, self.fail.get(argv[0], 0), out, "boom" if argv[0] in self.fail else "")

    @staticmethod
    def answer(sizes, warnings=()):
        """conda's JSON: {package folder: bytes} for packages, nothing for tarballs."""
        return json.dumps({"success": True, "packages": {
            "pkgs_dirs": {d: ["p-1"] for d in sizes}, "total_size": sum(sizes.values()),
            "pkg_sizes": {d: {"p-1": n} for d, n in sizes.items()}, "warnings": list(warnings)},
            "tarballs": {"pkgs_dirs": {}, "total_size": 0, "pkg_sizes": {}, "warnings": []}})


class PkgCase(unittest.TestCase):
    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp(prefix="devclean-pkg-"))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.home = os.path.join(self.base, "home")
        os.makedirs(self.home)
        self.cfg = cfg_for(self.home)
        self.run = Runner()
        self.condas = []

    def P(self, rel):
        return os.path.join(self.home, rel)

    def env(self, **kw):
        kw.setdefault("tool_runner", self.run)
        kw.setdefault("find_tool", lambda n: GO if n == "go" else None)
        kw.setdefault("find_conda", lambda: list(self.condas))
        return core.Env.fake(**kw)

    def scan(self, env=None):
        res = core.scan(self.cfg, core.NoSimctl(), xcode_check=lambda: False, env=env or self.env())
        return {i.key: i for i in res.items}

    def execute(self, it, env=None):
        return core.execute_item(it, self.cfg, env=env or self.env())

    def conda(self, name="miniconda3", size=104_000_000, dirs=None):
        base = self.P(name)
        write(os.path.join(base, "bin", "conda"))
        os.chmod(os.path.join(base, "bin", "conda"), 0o755)
        os.makedirs(os.path.join(base, "pkgs"), exist_ok=True)
        self.condas.append(base)
        self.run.dry[os.path.join(base, "bin", "conda")] = Runner.answer(
            dirs if dirs is not None else {os.path.join(base, "pkgs"): size})
        return base


class FolderTests(PkgCase):
    def test_bun(self):
        write(self.P(".bun/install/cache/a.npm"))
        write(self.P(".bun/install/global/package.json"))
        it = self.scan()["bun-cache"]
        self.assertEqual((it.tier, it.kind, it.preselect, it.path, it.warning, it.cost_tag),
                         (core.SAFE, "path", True, self.P(".bun/install/cache"), "", "NO COST"))
        self.assertTrue(it.meta["upper_bound"])
        self.assertEqual(self.execute(it), (True, "ok"))
        self.assertFalse(os.path.exists(self.P(".bun/install/cache")))
        self.assertTrue(os.path.exists(self.P(".bun/install/global/package.json")))

    def test_bun_links(self):
        write(self.P(".bun/install/cache/a.npm"))
        os.makedirs(self.P(".bun/install/cache/links"))
        before = self.scan()["bun-cache"]
        self.assertEqual(before.tier, core.SAFE)              # an empty links folder is nothing
        write(self.P(".bun/install/cache/links/x"))
        it = self.scan()["bun-cache"]
        self.assertEqual((it.tier, it.preselect, it.warning), (core.CAUTION, False, pkg.BUN_LINKS_WARNING))
        self.assertEqual(self.execute(before), (False, "REFUSED: " + core.SITUATION_CHANGED))
        self.assertTrue(os.path.exists(self.P(".bun/install/cache/a.npm")))

    def test_cargo(self):
        for d in ("registry/cache/i", "registry/src/i", "registry/index/i", "git/db/r", "bin"):
            write(self.P(f".cargo/{d}/f"))
        write(self.P(".cargo/credentials.toml"))
        it = self.scan()["cargo-cache"]
        want = [self.P(".cargo/" + d) for d in ("registry/cache", "registry/src", "git/db")]
        self.assertEqual((it.tier, it.kind, it.preselect, it.argv),
                         (core.CAUTION, "paths", False, ["rm", "-rf", "--", *want]))
        self.assertEqual(it.size, 3 * 4096)
        self.assertEqual(self.execute(it), (True, "ok"))
        self.assertEqual([os.path.exists(p) for p in want], [False] * 3)
        for keep in ("registry/index/i/f", "bin/f", "credentials.toml"):
            self.assertTrue(os.path.exists(self.P(".cargo/" + keep)), keep)

    def test_yarn(self):
        write(self.P(".yarn/berry/cache/a.zip"))
        write(self.P(".yarn/berry/index/a"))
        it = self.scan()["yarn-cache"]
        self.assertEqual((it.tier, it.kind, it.preselect, it.path, it.warning),
                         (core.CAUTION, "path", False, self.P(".yarn/berry/cache"), pkg.YARN_WARNING))
        self.assertEqual(self.execute(it), (True, "ok"))
        self.assertTrue(os.path.exists(self.P(".yarn/berry/index/a")))

    def test_what_must_stay_is_refused(self):
        for rel in (".cargo/bin", ".cargo/registry/index", ".cargo/git", ".bun/install/global", ".bun/bin",
                    ".yarn/berry/index", ".yarn/berry/cache/sub", "go/bin", "go/pkg/mod", "go/pkg/sumdb",
                    "miniconda3/pkgs", "miniconda3/envs/a"):
            os.makedirs(self.P(rel), exist_ok=True)
        write(self.P(".cargo/credentials.toml"))
        for rel in (".cargo", ".cargo/bin", ".cargo/registry", ".cargo/registry/index", ".cargo/git",
                    ".cargo/credentials.toml", ".bun", ".bun/install", ".bun/install/global", ".bun/bin",
                    ".yarn", ".yarn/berry", ".yarn/berry/index", ".yarn/berry/cache/sub", "go", "go/bin",
                    "go/pkg", "go/pkg/mod", "go/pkg/sumdb", "miniconda3", "miniconda3/pkgs", "miniconda3/envs/a"):
            with self.subTest(rel), self.assertRaises(core.UnsafeTarget):
                core.validate_path(self.P(rel), self.cfg)

    def test_nothing_through_a_symlink(self):
        for top, inner, key in ((".bun", "install/cache", "bun-cache"), (".cargo", "registry/cache", "cargo-cache"),
                                (".yarn", "berry/cache", "yarn-cache"), ("go", "pkg/mod", "gomod-cache")):
            real = os.path.join(self.base, "disk2", top.strip("."))
            write(os.path.join(real, inner, "f"))
            os.symlink(real, self.P(top))
            self.assertNotIn(key, self.scan())
            os.unlink(self.P(top))
            # and one level further down
            first, rest = inner.split("/")
            os.makedirs(self.P(top))
            os.symlink(os.path.join(real, first), self.P(f"{top}/{first}"))
            self.assertNotIn(key, self.scan())
            shutil.rmtree(self.P(top))

    def test_empty_and_missing_folders(self):
        self.assertFalse({"bun-cache", "cargo-cache", "yarn-cache", "gomod-cache"} & set(self.scan()))
        os.makedirs(self.P(".bun/install/cache"))
        self.assertNotIn("bun-cache", self.scan())

    def test_named_app_caches(self):
        write(self.P("Library/Caches/go-build/a"))
        write(self.P("Library/Caches/Yarn/v6/a"))
        d = self.scan()
        for key, label in (("appcache:go-build", "Go build cache"), ("appcache:Yarn", "Yarn 1 cache")):
            self.assertEqual((d[key].label, d[key].tier, d[key].warning, d[key].preselect),
                             (label, core.SAFE, "", False))

    def test_yes_cleans_only_bun(self):
        for rel in (".bun/install/cache/a", ".cargo/registry/cache/a", ".yarn/berry/cache/a", "go/pkg/mod/a"):
            write(self.P(rel))
        self.conda()
        picked = {k for k, i in self.scan().items() if i.preselect}
        self.assertEqual(picked, {"bun-cache"})


class GoTests(PkgCase):
    def setUp(self):
        super().setUp()
        write(self.P("go/pkg/mod/rsc.io/a.go"))
        write(self.P("go/bin/tool"))

    def clean(self, argv):
        if argv[1:] == ["clean", "-modcache"]:
            shutil.rmtree(self.P("go/pkg/mod"))

    def test_row_and_command(self):
        it = self.scan()["gomod-cache"]
        self.assertEqual((it.tier, it.kind, it.preselect, it.path, it.argv),
                         (core.CAUTION, "pkgtool", False, self.P("go/pkg/mod"), [GO, "clean", "-modcache"]))
        self.assertEqual(it.size, 4096)
        self.run.on_run = self.clean
        self.assertEqual(self.execute(it), (True, "ok"))
        ((argv, kw),) = self.run.calls
        self.assertEqual(argv, [GO, "clean", "-modcache"])
        self.assertEqual(kw["cwd"], self.home)
        self.assertEqual(kw["env"], {"HOME": self.home, "PATH": "/fake/bin:/usr/bin:/bin", "GOENV": "off",
                                     "GOTOOLCHAIN": "local", "GOMODCACHE": self.P("go/pkg/mod")})
        self.assertTrue(os.path.exists(self.P("go/bin/tool")))

    def test_still_there_is_a_failure(self):
        ok, msg = self.execute(self.scan()["gomod-cache"])
        self.assertFalse(ok)
        self.assertIn("go clean -modcache", msg)

    def test_go_missing(self):
        it = self.scan(self.env(find_tool=lambda n: None))["gomod-cache"]
        self.assertEqual((it.tier, it.note), (core.PROTECTED, "Couldn't find `go`. Run `go clean -modcache` in Terminal."))

    def test_forged_command_refused(self):
        it = self.scan()["gomod-cache"]
        it.argv = [GO, "clean", "-cache"]
        self.assertEqual(self.execute(it), (False, "REFUSED: " + core.SITUATION_CHANGED))
        self.assertEqual(self.run.calls, [])

    def test_timeout_and_error(self):
        it = self.scan()["gomod-cache"]
        def slow(argv):
            raise subprocess.TimeoutExpired(argv, 1)
        self.run.on_run = slow
        self.assertFalse(self.execute(it)[0])
        self.run.on_run, self.run.fail = None, {GO: 1}
        self.assertIn("boom", self.execute(it)[1])

    def test_fixture_mode_never_runs_go(self):
        it = self.scan()["gomod-cache"]
        ok, msg = core.execute_item(it, self.cfg, runner=core.fixture_runner, env=self.env())
        self.assertEqual((ok, self.run.calls), (False, []))
        self.assertIn("fixture mode", msg)


class CondaTests(PkgCase):
    def row(self, base, env=None):
        return self.scan(env)["conda:" + base]

    def test_row_and_command(self):
        base = self.conda()
        it = self.row(base)
        binary = os.path.join(base, "bin", "conda")
        self.assertEqual((it.tier, it.kind, it.preselect, it.path, it.size, it.argv),
                         (core.SAFE, "pkgtool", False, None, 104_000_000,
                          [binary, "clean", "--packages", "--tarballs", "-y"]))
        self.run.calls.clear()
        self.assertEqual(self.execute(it), (True, "ok"))
        self.assertEqual([a[1:] for a, _ in self.run.calls],
                         [pkg.CONDA_CONFIG, pkg.CONDA_DRY_RUN, pkg.CONDA_CLEAN])
        self.assertEqual({a[0] for a, _ in self.run.calls}, {binary})

    def test_nothing_to_clean(self):
        base = self.conda(dirs={})
        self.assertNotIn("conda:" + base, self.scan())

    def test_held_back(self):
        base = self.conda()
        binary = os.path.join(base, "bin", "conda")
        good = self.run.dry[binary]
        cases = {"failed": OSError("x"), "slow": subprocess.TimeoutExpired("conda", 20), "nonsense": "{",
                 "no size": json.dumps({"packages": {}, "tarballs": {}}),
                 "elsewhere": Runner.answer({"/opt/shared/pkgs": 5_000}),
                 "envs": Runner.answer({os.path.join(base, "envs"): 5_000})}
        for name, dry in cases.items():
            with self.subTest(name):
                self.run.dry[binary] = dry
                it = self.row(base)
                self.assertEqual((it.tier, it.kind, it.argv, it.size), (core.PROTECTED, "info", None, None))
                self.assertTrue(it.note)
        self.run.dry[binary] = good
        for cfg in ({"allow_softlinks": True, "always_softlink": False},
                    {"allow_softlinks": False, "always_softlink": True}, {}):
            self.run.config[binary] = cfg
            self.assertEqual(self.row(base).tier, core.PROTECTED, cfg)

    def test_changed_before_the_clean(self):
        base = self.conda()
        it = self.row(base)
        self.run.dry[os.path.join(base, "bin", "conda")] = Runner.answer({"/opt/shared/pkgs": 5_000})
        self.run.calls.clear()
        self.assertFalse(self.execute(it)[0])
        self.assertNotIn(pkg.CONDA_CLEAN, [a[1:] for a, _ in self.run.calls])

    def test_shared_folder_counted_once(self):
        shared = self.P(".conda/pkgs")
        os.makedirs(shared)
        a = self.conda("miniconda3", dirs={self.P("miniconda3/pkgs"): 100, shared: 50})
        b = self.conda("miniforge3", dirs={self.P("miniforge3/pkgs"): 10, shared: 50})
        d = self.scan()
        self.assertEqual((d["conda:" + a].size, d["conda:" + b].size), (150, 10))
        # Cleaning the first takes the shared part too: the second is still fine.
        self.run.dry[os.path.join(b, "bin", "conda")] = Runner.answer({self.P("miniforge3/pkgs"): 10})
        self.assertEqual(self.execute(d["conda:" + b]), (True, "ok"))

    def test_no_runner_no_rows(self):
        self.conda()
        self.assertFalse([k for k in self.scan(self.env(tool_runner=None)) if k.startswith("conda:")])

    def test_unmeasured(self):
        base = self.conda()
        self.run.dry[os.path.join(base, "bin", "conda")] = OSError("x")
        res = core.scan(self.cfg, core.NoSimctl(), xcode_check=lambda: False, env=self.env())
        self.assertIn("conda:" + base, res.unmeasured)


if __name__ == "__main__":
    unittest.main()
