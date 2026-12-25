"""devclean ui: a local web page to scan, see where space goes, and clean.

    devclean ui              start the server on 127.0.0.1 and open the page
    devclean ui --no-open    print the URL only

Security model (see docs/superpowers/specs/2026-11-11-devclean-ui-design.md):
- binds to 127.0.0.1 on a random port; a random token in the URL is required
  as the X-Devclean-Token header on every /api/* call;
- the Host header must be 127.0.0.1:<port> or localhost:<port> (DNS rebinding);
- a POST with a foreign (or "null") Origin is refused, and POSTs must be JSON;
- the API takes only item keys from the server's own latest scan, never paths,
  and every delete goes through devclean_core.execute_item(), which re-runs the
  safety gate right before deleting;
- the one path the API takes is a project folder to remember in the settings
  (core.add_project_folder validates it); it is only ever scanned, never deleted.
"""

from __future__ import annotations

import argparse
import dataclasses
import hmac
import http.client
import fcntl
import json
import os
import secrets
import shutil
import signal
import socketserver
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

import devclean_brew  # noqa: E402
import devclean_core as core  # noqa: E402
import devclean_growth as growth  # noqa: E402
import devclean_history as hist  # noqa: E402
import devclean_modelapps as modelapps  # noqa: E402
import devclean_report as report  # noqa: E402

INDEX_HTML = os.path.join(os.path.dirname(os.path.realpath(__file__)), "ui", "index.html")
MAX_BODY = 64 * 1024
SETTLE_WITHIN = 300     # seconds after a clean in which a scan can still say what it freed
CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
       "connect-src 'self'; img-src data:")


def url_file(cfg: core.Config) -> str:
    return cfg.p(".cache/devclean/ui.url")


