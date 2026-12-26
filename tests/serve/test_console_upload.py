"""The console's upload checks: what each answers, refuses, bounds, records and never keeps."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from _client_paths import MARK, watched

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from cryptography.hazmat.primitives.asymmetric.ed25519 import (  # noqa: E402
    Ed25519PrivateKey,
)
from cryptography.hazmat.primitives.serialization import (  # noqa: E402
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from fastapi.testclient import TestClient  # noqa: E402
from pydantic import BaseModel  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from novafabric.a2a.card import build_facet  # noqa: E402
from novafabric.assure.attestation import record_run  # noqa: E402
from novafabric.assure.impact import report_of_document  # noqa: E402
from novafabric.cli.main import app as nova  # noqa: E402
from novafabric.eval.integrity.dataset_version import (  # noqa: E402
    DatasetVersionEntry,
    parse_chain,
    sign_entry,
    verify_chain,
)
from novafabric.interop.passport import build_passport  # noqa: E402
from novafabric.replay.equivalence import MatchMode  # noqa: E402
from novafabric.replay.equivalence.record import (  # noqa: E402
    equivalence_record,
    trajectory_calls,
)
from novafabric.serve import console_upload, mutation_audit, token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.authz import Scope, required_scope  # noqa: E402
from novafabric.serve.console_read import OPERATIONS, Answer  # noqa: E402
from novafabric.serve.console_upload import (  # noqa: E402
    UPLOAD_OPERATIONS,
    UploadOperation,
    upload_index,
)
from novafabric.serve.routers import console_upload as console_upload_routes  # noqa: E402

TOKEN = "t" * 32
SIGNER = Ed25519PrivateKey.from_private_bytes(b"\x07" * 32)
PUBLIC_PEM = (
    SIGNER.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode()
)
PRIVATE_PEM = SIGNER.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()).decode()
#: Text of an uploaded document that must reach no log and no store.
CANARY = "zebra-canary-7f31"
_DIGEST = "sha256:" + "a" * 64


def _json(value: object) -> bytes:
    return json.dumps(value).encode()


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def _a2a() -> bytes:
    card = {"name": CANARY, "url": "https://agent.example/a2a", "version": "1", "skills": []}
    return _json(build_facet(card).model_dump(exclude_none=True))


def _window() -> bytes:
    return _json({"metric": CANARY, "baseline": [1] * 60, "window": [1, 0] * 30})


def _corpus() -> bytes:
    runs = [
        {"baseline_id": CANARY, "equivalent": False, "distance": 0.5},
        {"baseline_id": "b2", "equivalent": True, "tokens_before": 10, "tokens_after": 12},
        {"baseline_id": "b3"},
    ]
    return _json({"from_model": "m1", "to_model": "m2", "runs": runs})


def _attestation() -> bytes:
    record = record_run(CANARY, ran_at="2026-07-01T00:00:00Z", cadence_seconds=60)
    return _json(record.model_dump())


def _passport() -> bytes:
    passport = build_passport(agent_ref=CANARY, present={"identity": "sha256:aa"})
    return _json(passport.model_dump(mode="json"))


def _server_card() -> bytes:
    return _json(
        {
            "schemaVersion": "1",
            "name": CANARY,
            "description": "a server",
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "auth": {"type": "bearer"},
        }
    )


def _chain() -> bytes:
    first = DatasetVersionEntry(
        version="v1",
        dataset_hash=_DIGEST,
        split_hash=_DIGEST,
        effective_at="2026-01-01T00:00:00Z",
    )
    second = first.model_copy(
        update={"version": CANARY, "supersedes": "v1", "effective_at": "2026-02-01T00:00:00Z"}
    )
    entries = [sign_entry(entry, SIGNER, "k1") for entry in (first, second)]
    return _json([entry.model_dump(mode="json") for entry in entries])


def _calls(*names: str) -> bytes:
    return _json([{"name": name, "arguments": {"q": CANARY}} for name in names])


def _sla() -> bytes:
    terms = {"metric": "availability", "operator": "gte", "threshold": 99.9, "window": "30d"}
    return _json({**terms, "unit": CANARY})


def _exclusions() -> bytes:
    return _json({"exclusions": [{"exclusion_id": CANARY, "fact_markers": ["genai_output"]}]})


def _facts() -> bytes:
    facts = [{"fact_ref": _DIGEST, "marker": "genai_output"}]
    return _json({"trigger_facts": [*facts, {"fact_ref": _DIGEST, "marker": CANARY}]})


#: For each operation: its files (parameter -> bytes) and its other parameters.
CASES: dict[str, tuple[dict[str, bytes], dict[str, Any]]] = {
    "a2a-card.verify": ({"facet": _a2a()}, {}),
    "assure-alarm.check": ({"window": _window()}, {}),
    "assure-impact.report": ({"corpus": _corpus()}, {"worst": 3}),
    "assure-run.check": ({"attestation": _attestation()}, {"now": "2026-07-02T00:00:00Z"}),
    "passport.verify": ({"document": _passport()}, {}),
    "mcp.card.validate": ({"card": _server_card()}, {}),
    "eval.dataset-version.verify": ({"chain": _chain()}, {"public_key": PUBLIC_PEM}),
    "replay-equivalence.check": (
        {"baseline": _calls("search", "read"), "replay": _calls("search")},
        {"mode": "edit"},
    ),
    "insurance.sla.verify": ({"sla": _sla()}, {"observed": "99.2"}),
    "insurance.coverage.check": (
        {"exclusions": _exclusions(), "facts": _facts()},
        {"event_kind": "erroneous_output"},
    ),
}


def _body(op_id: str, **changed: Any) -> dict[str, Any]:
    files, params = CASES[op_id]
    return {**{name: _b64(raw) for name, raw in files.items()}, **params, **changed}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home, project = tmp_path / "home", tmp_path / "project"
    home.mkdir()
    project.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home / "nova"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    monkeypatch.chdir(project)
    return home


def _client(tmp_path: Path, *, enabled: bool = True, token: str | None = TOKEN) -> TestClient:
    capsules = tmp_path / "capsules"
    capsules.mkdir(exist_ok=True)
    app = create_app(token=TOKEN, capsule_dir=capsules, console_read_enabled=enabled)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    # A server with a token answers to a loopback host name, not to TestClient's default.
    return TestClient(
        app, base_url="http://127.0.0.1", headers=headers, raise_server_exceptions=False
    )


@pytest.fixture
def client(home: Path, tmp_path: Path) -> TestClient:
    return _client(tmp_path)


def _post(client: TestClient, op_id: str, body: object = None, **headers: str) -> Any:
    path = UPLOAD_OPERATIONS[op_id].path
    if isinstance(body, bytes):
        return client.post(
            path, content=body, headers={"Content-Type": "application/json", **headers}
        )
    return client.post(path, json=_body(op_id) if body is None else body, headers=headers)


def _records(tmp_path: Path) -> list[dict[str, Any]]:
    log = tmp_path / "audit.jsonl"
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _tree(root: Path, *, skip: Path) -> dict[str, str]:
    return {
        str(path): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.name.startswith(skip.name)
    }


# ---------------------------------------------------------------------------
# The same answer as the command
# ---------------------------------------------------------------------------


def _command(op_id: str, tmp_path: Path) -> Any:
    """What the operation's command prints with JSON output for the same files."""
    files, params = CASES[op_id]
    paths = {}
    for name, raw in files.items():
        path = tmp_path / f"cli-{name}.json"
        path.write_bytes(raw)
        paths[name] = str(path)
    run = tmp_path / "cli-run"
    run.mkdir(exist_ok=True)
    (run / "capsule.yaml").write_text("run_id: cli-run\n", encoding="utf-8")
    key = tmp_path / "signer.pub"
    key.write_text(PUBLIC_PEM, encoding="ascii")
    arguments = {
        "a2a-card.verify": lambda: ["a2a-card", "verify", "--facet", paths["facet"]],
        "assure-alarm.check": lambda: ["assure-alarm", "check", "--window", paths["window"]],
        "assure-impact.report": lambda: [
            "assure-impact", "report", "--corpus", paths["corpus"], "--worst", "3",
        ],
        "assure-run.check": lambda: [
            "assure-run", "check", "--attestation", paths["attestation"], "--now", params["now"],
        ],
        "passport.verify": lambda: ["passport", "verify", paths["document"], "--json"],
        "mcp.card.validate": lambda: ["mcp", "card", "validate", paths["card"], "--json"],
        "eval.dataset-version.verify": lambda: [
            "eval", "dataset-version", "verify", paths["chain"], "--json",
            "--public-key", str(key),
        ],
        "replay-equivalence.check": lambda: [
            "replay-equivalence", "check", "--baseline", paths["baseline"],
            "--replay", paths["replay"], "--mode", "edit",
        ],
        "insurance.sla.verify": lambda: [
            "insurance", "sla", "verify", "--capsule", str(run), "--sla", paths["sla"],
            "--observed", "99.2", "--json",
        ],
        "insurance.coverage.check": lambda: [
            "insurance", "coverage", "check", "--capsule", str(run),
            "--exclusions", paths["exclusions"], "--facts", paths["facts"],
            "--event-kind", "erroneous_output", "--json",
        ],
    }[op_id]()
    done = CliRunner().invoke(nova, arguments)
    assert done.exit_code in (0, 1, 3, 4), done.output
    printed = json.loads(done.stdout)
    printed.pop("capsule_path", None)
    return printed


