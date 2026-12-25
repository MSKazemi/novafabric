"""Every route that resolves a run holds that directory until it has answered.

A run page names a run, never a location. Between finding the directory and reading it,
the name can be made to mean something else; nothing read through the new meaning may
reach the caller.
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric._capsule_fs import (  # noqa: E402
    CapsuleRootChangedError,
    capsule_root_pin_scope,
    list_capsule_dir_files,
    pin_capsule_root,
)
from novafabric.serve import app as serve_app  # noqa: E402
from novafabric.serve import capsule_access  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "t" * 32
RUN = "01HZZZZZZZZZZZZZZZZZZZZZZA"
#: Never in an answer: it is only in the directory outside the capsule directory.
SECRET = "outside-9f27c1"
CHANGED = "Not shown: run changed while reading, retry."


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = tmp_path / "home"
    (home / "capsules").mkdir(parents=True)
    for name in ("NOVAFABRIC_CAPSULE_DIR", "NOVAFABRIC_SERVE_TENANCY", "NOVAFABRIC_DB_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("NOVAFABRIC_SERVE_PATH_ROOTS", raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home / "nova"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(home / "nova" / "audit.jsonl"))
    yield home


def _capsule(directory: Path, note: str = "inside") -> Path:
    (directory / "inputs").mkdir(parents=True)
    (directory / "inputs" / f"{note}.txt").write_text(note, encoding="utf-8")
    (directory / "capsule.yaml").write_text(
        json.dumps({"run_id": RUN, "note": note}), encoding="utf-8"
    )
    (directory / "trace.jsonl").write_text(json.dumps({"note": note}) + "\n", encoding="utf-8")
    return directory


def _client(home: Path) -> TestClient:
    app = create_app(token=TOKEN, capsule_dir=home / "capsules")
    return TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"Authorization": f"Bearer {TOKEN}"},
        raise_server_exceptions=False,
    )


def _run_and_outside(home: Path, tmp_path: Path) -> tuple[Path, Path]:
    return _capsule(home / "capsules" / RUN), _capsule(tmp_path / "outside", SECRET)


def _swap(run: Path, outside: Path) -> None:
    run.rename(run.with_name("moved"))
    run.symlink_to(outside, target_is_directory=True)


def _swap_after_hold(monkeypatch: pytest.MonkeyPatch, run: Path, outside: Path) -> list[bool]:
    """Swap the directory as soon as a route has resolved it; say whether one did."""
    real = capsule_access.hold_capsule
    swapped: list[bool] = []

    def swapping(cdir: Path) -> Path:
        found = real(cdir)
        if not run.is_symlink():
            _swap(run, outside)
            swapped.append(True)
        return found

    monkeypatch.setattr(capsule_access, "hold_capsule", swapping)
    monkeypatch.setattr(serve_app, "hold_capsule", swapping)
    return swapped


def test_no_route_answers_from_a_directory_swapped_after_it_was_resolved(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(home)
    outside = _capsule(tmp_path / "outside", SECRET)
    run = home / "capsules" / RUN
    body = {"run_id": RUN, "capsule_id": RUN, "run_ids": [RUN], "capsule": RUN, "confirmed": True}
    reached: list[str] = []
    wrong: list[str] = []
    routes = sorted(
        (route.path, method)
        for route in client.app.routes  # type: ignore[attr-defined]
        for method in getattr(route, "methods", None) or ()
        if method in ("GET", "POST") and route.path.startswith("/api/")
    )
    for path, method in routes:
        url = re.sub(r"\{(?:run_id|capsule_id)\}", RUN, path).replace("{filepath:path}", "trace.jsonl")
        if "{" in url or "stream" in url:
            continue
        if run.is_symlink():
            run.unlink()
        for name in (run, run.with_name("moved")):
            if name.exists():
                shutil.rmtree(name)
        _capsule(run)
        swapped = _swap_after_hold(monkeypatch, run, outside)
        response = client.request(method, url, json=body if method == "POST" else None)
        monkeypatch.setattr(capsule_access, "hold_capsule", _REAL_HOLD)
        monkeypatch.setattr(serve_app, "hold_capsule", _REAL_HOLD)
        if not swapped:
            continue
        reached.append(f"{method} {path}")
        if response.status_code != 409 or SECRET in response.text:
            wrong.append(f"{method} {path}: {response.status_code} {response.text[:120]}")
    assert not wrong, "\n".join(wrong)
    # The routes that were proven: a change that stops the sweep from reaching them fails here.
    for expected in (
        "GET /api/runs/{run_id}",
        "GET /api/runs/{run_id}/file/{filepath:path}",
        "GET /api/runs/{run_id}/energy",
        "POST /api/runs/{run_id}/verify",
        "POST /api/runs/{run_id}/replay/forensic",
        "GET /api/runs/{run_id}/children",
        "POST /api/runs/{run_id}/validate-distributed",
    ):
        assert expected in reached, f"{expected} not reached: {reached}"
    assert len(reached) >= 20, reached


_REAL_HOLD = capsule_access.hold_capsule


def test_a_swap_undone_during_a_read_is_still_answered_409(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(home)
    run, outside = _run_and_outside(home, tmp_path)
    real = serve_app.open_capsule_file

    def swapped_for_the_read(*args: Any, **kwargs: Any) -> Any:
        _swap(run, outside)
        try:
            return real(*args, **kwargs)
        finally:
            run.unlink()
            run.with_name("moved").rename(run)

    monkeypatch.setattr(serve_app, "open_capsule_file", swapped_for_the_read)
    response = client.get(f"/api/runs/{RUN}/file/trace.jsonl")
    assert response.status_code == 409, response.text
    assert response.json() == {"detail": CHANGED}


def test_an_unchanged_run_is_answered(home: Path) -> None:
    client = _client(home)
    _capsule(home / "capsules" / RUN)
    response = client.get(f"/api/runs/{RUN}")
    assert response.status_code == 200, response.text
    assert [f["name"] for f in response.json()["inputs"]] == ["inside.txt"]


def test_a_subdirectory_is_listed_through_the_pinned_directory(tmp_path: Path) -> None:
    run = _capsule(tmp_path / "run")
    outside = _capsule(tmp_path / "outside", SECRET)
    found = run.lstat()
    with capsule_root_pin_scope() as refusals:
        pin_capsule_root(run, (found.st_dev, found.st_ino))
        assert list_capsule_dir_files(run, "inputs", operation="test") == [("inside.txt", 6)]
        assert list_capsule_dir_files(run, "outputs", operation="test") == []
        assert not refusals
        _swap(run, outside)
        with pytest.raises(CapsuleRootChangedError):
            list_capsule_dir_files(run, "inputs", operation="test")
        assert refusals


def test_a_linked_subdirectory_is_not_listed(tmp_path: Path) -> None:
    run = _capsule(tmp_path / "run")
    outside = _capsule(tmp_path / "outside", SECRET)
    (run / "outputs").symlink_to(outside / "inputs", target_is_directory=True)
    assert list_capsule_dir_files(run, "outputs", operation="test") == []


def test_a_run_outside_a_request_is_not_held(tmp_path: Path) -> None:
    run = _capsule(tmp_path / "run")
    assert capsule_access.hold_capsule(run) == run