class _LocalHTTPServer(ThreadingHTTPServer):
    def server_bind(self):
        """Bind without HTTPServer's reverse DNS lookup of 127.0.0.1: nothing uses the name, and
        with slow or broken DNS it holds the start back for up to 30 seconds."""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class UIServer:
    def __init__(self, cfg: core.Config, sim: "core.SimctlProvider | None", *, fixture: bool,
                 xcode_check=core.xcode_running, runner=None, idle_timeout: "float | None" = 3600,
                 port: int = 0, measure=core.du_bytes, options: dict = None,
                 fixed_roots: bool = False, docker=None, brew=None, ollama=None, app_mode: bool = False,
                 track_scans: bool = True):
        self.cfg, self.sim, self.fixture = cfg, sim, fixture
        self.xcode_check, self.measure = xcode_check, measure
        # Project folders given with --projects: the settings can't change them.
        self.fixed_roots = fixed_roots
        # The gate re-checks "Xcode is running" with the same check the scan used.
        self.env = core.fixture_env(cfg, xcode_check, fixture)
        if docker is not None:
            # Only `devclean ui --home ... --fake-docker FILE` passes one (see fake_docker).
            self.env = dataclasses.replace(self.env, docker=docker)
        if brew is not None:
            # Only `devclean ui --home ... --fake-brew DIR` passes one (see fake_brew).
            self.env = dataclasses.replace(self.env, brew=brew)
        if ollama is not None:
            # Only `devclean ui --home ... --fake-ollama NAMES` passes one (see FakeOllama).
            self.env = dataclasses.replace(self.env, ollama=ollama)
        # Fixture data can carry real runtime UUIDs: never run xcrun in fixture mode.
        self.runner = runner or (core.fixture_runner if fixture else subprocess.run)
        # None: never exit for being idle (the app owns the server and stops it itself).
        self.idle_timeout = idle_timeout
        # Started by the Mac app: shows the first-run welcome. Never true for `devclean ui`.
        self.app_mode = app_mode
        # False when the options make this scan look at other things than the usual one: it is
        # neither saved nor compared. Cleans are recorded either way.
        self.track_scans = track_scans
        self.history = hist.History(cfg.home)
        self._unsettled = None       # (clean id or None, free_before, end time) until the next scan
        # What this server was started with; a second `devclean ui` reuses it only on a match.
        self.options = dict(options or {}, fixture=fixture)
        self.token = secrets.token_urlsafe(32)
        self.httpd = _LocalHTTPServer(("127.0.0.1", port), Handler)
        self.httpd.daemon_threads = True
        self.httpd.app = self
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/?t={self.token}"
        self.allowed_hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        self.allowed_origins = {f"http://{h}" for h in self.allowed_hosts}
        self.last_request = time.time()
        self._lock = threading.Lock()
        self._scan_inflight = None
        self._latest = None          # (scan_id, {key: Item}, cfg)
        self._settings_gen = 0       # bumped by a settings change; older scans can't be cleaned
        self._jobs = {}
        self._job_running = False
        self._job_thread = None
        self._cancel = threading.Event()
        self._serving = False
        self._closed = False

    # -------------------------------------------------------------- lifecycle

    def touch(self):
        self.last_request = time.time()

    def start(self):
        threading.Thread(target=self.serve_forever, daemon=True).start()
        while not self._serving and not self._closed:
            time.sleep(0.005)

    def serve_forever(self):
        """Serve until shutdown() or until idle for idle_timeout with no clean running."""
        stop, idle_exit = threading.Event(), threading.Event()
        check = (min(5.0, max(0.05, self.idle_timeout / 4))
                 if self.idle_timeout is not None else None)

        def watchdog():
            while not stop.wait(check):
                idle = time.time() - self.last_request > self.idle_timeout
                if idle and not self._job_running:
                    idle_exit.set()
                    self.httpd.shutdown()
                    return

        if check is not None:
            threading.Thread(target=watchdog, daemon=True).start()
        try:
            self._serving = True
            self.httpd.serve_forever(poll_interval=0.1)
        finally:
            stop.set()
            self._serving = False
            if idle_exit.is_set():
                self.shutdown()     # closes the listening socket

    def shutdown(self):
        if self._closed:
            return
        if self._serving:
            self.httpd.shutdown()
        self._closed = True
        self.httpd.server_close()

    # -------------------------------------------------------------- scan

    def get_scan(self) -> dict:
        """Run a scan; concurrent callers wait for the running scan and share its result."""
        with self._lock:
            owner = self._scan_inflight is None
            if owner:
                self._scan_inflight = {
                    "done": threading.Event(),
                    "result": None,
                    "error": None,
                    "progress": self._init_progress(),
                }
            flight = self._scan_inflight
        if owner:
            try:
                flight["result"] = self._do_scan(flight)
            except Exception as e:  # reported to the page, server keeps running
                flight["error"] = e
            finally:
                with self._lock:
                    self._scan_inflight = None
                flight["done"].set()
        else:
            flight["done"].wait()
        if flight["error"] is not None:
            raise flight["error"]
        return flight["result"]

    @staticmethod
    def _init_progress() -> dict:
        return {
            "started_at": time.time(),
            "phase": core.SCAN_PHASES[0][0],
            "steps": [
                {"id": sid, "label": label, "status": "active" if i == 0 else "pending", "count": 0}
                for i, (sid, label) in enumerate(core.SCAN_PHASES)
            ],
            "found_items": 0,
            "measured": 0,
            "total_to_measure": 0,
            "found_bytes": 0,
        }

    def scan_status(self) -> dict:
        with self._lock:
            flight = self._scan_inflight
            if flight is None:
                return {"running": False}
            p = flight["progress"]
            return {
                "running": True,
                "elapsed_s": round(max(0.0, time.time() - p["started_at"]), 1),
                "phase": p["phase"],
                "steps": [dict(s) for s in p["steps"]],
                "found_items": p["found_items"],
                "measured": p["measured"],
                "total_to_measure": p["total_to_measure"],
                "found_bytes": p["found_bytes"],
            }

    def _do_scan(self, flight=None) -> dict:
        t0 = time.time()
        with self._lock:
            cfg, gen = self.cfg, self._settings_gen
            # Taken now: only a scan that starts after a clean can say what it freed.
            unsettled, self._unsettled = self._unsettled, None
            if unsettled and t0 - unsettled[2] > SETTLE_WITHIN:
                unsettled = None         # free space changed for other reasons since

        def on_progress(ev: dict):
            if flight is None:
                return
            phase = ev.get("phase")
            event = ev.get("event")
            with self._lock:
                p = flight["progress"]
                if phase:
                    p["phase"] = phase
                for step in p["steps"]:
                    if step["id"] == phase:
                        if event == "start":
                            step["status"] = "active"
                        elif event == "done":
                            step["status"] = "done"
                            if "count" in ev:
                                step["count"] = ev["count"]
                        elif event == "progress":
                            step["status"] = "active"
                for k in ("found_items", "total_to_measure"):
                    if k in ev:
                        p[k] = ev[k]
                for k in ("measured", "found_bytes"):
                    if k in ev:
                        p[k] = max(p[k], ev[k])

        with ThreadPoolExecutor(max_workers=1) as ex:
            extras_f = ex.submit(report.measure_extras, cfg, self.measure)
            res = core.scan(cfg, self.sim, xcode_check=self.xcode_check, env=self.env,
                            on_progress=on_progress)
            extras = extras_f.result()
        scan_id = secrets.token_hex(8)
        payload = report.scan_payload(res, cfg, scan_id, round(time.time() - t0, 1), extras)
        payload["settled"] = self._settle(unsettled, res.free_bytes)
        payload["growth"], payload["history_saved"] = self._track(res, cfg, payload["segments"])
        with self._lock:
            if gen == self._settings_gen:     # a scan of the old folders is never cleanable
                self._latest = (scan_id, {i.key: i for i in res.items}, cfg)
        return payload

    def _settle(self, unsettled, free_after: int):
        """What the last clean freed, now that a scan followed it (macOS can release space late).
        The page's banner and History both show this number."""
        if unsettled is None:
            return None
        clean_id, before, _ = unsettled
        if clean_id is not None:
            self.history.settle(clean_id, free_after)
        return {"free_before": before, "free_after": free_after, "freed": max(0, free_after - before)}

    def _track(self, res, cfg, segments: list) -> tuple:
        """(growth, saved): compare this scan with an earlier one, then save it. Never raises:
        a scan is worth showing without its history."""
        if not self.track_scans:
            return None, True
        now = time.time()
        try:
            snap = growth.snapshot(res, cfg, segments, now)
        except Exception:
            return None, False
        try:
            grew = growth.compare(snap, self.history.scans(), self.history.cleans(), now)
        except Exception:
            grew = None
        return grew, self.history.save_scan(snap)

    # -------------------------------------------------------------- history

    def history_payload(self) -> dict:
        cleans, scans = self.history.cleans(), self.history.scans()
        return {"cleans": cleans,
                "chart": [{"t": s["t"], "free": s["free"], "total": s["total"]} for s in scans],
                "since": min((x["t"] for x in cleans + scans), default=None),
                "folder": core.tilde(self.history.dir, self.cfg.home)}

    def clear_history(self) -> tuple:
        if self._job_running:
            return 409, {"error": hist.CLEAR_BUSY}
        ok, error = self.history.clear()
        if ok:
            return 200, {"ok": True}
        return (409 if error == hist.CLEAR_BUSY else 500), {"error": error}

    # -------------------------------------------------------------- settings

    def settings(self) -> dict:
        with self._lock:
            cfg = self.cfg
        return {"project_folders": list(cfg.project_roots),
                "auto_project_folders": report.auto_project_folders(cfg),
                "fixed": self.fixed_roots,
                "welcome": self.app_mode and not core.load_settings(cfg.home).get("welcome_done"),
                "disk": self.disk(cfg)}

    @staticmethod
    def disk(cfg: core.Config):
        """Free and total bytes of the volume holding home, as the scan reports them.
        One statvfs call: nothing under home is read. None if it can't be measured."""
        try:
            du = shutil.disk_usage(cfg.home)
            free = core.free_space(cfg.home)
        except OSError:
            return None
        return {"free": free, "total": du.total}

    def welcome_done(self) -> tuple:
        with self._lock:
            try:
                data = core.load_settings(self.cfg.home)
                data["welcome_done"] = True
                core.save_settings(self.cfg.home, data)
            except Exception as e:
                return 400, {"error": str(e) or type(e).__name__}
        return 200, {"ok": True}

    def change_project_folders(self, body) -> tuple:
        """{"add": path} or {"remove": path}. The path is remembered for scanning only."""
        if (not isinstance(body, dict) or len(body) != 1
                or next(iter(body)) not in ("add", "remove")
                or not isinstance(next(iter(body.values())), str)):
            return 400, {"error": 'expected {"add": path} or {"remove": path}'}
        if self.fixed_roots:
            return 409, {"error": "project folders were set with --projects for this run"}
        (op, path), = body.items()
        with self._lock:
            try:
                if op == "add":
                    core.add_project_folder(self.cfg.home, path)
                else:
                    core.remove_project_folder(self.cfg.home, path)
            except Exception as e:   # any settings error (bad value, bad file, disk full)
                return 400, {"error": str(e) or type(e).__name__}
            self.cfg = core.Config(home=self.cfg.home, android_sdk=self.cfg.android_sdk)
            self._settings_gen += 1
            self._latest = None          # the next clean needs a scan of the new folders
            # A second `devclean ui` resolves the roots from the same settings: keep matching.
            self.options["projects"] = list(self.cfg.project_roots)
        return 200, self.settings()

    # -------------------------------------------------------------- clean

    def start_clean(self, body) -> tuple:
        if not isinstance(body, dict):
            return 400, {"error": "expected a JSON object"}
        scan_id, keys = body.get("scan_id"), body.get("keys")
        with self._lock:
            if self._latest is None or scan_id != self._latest[0]:
                return 409, {"error": "stale scan"}
            if not isinstance(keys, list) or not keys or not all(isinstance(k, str) for k in keys):
                return 400, {"error": "keys must be a non-empty list of strings"}
            items, cfg = self._latest[1], self._latest[2]
            bad = [k for k in keys if k not in items or not items[k].offerable]
            if bad:
                return 400, {"error": "unknown or protected key", "keys": bad}
            if self._job_running:
                return 409, {"error": "a clean is already running"}
            latest = self._latest
            names = [k[len("brew:pkg:"):] for k in dict.fromkeys(keys) if k.startswith("brew:pkg:")]
            env = self.env
        if names:
            # The page asks for this preview before it confirms; asking again here means a
            # request that skipped it (or a package Homebrew won't remove now) starts nothing.
            # Outside the lock: the dry run can take seconds.
            preview = devclean_brew.preview_uninstall(names, env)
            if not preview.get("ok"):
                return 409, {"error": preview.get("error") or devclean_brew.PREVIEW_FAILED}
        with self._lock:
            if self._latest is not latest:
                return 409, {"error": "stale scan"}
            if self._job_running:
                return 409, {"error": "a clean is already running"}
            chosen = core.execution_order([items[k] for k in dict.fromkeys(keys)])
            job_id = secrets.token_hex(8)
            job = {"job_id": job_id, "state": "running", "recorded": None,
                   "free_before": core.free_space(self.cfg.home),
                   "items": [{"key": it.key, "label": it.label, "size": it.size,
                              "upper_bound": bool(it.meta.get("upper_bound")),
                              "covered_by": it.meta.get("covered_by"),
                              "status": "pending", "message": ""} for it in chosen]}
            self._jobs[job_id] = job
            self._latest = None          # the same scan can never be cleaned twice
            self._job_running = True
            self._cancel.clear()
            self._job_thread = threading.Thread(target=self._run_job, args=(job, chosen, cfg),
                                                daemon=True)
            self._job_thread.start()
        return 200, {"job_id": job_id}

    def brew_preview(self, body) -> tuple:
        """What uninstalling the ticked Homebrew packages would also remove. Read-only."""
        if not isinstance(body, dict):
            return 400, {"error": "expected a JSON object"}
        scan_id, keys = body.get("scan_id"), body.get("keys")
        with self._lock:
            if self._latest is None or scan_id != self._latest[0]:
                return 409, {"error": "stale scan"}
            if not isinstance(keys, list) or not keys or not all(isinstance(k, str) for k in keys):
                return 400, {"error": "keys must be a non-empty list of strings"}
            items = self._latest[1]
            bad = [k for k in keys if not k.startswith("brew:pkg:") or k not in items
                   or not items[k].offerable]
            if bad:
                return 400, {"error": "unknown or protected key", "keys": bad}
            names = [k[len("brew:pkg:"):] for k in dict.fromkeys(keys)]
            env = self.env
        return 200, devclean_brew.preview_uninstall(names, env)

    @staticmethod
    def _finish(entry, it, ok, msg):
        entry["message"] = "" if ok else msg
        entry["status"] = hist.outcome_status(it.kind, ok, msg)

    def _run_job(self, job, chosen, cfg):
        pairs = list(zip(job["items"], chosen))
        # A row another chosen row deletes too (an emulator's snapshots inside its wipe data)
        # runs no command: its covering row runs when the first of the two comes up, as in
        # core.execute_items, and it reports that row's outcome.
        covered = core.covered_keys(chosen)
        pair_of = {i.key: (e, i) for e, i in pairs}
        record = self.history.begin_clean("app" if self.app_mode else "page", chosen,
                                          job["free_before"])
        written = set()

        def record_outcomes():
            """Write down what is newly known. Outside the lock: a write can wait a moment."""
            for e in job["items"]:
                if e["key"] not in written and e["status"] not in ("pending", "running"):
                    written.add(e["key"])
                    record.outcome(e["key"], e["status"], e["message"])
        try:
            for entry, it in pairs:
                record_outcomes()         # those of the round before this one
                with self._lock:
                    if entry["status"] != "pending":
                        continue          # already done in the Finder request below
                    if it.key in covered:
                        ce, ci = pair_of[it.meta["covered_by"]]
                        if ce["status"] not in ("pending", "running", "cancelled"):
                            # Its cover already ran (also when Stop came after it): this
                            # row went with it, or failed with it.
                            ok, msg = core.covered_outcome(ci, ce["status"] == "done")
                            self._finish(entry, it, ok, msg)
                            if ok:
                                entry["message"] = msg          # "Included in ..."
                            continue
                    if self._cancel.is_set():
                        entry["status"] = "cancelled"
                        entry["message"] = "Stopped before this one started"
                        continue
                    # All Finder apps go in one request: at most one password prompt.
                    if it.kind == "finder-trash":
                        batch = [(e, i) for e, i in pairs
                                 if i.kind == "finder-trash" and e["status"] == "pending"]
                    elif it.key in covered:
                        ce, ci = pair_of[it.meta["covered_by"]]
                        batch = ([(ce, ci)] if ce["status"] == "pending" else []) + [(entry, it)]
                    else:
                        batch = [(entry, it)]
                    for e, _ in batch:
                        e["status"] = "running"
                try:
                    if it.kind == "finder-trash":
                        results = core.execute_finder_batch(
                            [i for _, i in batch], cfg, runner=self.runner, env=self.env,
                            sim=self.sim)
                    elif it.key in covered:
                        ce, ci = pair_of[it.meta["covered_by"]]
                        if len(batch) == 2:
                            results = [core.execute_item(ci, cfg, self.sim, runner=self.runner,
                                                         env=self.env)]
                            cover_ok = results[0][0]
                        else:
                            cover_ok = ce["status"] == "done"
                            results = []
                        results.append(core.covered_outcome(ci, cover_ok))
                    else:
                        results = [core.execute_item(it, cfg, self.sim, runner=self.runner,
                                                     env=self.env)]
                except Exception as e:
                    results = [(False, str(e) or type(e).__name__)] * len(batch)
                with self._lock:
                    for (e, i), (ok, msg) in zip(batch, results):
                        self._finish(e, i, ok, msg)
                        if ok and i.key in covered:
                            e["message"] = msg          # "Included in ..."
            record_outcomes()
        finally:
            try:
                record.end(core.free_space(self.cfg.home))
            except Exception:             # the job must end, and the record's lock go
                record.abandon()
            with self._lock:
                job["recorded"] = record.ok
                self._unsettled = (record.id if record.ok else None, job["free_before"], time.time())
                job["state"] = "done"
                self.last_request = time.time()   # before clearing the flag: no idle-exit gap
                self._job_running = False

    def finish_jobs(self):
        """Let the running delete finish, skip the rest of the job, and wait for it."""
        self._cancel.set()
        t = self._job_thread
        if t is not None:
            t.join()

    def job_status(self, job_id: str):
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            out = json.loads(json.dumps(job))
        out["free_now"] = core.free_space(self.cfg.home)
        return out