def test_the_registry_holds_the_ten_commands_that_read_no_store() -> None:
    unbound = {op.id: op for op in UPLOAD_OPERATIONS.values() if not op.stores}
    assert sorted(unbound) == sorted(CASES)
    assert {op.command for op in unbound.values()} == {
        "nova " + op_id.replace(".", " ") for op_id in CASES
    }


@pytest.mark.parametrize("op_id", sorted(CASES))
def test_it_answers_what_the_command_prints(
    client: TestClient, tmp_path: Path, op_id: str
) -> None:
    response = _post(client, op_id)

    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer["operation"] == op_id
    assert answer["truncated"] is False
    assert answer["result"] == _command(op_id, tmp_path)


@pytest.mark.parametrize("op_id", sorted(CASES))
def test_it_changes_no_file_but_the_audit_log(
    client: TestClient, tmp_path: Path, op_id: str
) -> None:
    _post(client, op_id)  # whatever is created once exists now
    before = _tree(tmp_path, skip=tmp_path / "audit.jsonl")

    assert _post(client, op_id).status_code == 200
    assert _tree(tmp_path, skip=tmp_path / "audit.jsonl") == before


@pytest.mark.parametrize("op_id", sorted(CASES))
def test_nothing_uploaded_reaches_the_audit_log_or_the_server_log(
    client: TestClient, tmp_path: Path, caplog: pytest.LogCaptureFixture, op_id: str
) -> None:
    caplog.set_level(logging.DEBUG)
    files, _ = CASES[op_id]

    assert _post(client, op_id).status_code == 200

    record = _records(tmp_path)[-1]
    assert record["action"] == "console_upload_check"
    assert record["result"] == "ok"
    assert record["args"] == {
        "operation": op_id,
        "files": {
            name: {"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
            for name, raw in files.items()
        },
    }
    for text in ((tmp_path / "audit.jsonl").read_text(encoding="utf-8"), caplog.text):
        assert CANARY not in text
        assert "PUBLIC KEY" not in text
        for raw in files.values():
            assert _b64(raw)[:40] not in text


@pytest.mark.parametrize("op_id", sorted(CASES))
def test_a_key_that_may_read_may_run_it(home: Path, tmp_path: Path, op_id: str) -> None:
    op = UPLOAD_OPERATIONS[op_id]
    assert required_scope("POST", op.path) is op.scope is Scope.read
    assert _post(_client(tmp_path, token=None), op_id).status_code == 401
    secret = "issued-read-" + "k" * 20
    token_store.issue("reader", secret, "read")
    assert _post(_client(tmp_path, token=secret), op_id).status_code == 200


def test_the_flag_off_mounts_nothing_and_lists_nothing(home: Path, tmp_path: Path) -> None:
    off = _client(tmp_path, enabled=False)
    listed = off.get("/api/version").json()["capabilities"]
    for op in UPLOAD_OPERATIONS.values():
        assert op.capability not in listed
        assert off.post(op.path, json={}).status_code in (404, 405)
    listed = _client(tmp_path).get("/api/version").json()["capabilities"]
    assert {op.capability for op in UPLOAD_OPERATIONS.values()} <= set(listed)


# ---------------------------------------------------------------------------
# What is refused
# ---------------------------------------------------------------------------

_BAD_DOCUMENTS = {
    "nested": b"[" * 600 + b"]" * 600,
    "very nested": b"[" * 60_000,
    "not utf-8": b'{"a": "\xff' + CANARY.encode() + b'"}',
    "a repeated key": f'{{"a": 1, "a": "{CANARY}"}}'.encode(),
    "NaN": f'{{"a": NaN, "b": "{CANARY}"}}'.encode(),
    "a float past the range": f'{{"a": 1e999, "b": "{CANARY}"}}'.encode(),
    "a lone surrogate": f'{{"a": "\\ud800{CANARY}"}}'.encode(),
    "not JSON": f"{CANARY}: [".encode(),
    "another shape": _json({"unexpected": CANARY}),
}


@pytest.mark.parametrize("name", sorted(_BAD_DOCUMENTS))
@pytest.mark.parametrize("op_id", sorted(CASES))
def test_a_bad_document_is_a_fixed_refusal(
    client: TestClient, tmp_path: Path, caplog: pytest.LogCaptureFixture, op_id: str, name: str
) -> None:
    caplog.set_level(logging.DEBUG)
    first = sorted(CASES[op_id][0])[0]

    response = _post(client, op_id, _body(op_id, **{first: _b64(_BAD_DOCUMENTS[name])}))

    if op_id == "mcp.card.validate" and name == "another shape":
        assert response.json()["result"]["valid"] is False  # that is its answer
    else:
        assert response.status_code == 422, response.text
    assert CANARY not in response.text
    assert CANARY not in caplog.text
    assert CANARY not in (tmp_path / "audit.jsonl").read_text(encoding="utf-8")


@pytest.mark.parametrize("op_id", sorted(CASES))
def test_a_file_over_its_cap_is_refused(client: TestClient, op_id: str) -> None:
    op = UPLOAD_OPERATIONS[op_id]
    for name, cap in op.files.items():
        over = b" " * cap + b"{}"
        response = _post(client, op_id, _body(op_id, **{name: _b64(over)}))
        assert response.status_code == 413, response.text


@pytest.mark.parametrize("op_id", sorted(CASES))
def test_a_body_over_the_route_cap_is_refused_before_it_is_read_whole(
    client: TestClient, op_id: str
) -> None:
    cap = UPLOAD_OPERATIONS[op_id].body_cap
    assert cap < 2 * 1024 * 1024
    response = _post(client, op_id, b'{"x": "' + b"a" * cap + b'"}')
    assert response.status_code == 413


def test_two_trajectories_share_one_cap(client: TestClient) -> None:
    half = _json([{"name": "a", "arguments": {"q": "x" * 40_000}}])
    body = _body("replay-equivalence.check", baseline=_b64(half), replay=_b64(half))
    assert _post(client, "replay-equivalence.check", body).status_code == 413


@pytest.mark.parametrize(
    "parameter", ["run_id", "capsule", "path", "write", "identity", "key", "url", "out"]
)
@pytest.mark.parametrize("op_id", sorted(CASES))
def test_no_other_parameter_is_taken_and_none_is_repeated(
    client: TestClient, op_id: str, parameter: str
) -> None:
    for value in ("../../etc/passwd", "/etc/passwd", "~/.ssh/id_ed25519"):
        response = _post(client, op_id, _body(op_id, **{parameter: value}))
        assert response.status_code == 422
        assert value not in response.text


@pytest.mark.parametrize("op_id", sorted(CASES))
def test_a_path_or_a_url_is_not_a_file(client: TestClient, op_id: str) -> None:
    first = sorted(CASES[op_id][0])[0]
    for value in ("../card.json", "/etc/passwd", "https://example.com/card.json"):
        response = _post(client, op_id, _body(op_id, **{first: value}))
        assert response.status_code == 422, response.text
        assert value not in response.text


def test_a_refused_parameter_names_the_field_only(client: TestClient) -> None:
    response = _post(client, "assure-impact.report", _body("assure-impact.report", worst=101))
    assert response.status_code == 422
    assert "worst" in response.json()["detail"]
    assert "101" not in response.text
    response = _post(
        client, "assure-run.check", _body("assure-run.check", now=CANARY)
    )
    assert response.status_code == 422 and CANARY not in response.text
    body = _body("a2a-card.verify")
    del body["facet"]
    assert "facet" in _post(client, "a2a-card.verify", body).json()["detail"]


@pytest.mark.parametrize("body", [b"[]", b"null", b'{"a": NaN}', b"\xff", b"[" * 100_000])
def test_a_request_that_is_not_an_object_is_refused(client: TestClient, body: bytes) -> None:
    assert _post(client, "a2a-card.verify", body).status_code == 422


def test_an_encoded_or_untyped_body_is_refused(client: TestClient) -> None:
    body = _json(_body("a2a-card.verify"))
    encoded = _post(client, "a2a-card.verify", body, **{"Content-Encoding": "gzip"})
    assert encoded.status_code == 415
    path = UPLOAD_OPERATIONS["a2a-card.verify"].path
    for kind in ("text/plain", "multipart/form-data; boundary=x"):
        assert client.post(path, content=body, headers={"Content-Type": kind}).status_code == 415


@pytest.mark.parametrize("op_id", sorted(CASES))
def test_a_private_key_is_refused_and_not_repeated(
    client: TestClient, tmp_path: Path, caplog: pytest.LogCaptureFixture, op_id: str
) -> None:
    caplog.set_level(logging.DEBUG)
    first = sorted(CASES[op_id][0])[0]

    response = _post(client, op_id, _body(op_id, **{first: _b64(_json({"k": PRIVATE_PEM}))}))

    assert response.status_code == 422
    secret = PRIVATE_PEM.splitlines()[1]
    for text in (response.text, caplog.text, (tmp_path / "audit.jsonl").read_text("utf-8")):
        assert secret not in text


@pytest.mark.parametrize(
    "document",
    [
        rb'''{"k": "-----BEGIN PRIVATE\u0020KEY-----"}''',
        rb'''{"-----BEGIN PRIVATE\u0020KEY-----": 1}''',
    ],
    ids=["a value", "a name"],
)
@pytest.mark.parametrize("op_id", sorted(CASES))
def test_a_private_key_written_with_escapes_is_refused(
    client: TestClient, op_id: str, document: bytes
) -> None:
    assert b"PRIVATE KEY" not in document
    first = sorted(CASES[op_id][0])[0]

    response = _post(client, op_id, _body(op_id, **{first: _b64(document)}))

    assert response.status_code == 422, response.text
    assert response.json()["detail"] == f"{op_id}: a private key is not taken here"


def test_a_private_key_in_a_text_parameter_is_refused(client: TestClient) -> None:
    body = _body("eval.dataset-version.verify", ref=PRIVATE_PEM[:200])
    response = _post(client, "eval.dataset-version.verify", body)
    assert response.status_code == 422
    assert PRIVATE_PEM.splitlines()[1] not in response.text


def test_the_public_key_field_takes_a_public_key_only(
    client: TestClient, tmp_path: Path
) -> None:
    for value in (PRIVATE_PEM, PUBLIC_PEM + PRIVATE_PEM, "not a key", "A" * 5000):
        response = _post(
            client,
            "eval.dataset-version.verify",
            _body("eval.dataset-version.verify", public_key=value),
        )
        assert response.status_code == 422, response.text
        assert PRIVATE_PEM.splitlines()[1] not in response.text
    assert PRIVATE_PEM.splitlines()[1] not in (tmp_path / "audit.jsonl").read_text("utf-8")


# ---------------------------------------------------------------------------
# No verdict without a check
# ---------------------------------------------------------------------------


def test_the_key_is_named_and_not_called_trusted(client: TestClient) -> None:
    warnings = _post(client, "eval.dataset-version.verify").json()["warnings"]
    assert any("the key you supplied (sha256:" in text for text in warnings)
    assert not any("trusted" in text or "PASS" in text for text in warnings)


def test_a_chain_without_a_key_is_not_verified(client: TestClient) -> None:
    body = _body("eval.dataset-version.verify")
    del body["public_key"]
    result = _post(client, "eval.dataset-version.verify", body).json()["result"]
    assert result["status"] == "unverified" and result["signatures_checked"] is False


def test_findings_past_the_row_limit_are_cut(client: TestClient) -> None:
    entry = json.loads(_chain())[0]
    body = _body("eval.dataset-version.verify", chain=_b64(_json([entry] * 700)))
    answer = _post(client, "eval.dataset-version.verify", body).json()
    assert answer["truncated"] is True
    assert len(answer["result"]["findings"]) == 500
    assert answer["result"]["status"] == "failed"


def test_an_empty_comparison_is_refused(client: TestClient) -> None:
    empty = _b64(b"[]")
    body = _body("replay-equivalence.check", baseline=empty, replay=empty)
    response = _post(client, "replay-equivalence.check", body)
    assert response.status_code == 422 and "nothing to compare" in response.json()["detail"]
    body = _body("insurance.coverage.check", exclusions=_b64(b"{}"), facts=_b64(b"{}"))
    response = _post(client, "insurance.coverage.check", body)
    assert response.status_code == 422 and "nothing to compare" in response.json()["detail"]


def test_a_corpus_nobody_judged_says_so(client: TestClient) -> None:
    corpus = {"from_model": "a", "to_model": "b", "runs": [{"baseline_id": "x"}]}
    body = _body("assure-impact.report", corpus=_b64(_json(corpus)))
    answer = _post(client, "assure-impact.report", body).json()
    assert answer["result"]["inconclusive"] == 1
    assert any("no run was judged" in text for text in answer["warnings"])


@pytest.mark.parametrize(
    ("op_id", "name", "document"),
    [
        ("assure-impact.report", "corpus", {"from_model": "a", "to_model": "b", "runs": 5001}),
        ("assure-alarm.check", "window", {"baseline": [1], "window": 10_001}),
        ("replay-equivalence.check", "baseline", 1001),
        ("passport.verify", "document", {"components": 65}),
    ],
)
def test_the_item_counts_are_capped(
    client: TestClient, op_id: str, name: str, document: Any
) -> None:
    if op_id == "assure-impact.report":
        document["runs"] = [{"baseline_id": "x"}] * document["runs"]
    elif op_id == "assure-alarm.check":
        document["window"] = [1] * document["window"]
    elif op_id == "replay-equivalence.check":
        document = [{"name": "a"}] * document
    else:
        entry = {"name": "identity", "state": "absent"}
        document = {"agent_ref": "a", "status": "red", "components": [entry] * 65}
    response = _post(client, op_id, _body(op_id, **{name: _b64(_json(document))}))
    assert response.status_code in (413, 422), response.text


def test_an_invalid_server_card_is_an_answer_that_repeats_no_value(client: TestClient) -> None:
    card = json.loads(_server_card())
    card["auth"] = {"type": {"nested": CANARY}}
    card["name"] = "n"
    response = _post(client, "mcp.card.validate", _body("mcp.card.validate", card=_b64(_json(card))))
    assert response.status_code == 200
    assert response.json()["result"] == {
        "valid": False,
        "problem": "Server Card field(s) do not have the required type: auth",
    }
    assert CANARY not in response.text


# ---------------------------------------------------------------------------
# No path or URL of the client is followed
# ---------------------------------------------------------------------------

#: The parameters that are not a file, of each operation. None of them may name a place:
#: a new one is added here only after it was looked at.
_OTHER_PARAMETERS: dict[str, set[str]] = {
    "a2a-card.verify": set(),
    "assure-alarm.check": {"drift_flags", "p0", "p1"},
    "assure-impact.report": {"worst"},
    "assure-run.check": {"now"},
    "passport.verify": set(),
    "mcp.card.validate": set(),
    "eval.dataset-version.verify": {"ref", "public_key"},
    "replay-equivalence.check": {"mode", "tolerance", "rule", "commutable", "idempotent"},
    "insurance.sla.verify": {"observed", "evidence_ref"},
    "insurance.coverage.check": {"event_kind"},
}
@pytest.mark.parametrize("op_id", sorted(CASES))
def test_no_parameter_of_it_names_a_place(op_id: str) -> None:
    op = UPLOAD_OPERATIONS[op_id]
    assert set(op.params.model_fields) - set(op.files) == _OTHER_PARAMETERS[op_id]


@pytest.mark.parametrize("kind", ["path", "file-url", "url"])
@pytest.mark.parametrize("op_id", sorted(CASES))
def test_a_path_or_a_url_the_client_writes_is_not_followed(
    client: TestClient, tmp_path: Path, op_id: str, kind: str
) -> None:
    secret = tmp_path / f"{MARK}.json"
    secret.write_text(CANARY + "-inside", encoding="utf-8")
    value = {
        "path": str(secret),
        "file-url": secret.as_uri(),
        "url": f"https://{MARK}.invalid/card.json",
    }[kind]
    files, _ = CASES[op_id]
    documents = {
        name: _b64(
            raw.replace(CANARY.encode(), value.encode()).replace(
                b"https://agent.example/a2a", value.encode()
            )
        )
        for name, raw in files.items()
    }
    if op_id == "mcp.card.validate":
        card = json.loads(_server_card())
        card["auth"] = {"type": "oidc", "issuer": value}
        card["endpoints"] = [{"transport": "streamable-http", "url": value}]
        documents = {"card": _b64(_json(card))}
    for name, sent in documents.items():
        assert MARK.encode() in base64.b64decode(sent), f"{name} names no place"
    bodies = [_body(op_id, **documents)]
    for name in sorted(_OTHER_PARAMETERS[op_id]):
        for written in (value, [value]):
            bodies.append(_body(op_id, **{name: written}))

    with watched() as openings:
        for body in bodies:
            response = _post(client, op_id, body)
            assert response.status_code in (200, 422), response.text
            assert CANARY + "-inside" not in response.text

        assert openings == []
        secret.read_bytes()  # the watch does see an open
        assert openings == ["open"]


# ---------------------------------------------------------------------------
# Item counts
# ---------------------------------------------------------------------------

_TOO_MANY = "holds more than 10000 items"


@pytest.mark.parametrize("op_id", sorted(CASES))
def test_no_list_of_a_file_holds_more_than_ten_thousand_items(
    client: TestClient, op_id: str
) -> None:
    for name in UPLOAD_OPERATIONS[op_id].files:
        body = _body(op_id, **{name: _b64(_json({"a": [{"b": [0] * 10_001}]}))})
        response = _post(client, op_id, body)
        assert response.status_code == 413, response.text
        assert _TOO_MANY in response.json()["detail"]
        # One less is read: whatever refuses it then, the count does not.
        body = _body(op_id, **{name: _b64(_json({"a": [{"b": [0] * 10_000}]}))})
        assert _TOO_MANY not in _post(client, op_id, body).text


def test_an_object_of_a_file_holds_at_most_ten_thousand_keys(client: TestClient) -> None:
    corpus = {str(n): 0 for n in range(10_001)}
    body = _body("assure-impact.report", corpus=_b64(_json(corpus)))
    response = _post(client, "assure-impact.report", body)
    assert response.status_code == 413 and _TOO_MANY in response.json()["detail"]


def test_a_chain_of_more_than_ten_thousand_entries_is_refused(client: TestClient) -> None:
    body = _body("eval.dataset-version.verify", chain=_b64(_json([{}] * 10_001)))
    response = _post(client, "eval.dataset-version.verify", body)
    assert response.status_code == 413, response.text
    assert _TOO_MANY in response.json()["detail"]
    body = _body("eval.dataset-version.verify", chain=_b64(_json([{}] * 10_000)))
    assert _post(client, "eval.dataset-version.verify", body).status_code == 422


def test_a_parameter_over_the_item_count_is_refused_and_is_no_failure(
    client: TestClient,
) -> None:
    body = _body("replay-equivalence.check", commutable=["a"] * 10_001)
    response = _post(client, "replay-equivalence.check", body)
    assert response.status_code == 413, response.text
    assert _TOO_MANY in response.json()["detail"]


# ---------------------------------------------------------------------------
# What is said of the key
# ---------------------------------------------------------------------------


def _fingerprint(key: Ed25519PrivateKey) -> str:
    raw = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return f"sha256:{hashlib.sha256(raw).hexdigest()}"


def test_a_chain_signed_by_the_key_is_said_to_match_it(client: TestClient) -> None:
    warnings = _post(client, "eval.dataset-version.verify").json()["warnings"]
    assert warnings == [
        "every signature matches the key you supplied "
        f"({_fingerprint(SIGNER)}); who holds it is not checked"
    ]


@pytest.mark.parametrize("entries", ["another key", "unsigned", "none"])
def test_a_chain_is_not_said_to_match_a_key_it_does_not(
    client: TestClient, entries: str
) -> None:
    other = Ed25519PrivateKey.from_private_bytes(b"\x08" * 32)
    pem = other.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    changed: dict[str, Any] = {"public_key": pem.decode()}
    signer = other
    if entries != "another key":
        chain = json.loads(_chain())
        del chain[1]["sig"]
        changed = {"chain": _b64(_json(chain if entries == "unsigned" else []))}
        signer = SIGNER

    body = _body("eval.dataset-version.verify", **changed)
    answer = _post(client, "eval.dataset-version.verify", body).json()

    assert answer["result"]["status"] == "failed"
    assert not any("matches the key you supplied" in text for text in answer["warnings"])
    assert any(
        f"not shown to be signed by the key you supplied ({_fingerprint(signer)})" in text
        for text in answer["warnings"]
    )


# ---------------------------------------------------------------------------
# Slots, time and failures
# ---------------------------------------------------------------------------


def _swapped(monkeypatch: pytest.MonkeyPatch, **changes: Any) -> None:
    op = UPLOAD_OPERATIONS["a2a-card.verify"]
    monkeypatch.setitem(UPLOAD_OPERATIONS, op.id, replace(op, **changes))


def test_two_uploads_at_a_time_and_the_third_is_told_to_wait(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release, inside = threading.Event(), threading.Semaphore(0)

    def slow(files: Any, params: Any, check: Any) -> Answer:
        inside.release()
        release.wait(30)
        return Answer({})

    _swapped(monkeypatch, run=slow)
    client = _client(tmp_path)
    codes: list[int] = []
    threads = [
        threading.Thread(target=lambda: codes.append(_post(client, "a2a-card.verify").status_code))
        for _ in range(2)
    ]
    with client:
        for thread in threads:
            thread.start()
        assert inside.acquire(timeout=30) and inside.acquire(timeout=30)
        third = _post(client, "a2a-card.verify")
        assert third.status_code == 429 and third.headers["retry-after"] == "1"
        # The console reads have their own places.
        assert client.post(OPERATIONS["view.list"].path, json={}).status_code == 200
        release.set()
        for thread in threads:
            thread.join(30)
    assert codes == [200, 200]


def test_work_over_its_time_is_stopped_at_the_next_check(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stopped = threading.Event()

    def slow(files: Any, params: Any, check: Any) -> Answer:
        try:
            while True:
                check()
                time.sleep(0.01)
        finally:
            stopped.set()

    _swapped(monkeypatch, run=slow, timeout_seconds=0.2)
    with _client(tmp_path) as client:
        assert _post(client, "a2a-card.verify").status_code == 504
        assert stopped.wait(10)


class _Stop(Exception):
    pass


def _stop() -> None:
    raise _Stop


def test_the_loops_of_the_library_look_at_the_deadline() -> None:
    entries = parse_chain(_chain())
    with pytest.raises(_Stop):
        verify_chain(entries, public_key=SIGNER.public_key(), check=_stop)
    calls = trajectory_calls(json.loads(_calls("search")))
    for mode in (MatchMode.set, MatchMode.edit):
        with pytest.raises(_Stop):
            equivalence_record(calls, calls, mode=mode, check=_stop)
    with pytest.raises(_Stop):
        report_of_document(json.loads(_corpus()), check=_stop)
    with pytest.raises(_Stop):
        console_upload.strict_json(_json([0] * 5000), check=_stop)


def test_a_failure_says_and_logs_nothing_of_the_document(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(files: Any, params: Any, check: Any) -> Answer:
        raise RuntimeError(f"/home/someone/{CANARY}")

    caplog.set_level(logging.DEBUG)
    _swapped(monkeypatch, run=broken)
    response = _post(_client(tmp_path), "a2a-card.verify")

    assert response.status_code == 500
    assert CANARY not in response.text and CANARY not in caplog.text
    assert "RuntimeError" in caplog.text
    record = _records(tmp_path)[-1]
    assert record["result"] == "error" and CANARY not in json.dumps(record)


def test_without_an_audit_log_nothing_is_checked(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    called: list[bool] = []
    _swapped(monkeypatch, run=lambda *_: called.append(True))
    (tmp_path / "audit.jsonl").mkdir()

    assert _post(_client(tmp_path), "a2a-card.verify").status_code == 503
    assert called == []


# ---------------------------------------------------------------------------
# A body that arrives in pieces
# ---------------------------------------------------------------------------


def _send_in_pieces(
    app: Any,
    path: str,
    pieces: list[bytes],
    events: list[str],
    *,
    stall: bool = False,
    leave: bool = False,
) -> int | None:
    """The status of a POST of *pieces* to *app*, or ``None`` when nothing was answered.

    *stall* never ends the body; *leave* disconnects before it ends.
    """
    pending = list(pieces)
    status: list[int] = []

    async def receive() -> dict[str, Any]:
        if not pending:
            if leave:
                return {"type": "http.disconnect"}
            await asyncio.sleep(3600)
        events.append("piece")
        piece = pending.pop(0)
        more = stall or leave or bool(pending)
        return {"type": "http.request", "body": piece, "more_body": more}

    async def send(message: Any) -> None:
        if message["type"] == "http.response.start":
            status.append(message["status"])

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"127.0.0.1"),
            (b"authorization", f"Bearer {TOKEN}".encode()),
            (b"content-type", b"application/json"),
        ],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 80),
    }

    async def run() -> None:
        async with asyncio.timeout(30):
            await app(scope, receive, send)

    asyncio.run(run())
    return status[0] if status else None


def test_nothing_is_held_for_the_audit_log_while_the_body_arrives(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[str] = []
    hold_room = mutation_audit.hold_room

    def held() -> Any:
        events.append("held")
        return hold_room()

    monkeypatch.setattr(mutation_audit, "hold_room", held)
    app = _client(tmp_path).app
    body = _json(_body("a2a-card.verify"))
    path = UPLOAD_OPERATIONS["a2a-card.verify"].path

    assert _send_in_pieces(app, path, [body[:10], body[10:]], events) == 200
    assert events == ["piece", "piece", "held"]


def test_a_body_that_stops_arriving_is_ended(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(console_upload_routes, "MAX_READ_SECONDS", 0.2)
    app = _client(tmp_path).app
    path = UPLOAD_OPERATIONS["a2a-card.verify"].path

    assert _send_in_pieces(app, path, [b"{"], [], stall=True) == 408
    assert _records(tmp_path)[-1]["result"] == "error"


def test_a_sender_that_leaves_is_recorded_and_raises_nothing(
    home: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    app = _client(tmp_path).app
    path = UPLOAD_OPERATIONS["a2a-card.verify"].path

    _send_in_pieces(app, path, [b"{"], [], leave=True)

    record = _records(tmp_path)[-1]
    assert record["result"] == "error" and "not sent whole" in record["error"]
    assert "ClientDisconnect" not in caplog.text


# ---------------------------------------------------------------------------
# What an answer says it did not check
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("side", ["baseline", "replay"])
@pytest.mark.parametrize(
    "call",
    [
        {"name": "pay", "args": {"amount": 999999}},
        {"name": "pay", "arguments": {}, "input": {"amount": 999999}},
    ],
)
def test_a_call_with_another_key_is_not_compared_as_if_it_had_none(
    client: TestClient, side: str, call: dict[str, Any]
) -> None:
    plain = _b64(_json([{"name": "pay"}]))
    body = {"baseline": plain, "replay": plain, side: _b64(_json([call]))}

    response = _post(client, "replay-equivalence.check", body)

    assert response.status_code == 422, response.text
    assert f"{side}: an entry has a key other than name and arguments" in response.text
    assert "999999" not in response.text


@pytest.mark.parametrize(
    ("op_id", "said"),
    [
        ("assure-run.check", "the attestation is not authenticated"),
        ("a2a-card.verify", "recorded in the same uploaded file"),
    ],
)
def test_an_answer_says_what_it_took_from_the_file(
    client: TestClient, op_id: str, said: str
) -> None:
    warnings = _post(client, op_id).json()["warnings"]
    assert any(said in warning for warning in warnings), warnings

# ---------------------------------------------------------------------------
# The registry
# ---------------------------------------------------------------------------


def _operation(**changes: Any) -> UploadOperation:
    return replace(UPLOAD_OPERATIONS["a2a-card.verify"], **changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"scope": None},
        {"scope": Scope.public},
        {"files": {}},
        {"files": {"absent": 1}},
        {"files": {"facet": 0}},
        {"timeout_seconds": 0},
        {"stores": ("capsule_dir",)},
        {"slug": "Bad Slug"},
        {"slug": "label-get"},
    ],
)
def test_the_registry_refuses_an_unsafe_entry(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        upload_index([_operation(**changes)])


def test_the_registry_refuses_an_open_model_and_a_repeat() -> None:
    class Open(BaseModel):
        facet: str

    with pytest.raises(ValueError):
        upload_index([_operation(params=Open)])
    with pytest.raises(ValueError):
        upload_index([_operation(), _operation()])


def test_these_uploads_read_no_store_and_two_run_at_a_time() -> None:
    assert all(UPLOAD_OPERATIONS[op_id].stores == () for op_id in CASES)
    assert console_upload_routes.MAX_UPLOADS_IN_PROGRESS == 2


@pytest.fixture(autouse=True)
def _no_live_state(home: Path) -> Iterator[None]:
    yield
