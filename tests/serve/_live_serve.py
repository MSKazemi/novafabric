"""A real ``nova serve`` process on a loopback port, with a home of its own."""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import novafabric

SRC = str(Path(novafabric.__file__).parents[1])


def isolated_env(home: Path) -> dict[str, str]:
    """An environment in which nothing of the caller's home or ``NOVA*`` settings is left."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("NOVA", "XDG_"))}
    env.update(HOME=str(home), NOVAFABRIC_HOME=str(home / ".novafabric"), PYTHONPATH=SRC)
    for name in ("DATA", "CONFIG", "STATE", "CACHE"):
        env[f"XDG_{name}_HOME"] = str(home / name.lower())
    env["TMPDIR"] = str(home / "tmp")
    return env


def nova(home: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the ``nova`` command in *home*, as a process of its own."""
    return subprocess.run(
        [sys.executable, "-c", "from novafabric.cli.main import app; app()", *args],
        env=isolated_env(home), cwd=home, capture_output=True, text=True, timeout=120,
    )


@dataclass
class LiveServe:
    home: Path
    runs: Path
    log: Path
    process: subprocess.Popen[bytes] | None = None
    base: str = ""
    #: Every status line and body a request got back, for the check that none holds a secret.
    answers: list[str] = field(default_factory=list)

    @property
    def nova_home(self) -> Path:
        return self.home / ".novafabric"

    @property
    def token(self) -> str:
        return (self.nova_home / ".serve-token").read_text().strip()

    def start(self) -> LiveServe:
        (self.home / "tmp").mkdir(parents=True, exist_ok=True)
        self.runs.mkdir(parents=True, exist_ok=True)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        self.base = f"http://127.0.0.1:{port}"
        with self.log.open("ab") as out:
            self.process = subprocess.Popen(
                [sys.executable, "-c", "from novafabric.cli.main import app; app()",
                 "serve", "--experimental", "--no-browser", "--port", str(port), "--capsule-dir", str(self.runs)],
                env=isolated_env(self.home), cwd=self.home, stdout=out, stderr=subprocess.STDOUT,
            )
        deadline = time.monotonic() + 60
        while True:
            code = self.process.poll()
            assert code is None, f"nova serve exited {code} at once:\n{self.log.read_text()}"
            try:
                urllib.request.urlopen(f"{self.base}/api/health", timeout=2).close()
                return self
            except OSError as exc:
                # An answer that is an error stays one; only "not listening yet" is waited for.
                if isinstance(exc, urllib.error.HTTPError) or time.monotonic() > deadline:
                    self.stop()
                    raise AssertionError(
                        f"nova serve is not healthy ({exc}); its output:\n{self.log.read_text()}"
                    ) from exc
                time.sleep(0.1)

    def stop(self, sig: int = signal.SIGTERM) -> None:
        if self.process is None:
            return
        if self.process.poll() is None:
            self.process.send_signal(sig)
        try:
            self.process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=30)
        self.process = None

    def request(
        self, method: str, path: str, body: Any = None, *, token: str | None = None
    ) -> tuple[int, Any]:
        """``(status, JSON body)``; *token* ``""`` sends none, ``None`` the server's own."""
        sent = self.token if token is None else token
        headers = {"content-type": "application/json"}
        if sent:
            headers["Authorization"] = f"Bearer {sent}"
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=120) as res:
                status, raw = res.status, res.read()
        except urllib.error.HTTPError as exc:
            status, raw = exc.code, exc.read()
        text = raw.decode("utf-8", "replace")
        self.answers.append(f"{status} {text}")
        try:
            return status, json.loads(text)
        except ValueError:
            return status, text
