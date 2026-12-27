#!/usr/bin/env python3
"""Wake the Linux collector on SSE commands and send periodic heartbeats."""

import http.client
import json
import os
from pathlib import Path
import re
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit


COLLECTOR = Path(__file__).with_name("linux-checkin.sh")
ENV_KEYS = {"FIND_URL", "FIND_TOKEN", "FIND_HEARTBEAT_S", "FIND_FULL_CHECKIN_S"}
WAKE_COMMANDS = {"locate", "locate_now", "ring", "lost_mode", "lock_notice", "cancel"}


def load_config():
    config_home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    path = Path(os.environ.get("FIND_CLIENT_ENV") or config_home / "find/client.env").expanduser()
    values = {key: os.environ[key] for key in ENV_KEYS if key in os.environ}
    if path.exists():
        for line in path.read_text().splitlines():
            key, sep, value = line.strip().removeprefix("export ").partition("=")
            if sep and key in ENV_KEYS:
                # These settings are literal shell assignments, optionally quoted.
                words = shlex.split(value, comments=True)
                if len(words) > 1:
                    raise ValueError("Invalid client setting")
                values[key] = words[0] if words else ""
    url = values.get("FIND_URL", "")
    token = values.get("FIND_TOKEN", "")
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?/?", url) or not re.fullmatch(
        r"find_[A-Za-z0-9_-]{43}", token
    ):
        raise ValueError("Configure an HTTPS FIND_URL and a scoped FIND_TOKEN")
    endpoint = urlsplit(url)
    if endpoint.port == 0:
        raise ValueError("Invalid port")
    heartbeat = int(values.get("FIND_HEARTBEAT_S", "180"))
    full_interval = int(values.get("FIND_FULL_CHECKIN_S", "600"))
    if heartbeat <= 0 or full_interval <= 0:
        raise ValueError("Intervals must be positive")
    env = os.environ | values | {
        "FIND_CLIENT_ENV": str(path),
        "FIND_FULL_CHECKIN_S": str(full_interval),
    }
    return endpoint, token, heartbeat, full_interval, env


def command_events(response):
    event, data = b"", []
    while True:
        line = response.readline(65537)
        if not line:
            return
        if len(line) > 65536:
            raise ValueError("Oversized event")
        line = line.rstrip(b"\r\n")
        if not line:
            if event == b"command" and data:
                command = json.loads(b"\n".join(data))
                if isinstance(command, dict):
                    yield command.get("type")
            event, data = b"", []
        else:
            field, _, value = line.partition(b":")
            if field == b"event":
                event = value.removeprefix(b" ")
            elif field == b"data":
                if len(data) == 64:
                    raise ValueError("Oversized event")
                data.append(value.removeprefix(b" "))


class Agent:
    def __init__(self, endpoint, token, heartbeat, full_interval, env):
        self.endpoint = endpoint
        self.token = token
        self.heartbeat = heartbeat
        self.full_interval = full_interval
        self.env = env
        self.stop = threading.Event()
        self.collector_lock = threading.Lock()
        self.stream_socket = None

    def checkin(self, *, wake=False, lightweight=False):
        with self.collector_lock:
            if self.stop.is_set():
                return
            args = [str(COLLECTOR), "--wake"] if wake else [str(COLLECTOR)]
            env = self.env | {"FIND_LIGHTWEIGHT": str(int(lightweight))}
            try:
                with subprocess.Popen(args, env=env, start_new_session=True) as process:
                    while process.poll() is None:
                        if self.stop.wait(0.1):
                            try:
                                os.killpg(process.pid, signal.SIGTERM)
                                process.wait(timeout=5)
                            except ProcessLookupError:
                                pass
                            except subprocess.TimeoutExpired:
                                os.killpg(process.pid, signal.SIGKILL)
                            return
                    if process.returncode:
                        print(f"Find collector exited with status {process.returncode}", file=sys.stderr)
            except OSError:
                print("Could not run the Find collector", file=sys.stderr)

    def listen(self):
        backoff = 2
        while not self.stop.is_set():
            connected_at = None
            conn = http.client.HTTPSConnection(self.endpoint.hostname, self.endpoint.port, timeout=10)
            try:
                conn.connect()
                self.stream_socket = conn.sock
                if self.stop.is_set():
                    return
                conn.request("GET", "/api/device/stream", headers={
                    "Authorization": f"Bearer {self.token}", "Accept": "text/event-stream",
                })
                with conn.getresponse() as response:
                    if response.status != 200 or response.headers.get_content_type() != "text/event-stream":
                        raise ValueError(f"Unexpected stream response (HTTP {response.status})")
                    self.stream_socket.settimeout(45)
                    connected_at = time.monotonic()
                    for kind in command_events(response):
                        if self.stop.is_set():
                            return
                        if isinstance(kind, str) and kind in WAKE_COMMANDS:
                            self.checkin(wake=True)
            except (OSError, http.client.HTTPException, ValueError):
                if not self.stop.is_set():
                    print("Find event stream unavailable, reconnecting", file=sys.stderr)
            finally:
                self.stream_socket = None
                conn.close()
            if connected_at is not None and time.monotonic() - connected_at >= 25:
                backoff = 2
            self.stop.wait(backoff)
            backoff = min(backoff * 2, 30)

    def schedule(self):
        next_heartbeat = next_full = time.monotonic()
        while not self.stop.is_set():
            started = time.monotonic()
            full = started >= next_full
            self.checkin(lightweight=not full)
            if full:
                next_full = started + self.full_interval
            if started >= next_heartbeat:
                next_heartbeat = started + self.heartbeat
            self.stop.wait(max(0, min(next_heartbeat, next_full) - time.monotonic()))

    def run(self):
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: self.stop.set())
        scheduler = threading.Thread(target=self.schedule, name="find-heartbeat")
        listener = threading.Thread(target=self.listen, name="find-sse")
        scheduler.start()
        listener.start()
        while not self.stop.is_set():
            time.sleep(0.25)
        stream_socket = self.stream_socket
        if stream_socket is not None:
            try:
                stream_socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        listener.join()
        scheduler.join()


if __name__ == "__main__":
    try:
        config = load_config()
    except (OSError, ValueError):
        sys.exit("Invalid Find client configuration. Check FIND_URL, FIND_TOKEN and heartbeat intervals.")
    Agent(*config).run()
