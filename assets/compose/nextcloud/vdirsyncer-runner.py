#!/usr/bin/env python3
"""Periodic vdirsyncer runner + internal HTTP trigger (/sync, /health) on port 8099."""

import json
import os
import subprocess
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SYNC_INTERVAL_S = int(os.environ.get("VDIRSYNCER_INTERVAL_S", "300"))
PORT = int(os.environ.get("VDIRSYNCER_HTTP_PORT", "8099"))
VDIRSYNCER_BIN = "/data/venv/bin/vdirsyncer"

_lock = threading.Lock()
_state = {
    "syncing": False,
    "last_sync_ts": 0,
    "last_ok": None,
    "last_output": "",
}


def wait_nextcloud_ready(max_attempts: int = 6) -> bool:
    for _ in range(max_attempts):
        try:
            with urllib.request.urlopen("http://nextcloud/status.php", timeout=10) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(10)
    return False


def run_sync(retry_once: bool = False) -> dict:
    with _lock:
        _state["syncing"] = True
        t0 = time.monotonic()
        try:
            proc = subprocess.run(
                [VDIRSYNCER_BIN, "sync"],
                capture_output=True,
                text=True,
                timeout=120,
            )
            combined = proc.stdout + "\n" + proc.stderr
            if proc.returncode != 0 and "Detected change in config file" in combined:
                print("vdirsyncer: config changed; running auto-discover...", flush=True)
                subprocess.run(
                    [VDIRSYNCER_BIN, "discover"],
                    input="y\n" * 10,
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                proc = subprocess.run(
                    [VDIRSYNCER_BIN, "sync"],
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
            elif proc.returncode != 0 and retry_once:
                time.sleep(15)
                proc = subprocess.run(
                    [VDIRSYNCER_BIN, "sync"],
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
            dur = round(time.monotonic() - t0, 2)
            out = (proc.stdout + "\n" + proc.stderr).strip()
            ok = proc.returncode == 0
            _state["last_sync_ts"] = int(time.time())
            _state["last_ok"] = ok
            _state["last_output"] = out[-1000:]
            print(f"vdirsyncer: sync {'ok' if ok else 'failed'} in {dur}s", flush=True)
            if out:
                print(out, flush=True)
            return {"ok": ok, "returncode": proc.returncode, "duration_s": dur, "output": out[-1000:]}
        except Exception as exc:
            dur = round(time.monotonic() - t0, 2)
            msg = str(exc)
            _state["last_sync_ts"] = int(time.time())
            _state["last_ok"] = False
            _state["last_output"] = msg
            print(f"vdirsyncer: sync error in {dur}s: {msg}", flush=True)
            return {"ok": False, "returncode": -1, "duration_s": dur, "output": msg}
        finally:
            _state["syncing"] = False


def periodic_loop() -> None:
    while True:
        if wait_nextcloud_ready():
            run_sync(retry_once=True)
        else:
            print("vdirsyncer: nextcloud not ready; deferring cycle.", flush=True)
        time.sleep(SYNC_INTERVAL_S)


class Handler(BaseHTTPRequestHandler):
    def _send_json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send_json(200, {"ok": True, **_state})
        else:
            self._send_json(404, {"ok": False, "error": "not_found"})

    def do_POST(self) -> None:
        if self.path == "/sync":
            res = run_sync(retry_once=False)
            self._send_json(200 if res["ok"] else 502, res)
        else:
            self._send_json(404, {"ok": False, "error": "not_found"})

    def log_message(self, fmt: str, *args) -> None:
        return


if __name__ == "__main__":
    t = threading.Thread(target=periodic_loop, daemon=True)
    t.start()
    print(f"vdirsyncer: HTTP trigger listening on 0.0.0.0:{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
