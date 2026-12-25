#!/usr/bin/env python3
"""Developer check: the real scan and delete code against the real tools, in a throwaway home.

    python3 scripts/check_real_tools.py LAB

LAB is a folder you made for this, never your home. It holds the tools, downloaded by hand:

    LAB/ollama/ollama            LAB/go/go/bin/go           LAB/home/miniforge3/bin/conda
    LAB/home/.cargo/bin/cargo    LAB/bin/bun                LAB/yarn/yarn.js (Yarn 4)

A missing tool is skipped and named. Small models and packages are downloaded into LAB/home, so
this needs the network. It uses Ollama's own port, so it refuses to start when anything listens
there: your own Ollama must never be the one it talks to. Fixture runs can't do this check, on
purpose: they never contact Ollama or run a tool.
"""

import os
import shutil
import socket
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import devclean_core as core  # noqa: E402
import devclean_modelapps as modelapps  # noqa: E402
import devclean_pkgcaches as pkgcaches  # noqa: E402

FAILED = []
MODEL, COPY = "smollm:135m", "labcopy:v1"


def check(what: str, ok: bool, detail="") -> None:
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  ({detail})" if detail != "" else ""))
    if not ok:
        FAILED.append(what)


class Lab:
    def __init__(self, lab: str):
        self.lab, self.home = lab, os.path.join(lab, "home")
        # The real program: a version manager's shim doesn't work with another HOME.
        node = shutil.which("node") and subprocess.run(["node", "-p", "process.execPath"], capture_output=True,
                                                       text=True).stdout.strip()
        self.path = os.pathsep.join([os.path.join(lab, "bin"), os.path.join(lab, "go/go/bin"), self.P(".cargo/bin"),
                                     *([os.path.dirname(node)] if node else []), "/usr/bin", "/bin"])
        self.cfg = core.Config(home=self.home, project_roots=(), app_roots=(), tmp_root=os.path.join(lab, "no-tmp"))
        go = os.path.join(lab, "go/go/bin/go")
        self.env = core.Env.fake(tool_runner=subprocess.run, ollama=modelapps.OllamaClient(),
                                 find_tool=lambda n: go if n == "go" and os.path.isfile(go) else None,
                                 find_conda=lambda: [b for b in pkgcaches.find_conda(self.home)
                                                     if core.is_within(b, self.home)])

    def P(self, rel):
        return os.path.join(self.home, rel)

    def sh(self, *argv, cwd=None, ok=True):
        r = subprocess.run(argv, cwd=cwd or self.lab, capture_output=True, text=True,
                           env={"HOME": self.home, "PATH": self.path, "TMPDIR": self.lab, "LANG": "en_US.UTF-8"})
        if ok and r.returncode != 0:
            raise RuntimeError(f"{' '.join(argv)}: {r.stderr or r.stdout}")
        return r

    def project(self, name, **files):
        d = os.path.join(self.lab, "projects", name)
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)
        for f, text in files.items():
            with open(os.path.join(d, f.replace("__", ".")), "w") as fh:
                fh.write(text)
        return d

    def rows(self):
        res = core.scan(self.cfg, core.NoSimctl(), xcode_check=lambda: False, env=self.env)
        self.ollama_bytes = res.ollama_bytes
        return {i.key: i for i in res.items}

    def remove(self, key, folder=None, exact=True):
        """Scan, remove one row, and compare what it promised with what the folder lost."""
        it = self.rows().get(key)
        check(f"{key} is offered", it is not None and it.offerable, it.note if it else "no row")
        if it is None or not it.offerable:
            return None
        before = core.du_bytes(folder) if folder else 0
        ok, msg = core.execute_item(it, self.cfg, env=self.env)
        check(f"{key} is removed", ok, msg)
        if folder:
            freed = before - (core.du_bytes(folder) or 0 if os.path.exists(folder) else 0)
            # conda counts file sizes, the disk whole blocks: it frees a bit more than it says.
            slack = 2_000_000 + it.size * (0.15 if key.startswith("conda:") and freed > it.size else 0.03)
            check(f"{key} freed what it said", not exact or abs(freed - it.size) <= slack,
                  f"said {core.human(it.size)}, freed {core.human(freed)}")
        return it


