"""A ``nova serve`` error answer carries no server path and no raw exception text.

The server log keeps the detail; the status code is unchanged.
"""

from __future__ import annotations

import ast
import dataclasses
import logging
import os
import sys
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

import novafabric  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.routers import compliance_exports  # noqa: E402

TOKEN = "error-detail-token"
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}


@dataclasses.dataclass
class Env:
    client: TestClient
    root: Path
    evidence: Path
    capsules: Path


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    home = tmp_path / "home"
    (home / "evidence").mkdir(parents=True)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.delenv("NOVAFABRIC_EVIDENCE_TRUSTED_KEYS", raising=False)
    capsules = tmp_path / "runs"
    capsules.mkdir()
    app = create_app(token=TOKEN, capsule_dir=capsules, db_path=tmp_path / "registry.db")
    return Env(TestClient(app), tmp_path, home / "evidence", capsules)


@pytest.mark.parametrize(
    ("method", "path"), [("GET", "/api/evidence/b1"), ("POST", "/api/evidence/b1/verify")]
)
def test_an_unusable_trust_list_is_not_named_to_the_client(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    method: str,
    path: str,
) -> None:
    trust = env.root / "trusted.pem"  # configured, but absent
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_TRUSTED_KEYS", str(trust))

    with caplog.at_level(logging.WARNING):
        r = env.client.request(method, path, headers=HEADERS)

    assert r.status_code == 500, r.text
    assert "trust list" in r.json()["detail"]
    assert str(env.root) not in r.text
    assert "cannot open" not in r.text
    assert str(trust) in caplog.text


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/evidence/pipe"),
        ("GET", "/api/evidence/pipe/download"),
    ],
)
def test_an_unreadable_bundle_answers_without_the_reason(
    env: Env, caplog: pytest.LogCaptureFixture, method: str, path: str
) -> None:
    os.mkfifo(env.evidence / "pipe.zip")

    with caplog.at_level(logging.WARNING):
        r = env.client.request(method, path, headers=HEADERS)

    assert r.status_code == 422, r.text
    assert "pipe" in r.json()["detail"]
    assert "regular file" not in r.text
    assert "regular file" in caplog.text


@pytest.mark.parametrize(
    ("make", "reason"),
    [
        (lambda p: os.mkfifo(p), "regular file"),
        (lambda p: p.write_bytes(b"not a zip"), "not a zip file"),
    ],
)
def test_verify_of_a_bad_bundle_answers_without_the_reason(
    env: Env, caplog: pytest.LogCaptureFixture, make: Any, reason: str
) -> None:
    make(env.evidence / "bad.zip")

    with caplog.at_level(logging.WARNING):
        r = env.client.post("/api/evidence/bad/verify", headers=HEADERS)

    assert r.status_code == 422, r.text
    assert reason not in r.text
    assert reason in caplog.text


@pytest.mark.parametrize(
    ("module", "method", "path", "body"),
    [
        ("novafabric.kg.store", "GET", "/api/kg/status", None),
        ("novafabric.kg.store", "GET", "/api/kg/agents/a/edges", None),
        ("novafabric.schemas.event_schema", "GET", "/api/schema/list", None),
        (
            "novafabric.compliance.export.gdpr_ropa",
            "POST",
            "/api/compliance/export/ropa",
            {"run_id": "r1"},
        ),
        (
            "novafabric.compliance.export.nis2",
            "GET",
            "/api/compliance/nis2?run_id=r1&incident_id=i1",
            None,
        ),
    ],
)
def test_a_missing_module_answers_501_without_the_import_error(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    module: str,
    method: str,
    path: str,
    body: dict[str, str] | None,
) -> None:
    monkeypatch.setitem(sys.modules, module, None)  # "import of X halted"

    with caplog.at_level(logging.WARNING):
        r = env.client.request(method, path, headers=HEADERS, json=body)

    assert r.status_code == 501, r.text
    assert "halted" not in r.text
    assert "halted" in caplog.text


def test_a_missing_exporter_module_keeps_the_install_hint(
    env: Env, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def _missing(values: dict[str, Any]) -> dict[str, Any]:
        raise ImportError(f"cannot import name 'x' from 'y' ({env.root}/y.py)")

    spec = compliance_exports.EXPORT_KINDS["foia"]
    monkeypatch.setitem(
        compliance_exports.EXPORT_KINDS,
        "foia",
        dataclasses.replace(spec, fields=(), runner=_missing),
    )

    with caplog.at_level(logging.WARNING):
        r = env.client.post("/api/compliance/export/foia", headers=HEADERS, json={})

    assert r.status_code == 501, r.text
    assert "novafabric[compliance]" in r.json()["detail"]
    assert str(env.root) not in r.text
    assert f"{env.root}/y.py" in caplog.text


def _import_error_handlers_that_answer_with_it() -> list[str]:
    """``file:line`` of every response built from a caught ``ImportError``."""
    package = Path(novafabric.__file__).parent
    found: list[str] = []
    for source in sorted([*package.glob("serve/**/*.py"), *package.glob("server/**/*.py")]):
        for handler in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if not (isinstance(handler, ast.ExceptHandler) and handler.name and handler.type):
                continue
            if "ImportError" not in ast.unparse(handler.type):
                continue
            for node in ast.walk(handler):
                if isinstance(node, ast.Raise):
                    answer = node.exc
                elif isinstance(node, ast.Return):
                    answer = node.value
                else:
                    continue
                if answer is None:
                    continue
                safe = {
                    id(inner)
                    for call in ast.walk(answer)
                    if isinstance(call, ast.Call)
                    and ast.unparse(call.func) == "client_error_text"
                    for inner in ast.walk(call)
                }
                if any(
                    isinstance(n, ast.Name) and n.id == handler.name and id(n) not in safe
                    for n in ast.walk(answer)
                ):
                    found.append(f"{source.relative_to(package)}:{node.lineno}")
    return found


def test_no_route_answers_with_an_import_error() -> None:
    assert _import_error_handlers_that_answer_with_it() == []


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks")
def test_a_link_refusal_does_not_say_where_the_link_points(env: Env) -> None:
    capsule = env.capsules / "r1"
    (capsule / "inputs").mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("run_id: r1\n")
    target = env.root / "outside.txt"
    target.write_text("x\n")
    os.symlink(target, capsule / "inputs" / "stolen")

    r = env.client.post("/api/compliance/export/rocrate", headers=HEADERS, json={"run_id": "r1"})

    assert r.status_code == 422, r.text
    assert "inputs/stolen (points outside the capsule)" in r.json()["detail"]
    assert str(env.root) not in r.text and "outside.txt" not in r.text
