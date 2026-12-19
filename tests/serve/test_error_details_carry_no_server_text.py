"""A ``nova serve`` error answer carries no server path and no raw exception text.

A refusal is a fixed sentence, the run or capsule id and an error reference; the server
log keeps the detail. Status codes are unchanged.
"""

from __future__ import annotations

import ast
import dataclasses
import logging
import os
import sys
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

import novafabric  # noqa: E402
from novafabric._capsule_fs import (  # noqa: E402
    CapsuleLinkError,
    CapsuleRequiredFileError,
    CapsuleRootChangedError,
    CapsuleSpecialFileError,
)
from novafabric.compliance.export import examiner, gdpr_ropa, ro_crate  # noqa: E402
from novafabric.compliance.export._seal_guard import (  # noqa: E402
    CapsuleSealInvalidError,
    CapsuleSealRequiredError,
)
from novafabric.evidence import bundle, bundle_verify  # noqa: E402
from novafabric.kg.isolated import IsolatedKG  # noqa: E402
from novafabric.policy import PolicyDeniedError  # noqa: E402
from novafabric.serve import evidence_verify  # noqa: E402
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


@pytest.mark.parametrize("path", ["/api/kg/status", "/api/kg/agents/a/edges"])
def test_a_store_without_kuzu_answers_501_without_the_import_error(
    env: Env, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, path: str
) -> None:
    # The store runs in a worker process, which reports a missing Kuzu as ImportError.
    store = env.root / "kg" / "nova_kg.kuzu"
    store.parent.mkdir()
    store.write_text("x")
    monkeypatch.setenv("NOVA_KG_PATH", str(store))

    def _missing(*args: object, **kwargs: object) -> None:
        raise ImportError(f"cannot load kuzu from {env.root} SENTINEL-DETAIL")

    monkeypatch.setattr(IsolatedKG, "call", _missing)

    with caplog.at_level(logging.WARNING):
        r = env.client.get(path, headers=HEADERS)

    assert r.status_code == 501, r.text
    assert str(env.root) not in r.text and "SENTINEL-DETAIL" not in r.text
    assert "SENTINEL-DETAIL" in caplog.text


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
    assert "capsule r1: the capsule holds a symbolic link" in r.json()["detail"]
    assert str(env.root) not in r.text and "outside.txt" not in r.text


# --- No 4xx or 5xx body of an export or evidence route repeats what was raised ---------


def _paths(env: Env) -> str:
    """Text an exception could carry: the capsule root, the server home, the trust list."""
    home = env.evidence.parent
    return f"{env.capsules}/r1 {home} {home}/evidence-trusted-keys.pem SENTINEL-DETAIL"


def _capsule(env: Env) -> Path:
    capsule = env.capsules / "r1"
    capsule.mkdir(exist_ok=True)
    (capsule / "capsule.yaml").write_text("run_id: r1\n")
    return capsule


def _plain(error: type[Exception]) -> Callable[[Env], Exception]:
    return lambda env: error(_paths(env))


def _bad_seal(env: Env) -> Exception:
    return CapsuleSealInvalidError(env.capsules / "r1", "seal_failed")


def _no_seal(env: Env) -> Exception:
    return CapsuleSealRequiredError(env.capsules / "r1")


def _unusable_file(env: Env) -> Exception:
    return CapsuleRequiredFileError(_paths(env), rel="capsule.yaml", reason=_paths(env))


_ITEM = {
    "kind": "run",
    "ref": "r1",
    "added_at": "2026-10-02T10:00:00Z",
    "added_by": "a",
    "added_from": "?tab=runs",
}
_RUN = {"run_id": "r1"}
_CART = ("POST", "/api/evidence/cart/export", {"items": [_ITEM], "confirmed": True})
_EXPORT = ("POST", "/api/evidence/r1", {"confirmed": True})
_ROPA = ("POST", "/api/compliance/export/ropa", _RUN)
_ROCRATE = ("POST", "/api/compliance/export/rocrate", _RUN)
_BAGIT = ("POST", "/api/compliance/examiner/bagit", _RUN)
_PCCP = ("POST", "/api/compliance/examiner/pccp", _RUN)
_ISO = ("POST", "/api/compliance/examiner/iso42001", _RUN)
_DETAIL = ("GET", "/api/evidence/b1", None)
_DOWNLOAD = ("GET", "/api/evidence/b1/download", None)
_VERIFY = ("POST", "/api/evidence/b1/verify", None)