def ollama(lab: Lab) -> None:
    binary, store = os.path.join(lab.lab, "ollama/ollama"), lab.P(".ollama/models")
    shutil.rmtree(lab.P(".ollama"), ignore_errors=True)
    env = {"HOME": lab.home, "PATH": "/usr/bin:/bin", "TMPDIR": lab.lab}

    def serve(**extra):
        p = subprocess.Popen([binary, "serve"], env={**env, **extra}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            if lab.sh(binary, "list", ok=False).returncode == 0:
                break
            time.sleep(0.1)
        return p
    server = serve()
    try:
        lab.sh(binary, "pull", MODEL)
        lab.sh(binary, "cp", MODEL, COPY)
        rows = lab.rows()
        a, b = rows.get("ollama:" + MODEL), rows.get("ollama:" + COPY)
        check("both names are offered", bool(a and b and a.offerable and b.offerable), [i.note for i in (a, b) if i])
        if not (a and b):
            return
        check("a shared model promises almost nothing", a.size < 1_000_000, core.human(a.size))
        check("the store counts each file once", abs(lab.ollama_bytes - core.du_bytes(store)) < 1_000_000,
              core.human(lab.ollama_bytes))
        lab.sh(binary, "run", MODEL, "hi")
        held = lab.rows()["ollama:" + MODEL]
        check("a loaded model is held back", not held.offerable, held.note)
        check("and refused at the delete", not core.execute_item(a, lab.cfg, env=lab.env)[0])
        lab.sh(binary, "stop", MODEL)
        for _ in range(50):
            if not lab.env.ollama.loaded():
                break
            time.sleep(0.1)
        lab.remove("ollama:" + MODEL, store)
        out = lab.sh(binary, "run", COPY, "hi", ok=False)
        check("the copy still works", out.returncode == 0, out.stderr[-100:])
        lab.sh(binary, "stop", COPY)
        time.sleep(1)
        lab.remove("ollama:" + COPY, store)
        lab.sh(binary, "pull", MODEL)
        it = lab.rows()["ollama:" + MODEL]
    finally:
        server.terminate()
        server.wait(20)
    closed = lab.rows()["ollama:" + MODEL]
    # A copy that keeps every date, and Ollama switched to it: the old folder is a leftover.
    other = os.path.join(lab.lab, "moved-models")
    shutil.rmtree(other, ignore_errors=True)
    lab.sh("cp", "-Rp", store, other)
    server = serve(OLLAMA_MODELS=other)
    try:
        moved = lab.rows()["ollama:" + MODEL]
        check("held back when Ollama uses a copy elsewhere", moved.note == modelapps.OLLAMA_ELSEWHERE, moved.note)
        check("and refused at the delete", not core.execute_item(it, lab.cfg, env=lab.env)[0])
        check("and as the very last step", not modelapps.run_ollama(it, lab.cfg, lab.env)[0])
        check("the copy still has the model", MODEL in lab.sh(binary, "list").stdout)
    finally:
        server.terminate()
        server.wait(20)
    check("held back when Ollama is closed", closed.note == modelapps.OLLAMA_CLOSED, closed.note)
    check("and refused at the delete", not core.execute_item(it, lab.cfg, env=lab.env)[0])


def go(lab: Lab) -> None:
    d = lab.project("go", go__mod="module x\n", main__go='package main\nimport "rsc.io/quote"\nfunc main(){println(quote.Hello())}\n')
    lab.sh("go", "mod", "tidy", cwd=d)
    os.makedirs(lab.P("go/bin"), exist_ok=True)
    open(lab.P("go/bin/keep"), "w").close()
    lab.remove("gomod-cache", lab.P("go/pkg/mod"))
    check("installed programs stay", os.path.exists(lab.P("go/bin/keep")))
    check("the project builds again", lab.sh("go", "build", "./...", cwd=d, ok=False).returncode == 0)


def cargo(lab: Lab) -> None:
    d = lab.project("cargo")
    lab.sh("cargo", "init", "--name", "x", cwd=d)
    lab.sh("cargo", "add", "itoa", cwd=d)
    lab.sh("cargo", "fetch", cwd=d)
    lab.remove("cargo-cache", lab.P(".cargo"))
    check("cargo and its programs stay", lab.sh("cargo", "--version", ok=False).returncode == 0)
    check("libraries download again", lab.sh("cargo", "fetch", cwd=d, ok=False).returncode == 0)


def bun(lab: Lab) -> None:
    d = lab.project("bun", package__json='{"name":"x"}')
    lab.sh("bun", "add", "is-odd", cwd=d)
    lab.remove("bun-cache", lab.P(".bun/install/cache"), exact=False)
    r = lab.sh("bun", "-e", 'console.log(require("is-odd")(3))', cwd=d, ok=False)
    check("the project still works", r.stdout.strip() == "true", r.stderr[-100:])


def yarn(lab: Lab) -> None:
    y = os.path.join(lab.lab, "yarn/yarn.js")
    d = lab.project("yarn", package__json='{"name":"x"}', yarn__lock="")
    use = ("node", y, "node", "-e", 'console.log(require("is-odd")(3))')
    lab.sh("node", y, "add", "is-odd", cwd=d)
    lab.remove("yarn-cache", lab.P(".yarn/berry/cache"))
    check("a Plug'n'Play project stops, as the warning says", lab.sh(*use, cwd=d, ok=False).returncode != 0)
    lab.sh("node", y, "install", cwd=d)
    check("and works after yarn install", lab.sh(*use, cwd=d, ok=False).stdout.strip() == "true")


def conda(lab: Lab) -> None:
    base = lab.P("miniforge3")
    c = os.path.join(base, "bin/conda")
    for args in (("create", "-y", "-q", "-n", "keep", "python=3.12"), ("create", "-y", "-q", "-n", "gone", "python=3.11"),
                 ("remove", "-y", "-q", "-n", "gone", "--all")):
        lab.sh(c, *args)
    lab.remove("conda:" + base, os.path.join(base, "pkgs"))
    check("nothing is left to clean", "conda:" + base not in lab.rows())
    r = lab.sh(os.path.join(base, "envs/keep/bin/python"), "-c", "import ssl; print('ok')", ok=False)
    check("an environment still works", r.stdout.strip() == "ok", r.stderr[-100:])


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    lab = os.path.realpath(sys.argv[1])
    home = os.path.join(lab, "home")
    if not os.path.isdir(home) or core.is_real_home(home) or core.is_real_home(lab):
        print(f"check_real_tools: {lab} is not a lab folder with a home in it", file=sys.stderr)
        return 2
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", modelapps.OllamaClient.PORT)) == 0:
            print("check_real_tools: something already listens on Ollama's port. Quit it first.", file=sys.stderr)
            return 2
    lab = Lab(lab)
    for name, tool, run in (("Ollama", "ollama/ollama", ollama), ("Go", "go/go/bin/go", go),
                            ("Cargo", "home/.cargo/bin/cargo", cargo), ("Bun", "bin/bun", bun),
                            ("Yarn", "yarn/yarn.js", yarn), ("conda", "home/miniforge3/bin/conda", conda)):
        print(name)
        if not os.path.isfile(os.path.join(lab.lab, tool)):
            print(f"  skipped: no {tool}")
            continue
        try:
            run(lab)
        except Exception as e:
            check(f"{name} ran to the end", False, e)
    print(f"\n{len(FAILED)} failed" if FAILED else "\nAll checks passed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
