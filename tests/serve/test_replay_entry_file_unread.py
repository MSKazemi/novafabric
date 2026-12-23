"""``nova serve`` reads no file a capsule names to say whether it can be re-run.

The exact-replay route and the Replay workspace view answer a request, not the user's
own shell: comparing the recorded entry file with the host's would say whether a host
file exists and has a digest the capsule chose.
"""

from __future__ import annotations

import builtins
import hashlib
import io
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from novafabric.serve.app import create_app

RUN_ID = "01KREPLAYENTRYFILE00000001"
TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


def _capsule(base: Path, entry: Path, claimed: bytes) -> None:
    (base / RUN_ID).mkdir(parents=True, exist_ok=True)
    (base / RUN_ID / "capsule.yaml").write_text(yaml.safe_dump({
        "schema_version": "0.1.0",
        "run_id": RUN_ID,
        "status": "success",
        "exit_code": 0,
        "command": ["@langgraph:demo"],
        "capture_mode": "sdk-decorator",
        "facets": {"process_invocation": {
            "schema_version": "0.1.0",
            "argv": [sys.executable, str(entry)],
            "entry_kind": "script",
            "entry": entry.name,
            "entry_file": str(entry),
            "entry_sha256": "sha256:" + hashlib.sha256(claimed).hexdigest(),
            "cwd": str(entry.parent),
            "stdin_isatty": False,
            "adapter_run_ordinal": 1,
            "host_modules": [],
        }},
    }))


def _spy_on(monkeypatch: pytest.MonkeyPatch, root: Path) -> list[str]:
    seen: list[str] = []

    def spy(name: str, real: Callable[..., Any]) -> Callable[..., Any]:
        def wrapper(path: Any, *args: Any, **kwargs: Any) -> Any:
            if isinstance(path, (str, bytes, os.PathLike)):
                if os.path.normpath(os.fsdecode(path)).startswith(str(root)):
                    seen.append(f"{name} {os.fsdecode(path)}")
            return real(path, *args, **kwargs)

        return wrapper

    for module, name in ((os, "open"), (os, "stat"), (io, "open"), (builtins, "open")):
        monkeypatch.setattr(module, name, spy(name, getattr(module, name)))
    return seen


@pytest.mark.parametrize("route", ["exact", "replayability"])
def test_the_answer_says_nothing_about_a_host_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    runs = tmp_path / "runs"
    entry = tmp_path / "host-data" / "secret.py"
    entry.parent.mkdir()
    runs.mkdir()
    client = TestClient(create_app(
        token=TOKEN, capsule_dir=runs, db_path=None, static_dir=None
    ))
    seen = _spy_on(monkeypatch, entry.parent)

    answers = []
    # The file holds what the capsule claims, holds something else, does not exist.
    for held, claimed in ((b"a\n", b"a\n"), (b"a\n", b"guess\n"), (None, b"a\n")):
        if held is None:
            entry.unlink()
        else:
            with io.FileIO(entry, "w") as handle:
                handle.write(held)
        _capsule(runs, entry, claimed)
        seen.clear()

        if route == "exact":
            response = client.post(
                f"/api/runs/{RUN_ID}/replay/exact", json={"confirmed": True}, headers=HEADERS
            )
            assert response.status_code == 200, response.text
            answers.append(response.json()["result"]["exact_reasons"])
        else:
            response = client.get(f"/api/runs/{RUN_ID}/replayability", headers=HEADERS)
            assert response.status_code == 200, response.text
            answers.append(response.json()["current"])

        assert seen == []

    assert answers[0] == answers[1] == answers[2]
    assert "entry_not_verifiable" in str(answers[0])