_RAISES: list[tuple[str, Any, str, Callable[[Env], Exception], tuple[Any, ...], int]] = [
    ("ropa-seal", gdpr_ropa.GDPRRoPAExporter, "build_ropa_entry", _bad_seal, _ROPA, 409),
    ("ropa-other", gdpr_ropa.GDPRRoPAExporter, "build_ropa_entry", _plain(RuntimeError),
     _ROPA, 500),
    ("bagit-seal", examiner.BagItExporter, "export", _bad_seal, _BAGIT, 409),
    ("bagit-other", examiner.BagItExporter, "export", _plain(RuntimeError), _BAGIT, 500),
    ("iso-seal", examiner.ISO42001Exporter, "export", _bad_seal, _ISO, 409),
    ("pccp-missing", examiner.PCCPExporter, "export", _plain(FileNotFoundError), _PCCP, 404),
    ("rocrate-file", ro_crate, "export_ro_crate", _unusable_file, _ROCRATE, 422),
    ("rocrate-link", ro_crate, "export_ro_crate", _plain(CapsuleLinkError), _ROCRATE, 422),
    ("rocrate-moved", ro_crate, "export_ro_crate", _plain(CapsuleRootChangedError),
     _ROCRATE, 422),
    ("rocrate-name", ro_crate, "export_ro_crate", _plain(ro_crate.RoCrateReservedNameError),
     _ROCRATE, 422),
    ("rocrate-other", ro_crate, "export_ro_crate", _plain(RuntimeError), _ROCRATE, 500),
    ("export-seal", bundle.EvidenceBundleBuilder, "build", _bad_seal, _EXPORT, 409),
    ("export-unsealed", bundle.EvidenceBundleBuilder, "build", _no_seal, _EXPORT, 409),
    ("export-skips", bundle.EvidenceBundleBuilder, "build", _plain(bundle.UnsafeSkipsError),
     _EXPORT, 409),
    ("export-invalid", bundle.EvidenceBundleBuilder, "build",
     _plain(bundle.CapsuleValidationError), _EXPORT, 422),
    ("export-link", bundle.EvidenceBundleBuilder, "build",
     _plain(bundle.CapsuleSymlinkError), _EXPORT, 422),
    ("cart-policy", bundle.CapsuleSetBundleBuilder, "build", _plain(PolicyDeniedError),
     _CART, 403),
    ("cart-seal", bundle.CapsuleSetBundleBuilder, "build", _bad_seal, _CART, 409),
    ("cart-skips", bundle.CapsuleSetBundleBuilder, "build", _plain(bundle.UnsafeSkipsError),
     _CART, 409),
    ("cart-invalid", bundle.CapsuleSetBundleBuilder, "build",
     _plain(bundle.CapsuleValidationError), _CART, 422),
    ("detail-trust", evidence_verify, "load_trusted_public_keys",
     _plain(bundle_verify.TrustedKeysError), _DETAIL, 500),
    ("detail-bundle", evidence_verify, "open_bundle", _plain(CapsuleSpecialFileError),
     _DETAIL, 422),
    ("detail-large", evidence_verify.BundleVerdictCache, "snapshot_verdict",
     _plain(bundle_verify.BundleTooLargeError), _DETAIL, 413),
    ("download-bundle", evidence_verify, "open_bundle", _plain(CapsuleSpecialFileError),
     _DOWNLOAD, 422),
    ("verify-bundle", evidence_verify, "verify_bundle_file", _plain(zipfile.BadZipFile),
     _VERIFY, 422),
    ("verify-large", evidence_verify, "verify_bundle_file",
     _plain(bundle_verify.BundleTooLargeError), _VERIFY, 413),
]


@pytest.mark.parametrize(
    ("target", "name", "make", "request_", "status"),
    [case[1:] for case in _RAISES],
    ids=[case[0] for case in _RAISES],
)
def test_a_refusal_repeats_nothing_that_was_raised(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    target: Any,
    name: str,
    make: Callable[[Env], Exception],
    request_: tuple[str, str, Any],
    status: int,
) -> None:
    home = env.evidence.parent
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(home / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(home / "chained-audit.jsonl"))
    if name == "load_trusted_public_keys":
        (home / "evidence-trusted-keys.pem").write_text("x\n")
    _capsule(env)
    (env.evidence / "b1.zip").write_bytes(b"PK")
    error = make(env)

    def _raise(*args: object, **kwargs: object) -> None:
        raise error

    monkeypatch.setattr(target, name, _raise)
    method, path, body = request_

    with caplog.at_level(logging.WARNING):
        r = env.client.request(method, path, headers=HEADERS, json=body)

    assert r.status_code == status, r.text
    assert str(env.root) not in r.text
    assert "SENTINEL-DETAIL" not in r.text
    assert "error ref " in r.json()["detail"]
    # The log keeps the detail. Its redactor may mask the word after "...Key...:".
    detail = str(error)
    kept = "SENTINEL-DETAIL" if "SENTINEL-DETAIL" in detail else str(env.capsules)
    assert kept in caplog.text


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"output_path": "/etc/nova-x.zip"}, 403),
        ({"output_path": "a\x00b"}, 400),
        ({"key_path": "exports/absent-key"}, 400),
    ],
)
def test_a_refused_request_path_names_no_server_directory(
    env: Env, body: dict[str, str], status: int
) -> None:
    _capsule(env)

    r = env.client.post("/api/evidence/r1", headers=HEADERS, json={"confirmed": True, **body})

    assert r.status_code == status, r.text
    assert str(env.root) not in r.text