class Handler(BaseHTTPRequestHandler):
    server_version = "devclean"
    sys_version = ""

    def log_message(self, *args):
        pass

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _send(self, status: int, obj=None, body: bytes = None, ctype="application/json"):
        if body is None:
            body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy", CSP)
        self.end_headers()
        self.wfile.write(body)

    def _dispatch(self, method: str):
        app: UIServer = self.server.app
        app.touch()
        if self.headers.get("Host", "") not in app.allowed_hosts:
            return self._send(403, {"error": "forbidden host"})
        path = urlsplit(self.path).path
        if method == "GET" and path in ("/", "/index.html"):
            with open(INDEX_HTML, "rb") as f:
                return self._send(200, body=f.read(), ctype="text/html; charset=utf-8")
        if not path.startswith("/api/"):
            return self._send(404, {"error": "not found"})
        token = self.headers.get("X-Devclean-Token", "")
        if not hmac.compare_digest(token.encode("utf-8", "replace"), app.token.encode()):
            return self._send(403, {"error": "bad token"})

        if method == "GET":
            if path == "/api/ping":
                return self._send(200, {"ok": True, "options": app.options})
            if path == "/api/scan":
                try:
                    return self._send(200, app.get_scan())
                except Exception as e:
                    return self._send(500, {"error": f"scan failed: {e}"})
            if path == "/api/scan/status":
                return self._send(200, app.scan_status())
            if path == "/api/history":
                return self._send(200, app.history_payload())
            if path == "/api/settings":
                return self._send(200, app.settings())
            if path.startswith("/api/job/"):
                job = app.job_status(path[len("/api/job/"):])
                return self._send(200, job) if job else self._send(404, {"error": "no such job"})
            return self._send(404, {"error": "not found"})

        origin = self.headers.get("Origin")
        if origin is not None and origin not in app.allowed_origins:
            return self._send(403, {"error": "forbidden origin"})
        ctype = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if ctype != "application/json":
            return self._send(415, {"error": "expected application/json"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._send(400, {"error": "bad length"})
        if length > MAX_BODY:
            return self._send(413, {"error": "body too large"})
        try:
            body = json.loads(self.rfile.read(length) or b"null")
        except ValueError:
            return self._send(400, {"error": "bad JSON"})
        if path == "/api/clean":
            status, out = app.start_clean(body)
            return self._send(status, out)
        if path == "/api/brew-preview":
            status, out = app.brew_preview(body)
            return self._send(status, out)
        if path == "/api/history/clear":
            status, out = app.clear_history()
            return self._send(status, out)
        if path == "/api/settings/project-folders":
            status, out = app.change_project_folders(body)
            return self._send(status, out)
        if path == "/api/settings/welcome-done":
            status, out = app.welcome_done()
            return self._send(status, out)
        return self._send(404, {"error": "not found"})


# ------------------------------------------------------------------ CLI

DOCKER_DF = ["docker", "system", "df", "--format", "json"]


def fake_docker(path: str):
    """A docker runner for demos on a fixture home: answers `docker system df --format json`
    with the contents of `path` and refuses everything else, so nothing is ever pruned."""
    with open(path, encoding="utf-8") as f:
        out = f.read()

    def run(argv, **kw):
        if list(argv) == DOCKER_DF:
            return subprocess.CompletedProcess(argv, 0, out, "")
        return subprocess.CompletedProcess(argv, 1, "", "fake docker: only `docker system df` is answered")
    return run


BREW_READ_ONLY = {("info", "--json=v2", "--installed"): "info.json", ("cleanup", "-n"): "cleanup.txt",
                  ("autoremove", "-n"): "autoremove.txt"}


def fake_brew(dir: str):
    """A brew runner for demos on a fixture home: answers the four read-only forms from the
    files in `dir` (/PREFIX stands for dir/prefix) and refuses everything else, so nothing is
    ever uninstalled. Every file it reads is under `dir`."""
    root = os.path.realpath(dir)
    prefix = os.path.join(root, "prefix")
    path = os.path.join(root, "bin", "brew")
    answers = {}
    for name in ("info.json", "cleanup.txt", "autoremove.txt", "uninstall.txt"):
        with open(os.path.join(root, name), encoding="utf-8") as f:
            answers[name] = f.read().replace("/PREFIX", prefix)

    # The dry run names each requested package that info.json has (as Homebrew would), then
    # the "Would autoremove" part of uninstall.txt.
    versions = {f.name.rsplit("/", 1)[-1]: f.version
                for f in devclean_brew.parse_info(answers["info.json"]).values()}
    text = answers["uninstall.txt"]
    autoremove = text[text.index("==>"):] if "==>" in text else ""

    def run(argv, **kw):
        argv = list(argv)
        name = None
        if argv[:1] == [path]:
            name = BREW_READ_ONLY.get(tuple(argv[1:]))
            if name is None and argv[1:4] == ["uninstall", "--dry-run", "--formula"] and len(argv) > 4:
                out = "".join(f"Would uninstall {n} {versions[n]}\n" for n in argv[4:] if n in versions)
                return subprocess.CompletedProcess(argv, 0, out + autoremove, "")
        if name is None:
            return subprocess.CompletedProcess(argv, 1, "", "fake brew: only read-only commands are answered")
        return subprocess.CompletedProcess(argv, 0, answers[name], "")
    return devclean_brew.BrewRunner(path=path, prefix=prefix, run=run,
                                    service_dirs=(os.path.join(root, "services"),))


class FakeOllama:
    """An Ollama for demos on a fixture home: lists the models in its folder, says the ones
    named in `loaded` are in use, and never deletes. Nothing is contacted."""

    def __init__(self, cfg: core.Config, loaded: str = ""):
        self._cfg, self._loaded = cfg, {n for n in loaded.split(",") if n}

    def models(self) -> dict:
        store = modelapps.read_store(self._cfg)
        return {n: (m.digest, m.when) for n, m in store.models.items()} if store else {}

    def loaded(self) -> set:
        return set(self._loaded)

    def owner_ok(self) -> bool:
        return True

    def blob_path(self, name: str) -> str:
        return os.path.join(self._cfg.p(modelapps.OLLAMA_DIR), "blobs", "any")

    def delete(self, name: str) -> None:
        raise OSError("fake Ollama: nothing is ever removed")


def _live_server(path: str):
    """(url, options) if a devclean server answers at the URL in `path`, else None."""
    try:
        with open(path) as f:
            url = f.read().strip()
        u = urlsplit(url)
        token = parse_qs(u.query).get("t", [""])[0]
        if u.hostname != "127.0.0.1" or not u.port or not token:
            return None
        conn = http.client.HTTPConnection("127.0.0.1", u.port, timeout=1)
        try:
            conn.request("GET", "/api/ping", headers={"X-Devclean-Token": token,
                                                      "Host": f"127.0.0.1:{u.port}"})
            resp = conn.getresponse()
            body = resp.read()
            if resp.status != 200:
                return None
        finally:
            conn.close()
        return url, json.loads(body).get("options", {})
    except (OSError, ValueError, http.client.HTTPException):
        return None


def _startup_lock(url_path: str) -> int:
    """Serialise `devclean ui` starts, so two quick starts give one server, not two."""
    os.makedirs(os.path.dirname(url_path), mode=0o700, exist_ok=True)
    fd = os.open(url_path + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def _write_private(path: str, text: str):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, text.encode())
    finally:
        os.close(fd)


def _raise_interrupt(signum, frame):
    if signum == signal.SIGTERM:
        # Close the window before anything else: a second SIGTERM must not cut a delete short.
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise KeyboardInterrupt


def _begin_shutdown():
    """Once shutdown has begun, further SIGTERMs must not interrupt the finish of a running
    delete (stdin EOF makes the watcher send a SIGTERM of its own). Ctrl-C still works."""
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, signal.SIG_IGN)


def _watch_stdin():
    """The Mac app owns this server: when its pipe closes (even if it crashed), stop."""
    try:
        while os.read(0, 65536):   # raw fd: a blocked buffered read aborts the interpreter at exit
            pass
    except (OSError, ValueError):
        pass
    os.kill(os.getpid(), signal.SIGTERM)


def _run_app(cfg, sim, fixture, args, options, docker, brew, ollama, track_scans) -> int:
    """`devclean ui --app`: own server, no URL file, no idle exit, one handshake line on stdout."""
    srv = UIServer(cfg, sim, fixture=fixture,
                   xcode_check=(lambda: False) if args.home else core.xcode_running,
                   idle_timeout=None, options=options,
                   fixed_roots=bool(args.projects), docker=docker, brew=brew, ollama=ollama, app_mode=True,
                   track_scans=track_scans)
    # Everything after the handler is installed sits inside the try: the app may close stdin
    # (and so the watcher send SIGTERM) right after reading the handshake, before
    # serve_forever starts. That is a stop like any other, not an interrupt escaping as 130.
    try:
        if threading.current_thread() is threading.main_thread():
            signal.signal(signal.SIGTERM, _raise_interrupt)
        print(json.dumps({"labyrinth_server": 1, "url": srv.url}), flush=True)
        if fixture:
            print("fixture mode: xcrun deletes are disabled", file=sys.stderr, flush=True)
        threading.Thread(target=_watch_stdin, daemon=True).start()
        srv.serve_forever()
    except KeyboardInterrupt:
        _begin_shutdown()
        if srv._job_running:
            try:
                srv.finish_jobs()
            except KeyboardInterrupt:
                pass
    finally:
        srv.shutdown()
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="devclean ui",
                                 description="Open the devclean web UI (local only).")
    ap.add_argument("--home", help="pretend this directory is $HOME (testing/demo)")
    ap.add_argument("--projects", action="append", metavar="DIR",
                    help="projects folder to scan (repeatable; default: common folders under home plus saved ones)")
    ap.add_argument("--simctl-fixture", metavar="DIR",
                    help="read simctl_list.json/runtime_list.json from DIR instead of xcrun")
    ap.add_argument("--no-simulators", action="store_true", help="skip simulator runtimes")
    ap.add_argument("--no-open", action="store_true", help="print the URL, don't open a browser")
    ap.add_argument("--idle-timeout", type=float, default=3600, help=argparse.SUPPRESS)
    ap.add_argument("--fake-docker", metavar="FILE", help=argparse.SUPPRESS)
    ap.add_argument("--fake-brew", metavar="DIR", help=argparse.SUPPRESS)
    ap.add_argument("--fake-ollama", metavar="NAMES", help=argparse.SUPPRESS)
    ap.add_argument("--app", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.fake_docker and not args.home:
        ap.error("--fake-docker needs --home (it is for demos on a fixture home)")
    docker = None
    if args.fake_docker:
        try:
            docker = fake_docker(args.fake_docker)
        except OSError as e:
            ap.error(f"--fake-docker: {e}")
    if args.fake_brew and not args.home:
        ap.error("--fake-brew needs --home (it is for demos on a fixture home)")
    brew = None
    if args.fake_brew:
        try:
            brew = fake_brew(args.fake_brew)
        except OSError as e:
            ap.error(f"--fake-brew: {e}")

    if args.fake_ollama is not None and not args.home:
        ap.error("--fake-ollama needs --home (it is for demos on a fixture home)")

    cfg = core.Config(home=args.home or os.path.expanduser("~"), project_roots=tuple(
        os.path.abspath(os.path.expanduser(d)) for d in args.projects) if args.projects else None)
    # None for the real home: xcrun runs only when the developer tools are installed.
    sim = core.pick_simctl(args.simctl_fixture, args.no_simulators, bool(args.home))
    fixture = bool(args.home or args.simctl_fixture)
    ollama = FakeOllama(cfg, args.fake_ollama) if args.fake_ollama is not None else None
    # Scans of other folders, without simulators or with fake ones can't be compared.
    track_scans = not (args.projects or args.no_simulators or (args.simctl_fixture and not args.home))
    options = {
        "home": cfg.home,
        "projects": list(cfg.project_roots),
        "simctl_fixture": os.path.realpath(args.simctl_fixture) if args.simctl_fixture else None,
        "simulators": not (args.no_simulators or args.home or args.simctl_fixture),
        "fixture": fixture,
        "fake_docker": os.path.realpath(args.fake_docker) if args.fake_docker else None,
        "fake_brew": os.path.realpath(args.fake_brew) if args.fake_brew else None,
        "fake_ollama": args.fake_ollama,
    }

    if args.app:
        return _run_app(cfg, sim, fixture, args, options, docker, brew, ollama, track_scans)

    uf = url_file(cfg)
    srv = None
    # From just before the URL file exists until it is gone again, SIGTERM (`kill`, launchd) is
    # a normal stop, like Ctrl-C: whoever reads the file can send one right away.
    try:
        lock = _startup_lock(uf)
        try:
            existing = _live_server(uf)
            if existing:
                url, running = existing
                if running != options:
                    # Never hand a fixture-mode request a real server (or the other way round).
                    print(f"devclean ui: a devclean UI with different options is running at {url}\n"
                          "Stop it first (Ctrl-C in its terminal), or use that page.", file=sys.stderr)
                    return 1
                print(f"devclean UI already running: {url}", flush=True)
                if not args.no_open:
                    subprocess.run(["open", url], check=False)
                return 0
            srv = UIServer(cfg, sim, fixture=fixture,
                           xcode_check=(lambda: False) if args.home else core.xcode_running,
                           idle_timeout=args.idle_timeout, options=options,
                           fixed_roots=bool(args.projects), docker=docker, brew=brew, ollama=ollama,
                           track_scans=track_scans)
            if threading.current_thread() is threading.main_thread():
                signal.signal(signal.SIGTERM, _raise_interrupt)
            _write_private(uf, srv.url)
        finally:
            os.close(lock)   # releases the flock
        print(f"devclean UI: {srv.url}  (Ctrl-C to stop)", flush=True)
        if fixture:
            print("fixture mode: xcrun deletes are disabled", flush=True)
        if not args.no_open:
            subprocess.run(["open", srv.url], check=False)
        srv.serve_forever()
    except KeyboardInterrupt:
        if srv is None:
            raise
        _begin_shutdown()
        if srv._job_running:
            print("\nFinishing the current deletion, then stopping "
                  "(Ctrl-C again to quit now)...", flush=True)
            try:
                srv.finish_jobs()
            except KeyboardInterrupt:
                pass
    finally:
        if srv is not None:
            srv.shutdown()
            try:
                with open(uf) as f:
                    mine = f.read().strip() == srv.url
                if mine:
                    os.remove(uf)
            except OSError:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
