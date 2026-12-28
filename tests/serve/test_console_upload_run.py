"""The console's upload checks that also read one run of the server's capsule directory."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import socket
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from _client_paths import MARK, watched

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from novafabric.assure.baseline import baseline_run_from_capsule, pin_baseline  # noqa: E402
from novafabric.cli.main import app as nova  # noqa: E402
from novafabric.eval.integrity.suite_chain import (  # noqa: E402
    SuiteChainDocumentError,
    SuiteProvenance,
    provenance_of_bytes,
    verify_suite_chain,
)
from novafabric.evidence.intoto import (  # noqa: E402
    DSSE_PAYLOAD_TYPE,
    dsse_sign,
    dsse_sign_payload,
)
from novafabric.evidence.runai import derive_runai_evidence  # noqa: E402
from novafabric.evidence.signing import LocalSigner, generate_keypair  # noqa: E402
from novafabric.safetycase import verifier  # noqa: E402
from novafabric.safetycase.compiler import SafetyCaseCompiler  # noqa: E402
from novafabric.safetycase.models import BackingState, Evidence, SafetyCase  # noqa: E402
from novafabric.safetycase.verifier import verify_exit_code, verify_safety_case  # noqa: E402
from novafabric.serve import console_upload  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.authz import Scope, required_scope  # noqa: E402
from novafabric.serve.console_upload import UPLOAD_OPERATIONS  # noqa: E402
from novafabric.serve.tenancy import STORE_TENANCY  # noqa: E402

TOKEN = "t" * 32
RUN_ID = "01HXAY7M5JZ8R7K4P9DPBYK2WX"
OTHER_ID = "01HXAY7M5JZ8R7K4P9DPBYK2WY"
CANARY = "zebra-canary-9c02"
FIXTURES = Path(__file__).parent.parent / "fixtures"
RUNAI_SCOPE: dict[str, str] = {
    "source_version": "3.0",
    "cluster_id": "c1111111-1111-4111-8111-111111111111",
    "project_id": "4001",
    "workload_id": "a1111111-1111-4111-8111-111111111111",
    "audit_entity_type": "workload",
}
RUN_BOUND = (
    "assure-baseline.verify",
    "eval.suite-chain.verify",
    "safety-case.verify",
    "evidence.runai.verify",
)


def _json(value: object) -> bytes:
    return json.dumps(value).encode()


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


@dataclass
class _Server:
    """A capsule directory with one run, and the documents that are checked against it."""

    tmp: Path
    client: TestClient
    capsules: Path
    run: Path
    files: dict[str, dict[str, bytes]]
    params: dict[str, dict[str, Any]]

    def body(self, op_id: str, **changed: Any) -> dict[str, Any]:
        files = {name: _b64(raw) for name, raw in self.files[op_id].items()}
        return {**files, **self.params[op_id], **changed}

    def post(self, op_id: str, body: object = None) -> Any:
        path = UPLOAD_OPERATIONS[op_id].path
        return self.client.post(path, json=self.body(op_id) if body is None else body)

    def records(self) -> list[dict[str, Any]]:
        log = self.tmp / "audit.jsonl"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _make_run(capsules: Path, name: str) -> Path:
    run = capsules / name
    (run / "attestations").mkdir(parents=True)
    (run / "capsule.yaml").write_text(f"run_id: {name}\n", encoding="utf-8")
    (run / "attestations" / "reperformance.json").write_text(
        json.dumps({"run_id": name, "match": "exact", "replay_mode": "exact"})
    )
    (run / "completeness.json").write_text(json.dumps({"run_id": name, "event_counts": {"x": 1}}))
    scores = (FIXTURES / "eval-suite-chain" / "valid" / "capsule" / "scores.jsonl").read_bytes()
    (run / "scores.jsonl").write_bytes(scores)
    return run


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


@pytest.fixture
def server(home: Path, tmp_path: Path) -> _Server:
    capsules = tmp_path / "capsules"
    run = _make_run(capsules, RUN_ID)
    pin = pin_baseline(
        "base-1",
        [baseline_run_from_capsule(RUN_ID, run)],
        "goal",
        pinned_at="2026-07-01T00:00:00Z",
    )
    case = SafetyCaseCompiler().build(run, "clymer-generic-v0")
    key, _ = generate_keypair(tmp_path / "keys")
    signer = LocalSigner(key)
    workloads = (FIXTURES / "runai" / "workloads.json").read_bytes()
    audit = (FIXTURES / "runai" / "audit.json").read_bytes()
    envelope = derive_runai_evidence(
        FIXTURES / "runai" / "workloads.json",
        FIXTURES / "runai" / "audit.json",
        signer=signer,
        capsule_dir=run,
        **RUNAI_SCOPE,
    )
    files = {
        "assure-baseline.verify": {"pin": _json(pin.model_dump(exclude_none=True))},
        "eval.suite-chain.verify": {
            "document": (FIXTURES / "eval-suite-chain" / "valid" / "provenance.json").read_bytes()
        },
        "safety-case.verify": {"case": _json(case.to_record())},
        "evidence.runai.verify": {
            "statement": _json(envelope),
            "workloads": workloads,
            "audit": audit,
        },
    }
    params: dict[str, dict[str, Any]] = {op_id: {"run_id": RUN_ID} for op_id in RUN_BOUND}
    params["evidence.runai.verify"]["public_key"] = signer.public_pem.decode()
    app = create_app(token=TOKEN, capsule_dir=capsules, console_read_enabled=True)
    client = TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"Authorization": f"Bearer {TOKEN}"},
        raise_server_exceptions=False,
    )
    return _Server(tmp_path, client, capsules, run, files, params)


def _tree(root: Path, *, skip: str) -> dict[str, str]:
    return {
        str(path): hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""
        for path in sorted(root.rglob("*"))
        if not path.name.startswith(skip)
    }


def _command(server: _Server, op_id: str) -> Any:
    """What the operation's command prints with JSON output for the same files."""
    paths = {}
    for name, raw in server.files[op_id].items():
        path = server.tmp / f"cli-{name}.json"
        path.write_bytes(raw)
        paths[name] = str(path)
    run = str(server.run)
    pubkey = server.tmp / "signer.pub"
    pubkey.write_text(server.params["evidence.runai.verify"]["public_key"])
    arguments: dict[str, Callable[[], list[str]]] = {
        "assure-baseline.verify": lambda: [
            "assure-baseline", "verify", "--pin", paths["pin"], "--capsule", run, "--run", RUN_ID,
        ],
        "eval.suite-chain.verify": lambda: [
            "eval", "suite-chain", "verify", paths["document"], "--capsule", run, "--json",
        ],
        "safety-case.verify": lambda: [
            "safety-case", "verify", paths["case"], "--capsule", run, "--json",
        ],
        "evidence.runai.verify": lambda: [
            "evidence", "runai", "verify", paths["statement"], "--pubkey", str(pubkey),
            "--workloads", paths["workloads"], "--audit", paths["audit"], "--capsule", run,
            "--json",
        ],
    }
    done = CliRunner().invoke(nova, arguments[op_id]())
    assert done.exit_code in (0, 1, 3), done.output
    return json.loads(done.stdout)


# ---------------------------------------------------------------------------
# The same answer as the command
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("op_id", RUN_BOUND)
def test_it_answers_what_the_command_prints(server: _Server, op_id: str) -> None:
    response = server.post(op_id)

    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer["operation"] == op_id
    assert answer["truncated"] is False
    assert answer["result"] == _command(server, op_id)


def test_each_answer_is_the_passing_one(server: _Server) -> None:
    found = {op_id: server.post(op_id).json()["result"] for op_id in RUN_BOUND}

    assert found["assure-baseline.verify"]["matches"] is True
    assert found["eval.suite-chain.verify"]["verdict"] == "incomplete"  # no artifact root
    assert found["eval.suite-chain.verify"]["scores_walked"] == 3
    assert found["safety-case.verify"]["ok"] is True
    assert found["evidence.runai.verify"] == {"check": "consistent", "reasons": []}


@pytest.mark.parametrize("op_id", RUN_BOUND)
def test_it_changes_no_file_but_the_audit_log(server: _Server, op_id: str) -> None:
    server.post(op_id)  # whatever is created once exists now
    before = _tree(server.tmp, skip="audit.jsonl")

    assert server.post(op_id).status_code == 200
    assert _tree(server.tmp, skip="audit.jsonl") == before


@pytest.mark.parametrize("op_id", RUN_BOUND)
def test_it_uses_no_network(
    server: _Server, monkeypatch: pytest.MonkeyPatch, op_id: str
) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("network access")

    monkeypatch.setattr(socket.socket, "connect", refuse)

    assert server.post(op_id).status_code == 200


@pytest.mark.parametrize("op_id", RUN_BOUND)
def test_the_audit_log_holds_the_run_id_and_digests_and_no_content(
    server: _Server, caplog: pytest.LogCaptureFixture, op_id: str
) -> None:
    caplog.set_level(logging.DEBUG)

    assert server.post(op_id).status_code == 200

    record = server.records()[-1]
    assert record["result"] == "ok"
    assert record["args"] == {
        "operation": op_id,
        "run_id": RUN_ID,
        "files": {
            name: {"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
            for name, raw in server.files[op_id].items()
        },
    }
    log = (server.tmp / "audit.jsonl").read_text(encoding="utf-8")
    for text in (log, caplog.text):
        assert "PUBLIC KEY" not in text
        for raw in server.files[op_id].values():
            assert _b64(raw)[:40] not in text


@pytest.mark.parametrize("op_id", RUN_BOUND)
def test_no_answer_names_a_server_path(server: _Server, op_id: str) -> None:
    for name in ("completeness.json", "scores.jsonl"):
        (server.run / name).write_text("{not json\n")

    response = server.post(op_id)

    assert str(server.tmp) not in response.text


# ---------------------------------------------------------------------------
# The run is named by id only
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    ["..", "../" + RUN_ID, "/etc/passwd", "./" + RUN_ID, "a/b", "a\\b", "x" * 129, ""],
)
@pytest.mark.parametrize("op_id", RUN_BOUND)
def test_a_path_is_not_a_run_id(server: _Server, op_id: str, value: str) -> None:
    response = server.post(op_id, server.body(op_id, run_id=value))

    assert response.status_code == 422, response.text
    if len(value) > 3:
        assert value not in response.text


@pytest.mark.parametrize("op_id", RUN_BOUND)
def test_an_unknown_run_is_not_found_and_not_repeated(server: _Server, op_id: str) -> None:
    response = server.post(op_id, server.body(op_id, run_id=CANARY))

    assert response.status_code == 404, response.text
    assert CANARY not in response.text
    assert str(server.tmp) not in response.text


@pytest.mark.parametrize("op_id", RUN_BOUND)
def test_a_run_linked_from_outside_the_capsule_directory_is_refused(
    server: _Server, op_id: str
) -> None:
    outside = _make_run(server.tmp / "outside", OTHER_ID)
    (server.capsules / OTHER_ID).symlink_to(outside)

    response = server.post(op_id, server.body(op_id, run_id=OTHER_ID))

    assert response.status_code == 403, response.text
    assert str(server.tmp) not in response.text


@pytest.mark.parametrize("op_id", RUN_BOUND)
def test_a_run_holding_a_link_is_refused(server: _Server, op_id: str) -> None:
    secret = server.tmp / "secret.txt"
    secret.write_text(CANARY)
    (server.run / "linked.txt").symlink_to(secret)

    response = server.post(op_id)

    assert response.status_code == 403, response.text
    assert CANARY not in response.text
    assert "linked.txt" not in response.text


@pytest.mark.parametrize("op_id", RUN_BOUND)
def test_a_link_deeper_in_the_run_is_not_read(server: _Server, op_id: str) -> None:
    secret = server.tmp / "secret.txt"
    secret.write_text(CANARY)
    (server.run / "attestations" / "linked.txt").symlink_to(secret)

    response = server.post(op_id)

    assert response.status_code in (200, 403, 422), response.text
    assert CANARY not in response.text
    assert str(server.tmp) not in response.text


@pytest.mark.parametrize("parameter", ["capsule", "path", "write", "identity", "key", "bundle"])
@pytest.mark.parametrize("op_id", RUN_BOUND)
def test_no_other_parameter_is_taken(server: _Server, op_id: str, parameter: str) -> None:
    response = server.post(op_id, server.body(op_id, **{parameter: "/etc/passwd"}))

    assert response.status_code == 422
    assert "/etc/passwd" not in response.text


@pytest.mark.parametrize("op_id", ["assure-baseline.verify", "eval.suite-chain.verify",
                                   "safety-case.verify"])
def test_the_run_is_required(server: _Server, op_id: str) -> None:
    body = server.body(op_id)
    del body["run_id"]

    response = server.post(op_id, body)

    assert response.status_code == 422
    assert "run_id" in response.json()["detail"]


def _naming(server: _Server, op_id: str, value: str) -> dict[str, Any]:
    """The body of *op_id* with *value* written where each of its documents names a thing."""
    documents = {name: json.loads(raw) for name, raw in server.files[op_id].items()}
    changed: dict[str, Any] = {}
    if op_id == "assure-baseline.verify":
        documents["pin"]["baseline_id"] = documents["pin"]["note"] = value
    elif op_id == "eval.suite-chain.verify":
        documents["document"]["tasks"][0]["ref"] = value  # the path of the task's file
    elif op_id == "safety-case.verify":
        for node in documents["case"]["nodes"]:
            if node["node_type"] == "evidence":
                node["artifact_ref"]["path_in_bundle"] = value
        case = SafetyCase.model_validate(documents["case"]).with_case_hash()
        documents["case"] = case.to_record()
    else:
        for name, key in (("workloads", "workloads"), ("audit", "audit_logs")):
            documents[name]["note"] = value
            for row in documents[name][key]:
                row["note"] = value
            (server.tmp / f"named-{name}.json").write_bytes(_json(documents[name]))
        key_file, _ = generate_keypair(server.tmp / "named-keys")
        signer = LocalSigner(key_file)
        # Derived from the changed exports, so that the check reads them whole.
        documents["statement"] = derive_runai_evidence(
            server.tmp / "named-workloads.json",
            server.tmp / "named-audit.json",
            signer=signer,
            capsule_dir=server.run,
            **RUNAI_SCOPE,
        )
        documents["statement"]["signatures"][0]["keyid"] = value
        changed["public_key"] = signer.public_pem.decode()
    for name, document in documents.items():
        raw = _json(document)
        assert MARK.encode() in raw, f"{name} names no place"
        changed[name] = _b64(raw)
    return server.body(op_id, **changed)


@pytest.mark.parametrize("kind", ["path", "file-url", "url"])
@pytest.mark.parametrize("op_id", RUN_BOUND)
def test_a_path_or_a_url_in_a_run_bound_upload_is_not_followed(
    server: _Server, op_id: str, kind: str
) -> None:
    secret = server.tmp / f"{MARK}.json"
    secret.write_text(CANARY + "-inside", encoding="utf-8")
    value = {
        "path": str(secret),
        "file-url": secret.as_uri(),
        "url": f"https://{MARK}.invalid/card.json",
    }[kind]
    bodies = [_naming(server, op_id, value), server.body(op_id, run_id=value)]
    if op_id == "evidence.runai.verify":
        bodies.append(server.body(op_id, public_key=value))

    with watched() as openings:
        for body in bodies:
            response = server.post(op_id, body)
            assert response.status_code in (200, 422), response.text
            assert CANARY + "-inside" not in response.text

        assert openings == []


# ---------------------------------------------------------------------------
# Bounds
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("op_id", RUN_BOUND)
def test_a_file_over_its_cap_is_refused(server: _Server, op_id: str) -> None:
    for name, cap in UPLOAD_OPERATIONS[op_id].files.items():
        over = b" " * cap + b"{}"
        response = server.post(op_id, server.body(op_id, **{name: _b64(over)}))
        assert response.status_code == 413, response.text


def test_the_caps_are_those_of_the_review() -> None:
    caps = {op_id: dict(UPLOAD_OPERATIONS[op_id].files) for op_id in RUN_BOUND}

    assert caps == {
        "assure-baseline.verify": {"pin": 64 * 1024},
        "eval.suite-chain.verify": {"document": 1024 * 1024},
        "safety-case.verify": {"case": 1024 * 1024},
        "evidence.runai.verify": {
            "statement": 1024 * 1024,
            "workloads": 1024 * 1024,
            "audit": 1024 * 1024,
        },
    }


_BAD_DOCUMENTS = {
    "nested": b"[" * 600 + b"]" * 600,
    "not utf-8": b'{"a": "\xff' + CANARY.encode() + b'"}',
    "a repeated key": f'{{"a": 1, "a": "{CANARY}"}}'.encode(),
    "not JSON": f"{CANARY}: [".encode(),
    "another shape": _json({"unexpected": CANARY}),
    "a list": _json([CANARY]),
    "a private key": b'{"k": "-----BEGIN PRIVATE\\u0020KEY-----"}',
}


@pytest.mark.parametrize("name", sorted(_BAD_DOCUMENTS))
@pytest.mark.parametrize("op_id", RUN_BOUND)
def test_a_bad_document_is_a_fixed_refusal(
    server: _Server, caplog: pytest.LogCaptureFixture, op_id: str, name: str
) -> None:
    caplog.set_level(logging.DEBUG)
    first = sorted(server.files[op_id])[0]

    response = server.post(op_id, server.body(op_id, **{first: _b64(_BAD_DOCUMENTS[name])}))

    if op_id == "evidence.runai.verify":
        # A statement or an export that is not one is its answer, never consistent.
        assert response.status_code in (200, 422), response.text
        if response.status_code == 200:
            assert response.json()["result"]["check"] != "consistent"
    else:
        assert response.status_code == 422, response.text
    assert CANARY not in response.text
    assert CANARY not in caplog.text


@pytest.mark.parametrize("op_id", RUN_BOUND)
def test_a_run_over_the_byte_limit_is_refused(
    server: _Server, monkeypatch: pytest.MonkeyPatch, op_id: str
) -> None:
    monkeypatch.setattr(console_upload, "_MAX_RUN_BYTES", 10)

    response = server.post(op_id)

    assert response.status_code == 413, response.text


@pytest.mark.parametrize("op_id", RUN_BOUND)
def test_a_run_with_too_many_entries_is_refused(
    server: _Server, monkeypatch: pytest.MonkeyPatch, op_id: str
) -> None:
    monkeypatch.setattr(console_upload, "_MAX_RUN_ENTRIES", 2)

    response = server.post(op_id)

    assert response.status_code == 413, response.text


def test_a_score_log_over_the_read_limit_is_refused(
    server: _Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.serve import console_read

    monkeypatch.setattr(console_read, "_MAX_LOG_BYTES", 10)

    assert server.post("eval.suite-chain.verify").status_code == 413


def test_the_findings_of_a_chain_are_cut_at_the_row_limit(server: _Server) -> None:
    document = json.loads(server.files["eval.suite-chain.verify"]["document"])
    task = document["tasks"][0]
    document["tasks"] = [{**task, "task_id": f"t{n}", "scorers": ["absent"]} for n in range(600)]
    body = server.body("eval.suite-chain.verify", document=_b64(_json(document)))

    answer = server.post("eval.suite-chain.verify", body).json()

    assert answer["truncated"] is True
    assert len(answer["result"]["findings"]) == 500
    assert answer["result"]["verdict"] == "broken"


@pytest.mark.parametrize("name", ["workloads", "audit"])
def test_more_rows_than_the_cap_are_refused(server: _Server, name: str) -> None:
    key = {"workloads": "workloads", "audit": "audit_logs"}[name]
    body = server.body("evidence.runai.verify", **{name: _b64(_json({key: [0] * 5001}))})

    assert server.post("evidence.runai.verify", body).status_code == 413


@pytest.mark.parametrize("op_id", RUN_BOUND)
def test_no_list_of_a_file_holds_more_than_ten_thousand_items(
    server: _Server, op_id: str
) -> None:
    for name in UPLOAD_OPERATIONS[op_id].files:
        body = server.body(op_id, **{name: _b64(_json({"a": [{"b": [0] * 10_001}]}))})
        response = server.post(op_id, body)
        assert response.status_code == 413, response.text
        assert "holds more than 10000 items" in response.json()["detail"]


def _statement_of(server: _Server, change: Callable[[dict[str, Any]], bytes | None]) -> Any:
    """A Run:ai body whose statement is the server's, changed, and signed by a new key."""
    envelope = json.loads(server.files["evidence.runai.verify"]["statement"])
    statement = json.loads(base64.b64decode(envelope["payload"]))
    payload = change(statement)
    key_file, _ = generate_keypair(server.tmp / "payload-keys")
    signer = LocalSigner(key_file)
    signed = (
        dsse_sign(statement, signer)
        if payload is None
        else dsse_sign_payload(payload, DSSE_PAYLOAD_TYPE, signer)
    )
    return server.body(
        "evidence.runai.verify",
        statement=_b64(_json(signed)),
        public_key=signer.public_pem.decode(),
    )


def _caveats(count: int) -> Callable[[dict[str, Any]], None]:
    def change(statement: dict[str, Any]) -> None:
        statement["predicate"]["caveats"] = ["c"] * count

    return change


def _subjects(statement: dict[str, Any]) -> None:
    statement["subject"] = statement["subject"] + [{}] * 10_000


@pytest.mark.parametrize("change", [_caveats(10_001), _subjects], ids=["caveats", "subjects"])
def test_the_item_count_is_held_inside_the_signed_payload_too(
    server: _Server, change: Callable[[dict[str, Any]], None]
) -> None:
    response = server.post("evidence.runai.verify", _statement_of(server, change))

    assert response.status_code == 413, response.text
    assert "holds more than 10000 items" in response.json()["detail"]


def test_a_payload_that_is_not_strict_json_is_not_read_around_the_count(
    server: _Server,
) -> None:
    def repeated(statement: dict[str, Any]) -> bytes:
        _caveats(10_001)(statement)
        return b'{"_type": "x", ' + _json(statement)[1:]  # the last of the two is kept

    result = server.post("evidence.runai.verify", _statement_of(server, repeated)).json()["result"]

    assert result == {"check": "invalid", "reasons": ["signature_or_statement_invalid"]}


def test_the_command_reads_a_payload_of_any_item_count(server: _Server) -> None:
    body = _statement_of(server, _caveats(10_001))
    paths = {}
    for name in ("statement", "workloads", "audit"):
        paths[name] = server.tmp / f"long-{name}.json"
        paths[name].write_bytes(base64.b64decode(body[name]))
    pubkey = server.tmp / "long.pub"
    pubkey.write_text(body["public_key"])

    done = CliRunner().invoke(
        nova,
        [
            "evidence", "runai", "verify", str(paths["statement"]), "--pubkey", str(pubkey),
            "--workloads", str(paths["workloads"]), "--audit", str(paths["audit"]),
            "--capsule", str(server.run), "--json",
        ],
    )

    assert json.loads(done.stdout)["reasons"] == ["derivation_mismatch"], done.output


def _case_with(server: _Server, change: Callable[[dict[str, Any]], None]) -> Any:
    document = json.loads(server.files["safety-case.verify"]["case"])
    change(document)
    return server.post(
        "safety-case.verify", server.body("safety-case.verify", case=_b64(_json(document)))
    )


def test_a_case_with_too_many_nodes_or_references_is_refused(server: _Server) -> None:
    def nodes(document: dict[str, Any]) -> None:
        document["nodes"] = document["nodes"][:1] * 1001

    def references(document: dict[str, Any]) -> None:
        claim = next(n for n in document["nodes"] if n["node_type"] == "claim")
        claim["evidence_ids"] = ["e"] * 10_001

    assert _case_with(server, nodes).status_code == 413
    assert _case_with(server, references).status_code == 413


def test_an_attestation_over_its_limit_is_refused(
    server: _Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(console_upload, "_MAX_ATTESTATION_BYTES", 10)

    def supported(document: dict[str, Any]) -> None:
        # Only a claim stored SUPPORTED on an attestation has that file read whole.
        replay = next(
            n for n in document["nodes"]
            if n["node_type"] == "evidence" and n["evidence_kind"] == "replay_attestation"
        )
        claim = next(n for n in document["nodes"] if n["node_type"] == "claim")
        claim["backing_state"] = "SUPPORTED"
        claim["evidence_ids"] = [replay["id"]]

    assert _case_with(server, supported).status_code == 413


def test_a_case_artifact_outside_the_run_is_not_read(server: _Server) -> None:
    secret = server.tmp / "secret.txt"
    secret.write_text(CANARY)
    digest = "sha256:" + hashlib.sha256(secret.read_bytes()).hexdigest()

    def outside(document: dict[str, Any]) -> None:
        for node in document["nodes"]:
            if node["node_type"] == "evidence":
                node["artifact_ref"]["path_in_bundle"] = str(secret)
                node["artifact_ref"]["sha256"] = digest

    response = _case_with(server, outside)

    result = response.json()["result"]
    assert result["ok"] is False and result["artifact_failures"]
    assert all("refused" in failure for failure in result["artifact_failures"])
    assert CANARY not in response.text


def test_each_artifact_is_hashed_once_however_it_is_spelled(
    server: _Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.safetycase import verifier

    case = SafetyCaseCompiler().build(server.run, "clymer-generic-v0")
    evidence = next(
        n for n in case.nodes
        if isinstance(n, Evidence) and n.artifact_ref.path_in_bundle is not None
    )
    spelled = evidence.artifact_ref.path_in_bundle
    assert spelled is not None
    again = [
        evidence.model_copy(
            update={
                "id": f"again-{n}",
                "artifact_ref": evidence.artifact_ref.model_copy(
                    update={"path_in_bundle": "./" * n + spelled}
                ),
            }
        )
        for n in range(20)
    ]
    case = case.model_copy(update={"nodes": [*case.nodes, *again]}).with_case_hash()
    hashed: list[str] = []
    real = verifier._hash_capsule_file

    def counted(capsule_dir: Path, rel: str, *args: Any) -> str:
        hashed.append(rel)
        return real(capsule_dir, rel, *args)

    monkeypatch.setattr(verifier, "_hash_capsule_file", counted)

    assert verify_safety_case(case, server.run).ok
    assert len(hashed) == len({Path(rel).as_posix() for rel in hashed})


class _Stop(Exception):
    pass


def _stop() -> None:
    raise _Stop


def test_the_reads_of_a_run_look_at_the_deadline(server: _Server) -> None:
    from novafabric.assure.baseline import BaselinePin, verify_pin

    def late() -> None:
        raise TimeoutError

    pin = BaselinePin.model_validate_json(server.files["assure-baseline.verify"]["pin"])
    # A deadline is not reported as a root that could not be computed.
    with pytest.raises(TimeoutError):
        verify_pin(pin, {RUN_ID: server.run}, check=late)
    case = SafetyCaseCompiler().build(server.run, "clymer-generic-v0")
    with pytest.raises(_Stop):
        verify_safety_case(case, server.run, check=_stop)


# ---------------------------------------------------------------------------
# No verdict beyond what was checked
# ---------------------------------------------------------------------------


def test_another_run_is_not_in_the_pin(server: _Server) -> None:
    _make_run(server.capsules, OTHER_ID)
    body = server.body("assure-baseline.verify", run_id=OTHER_ID)

    response = server.post("assure-baseline.verify", body)

    assert response.status_code == 422
    assert "not in the pin" in response.json()["detail"]


def test_a_changed_run_does_not_match_its_pin(server: _Server) -> None:
    (server.run / "completeness.json").write_text("{}")

    result = server.post("assure-baseline.verify").json()["result"]

    assert result["matches"] is False


def test_the_runai_key_is_named_and_nothing_is_called_trusted_or_pass(server: _Server) -> None:
    response = server.post("evidence.runai.verify")

    warnings = response.json()["warnings"]
    assert any("signature matches the key you supplied (sha256:" in text for text in warnings)
    assert "PASS" not in response.text and "trusted" not in response.text


def test_the_runai_check_needs_a_public_key(server: _Server) -> None:
    body = server.body("evidence.runai.verify")
    del body["public_key"]

    response = server.post("evidence.runai.verify", body)

    assert response.status_code == 422 and "public_key" in response.json()["detail"]


def test_without_a_run_the_capsule_of_a_statement_is_not_checked(server: _Server) -> None:
    body = server.body("evidence.runai.verify")
    del body["run_id"]

    answer = server.post("evidence.runai.verify", body).json()

    assert answer["result"] == {"check": "unknown", "reasons": ["capsule_not_supplied"]}
    assert "run_id" not in server.records()[-1]["args"]


def test_another_key_makes_the_statement_invalid(server: _Server) -> None:
    other, _ = generate_keypair(server.tmp / "other-keys")
    body = server.body(
        "evidence.runai.verify", public_key=LocalSigner(other).public_pem.decode()
    )

    result = server.post("evidence.runai.verify", body).json()["result"]

    assert result == {"check": "invalid", "reasons": ["signature_or_statement_invalid"]}
    warnings = server.post("evidence.runai.verify", body).json()["warnings"]
    assert not any("matches the key you supplied" in text for text in warnings)
    assert any(
        "not shown to be signed by the key you supplied (sha256:" in text for text in warnings
    )


# ---------------------------------------------------------------------------
# The registry
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("op_id", RUN_BOUND)
def test_each_names_the_stores_it_reads_and_needs_the_read_scope(op_id: str) -> None:
    op = UPLOAD_OPERATIONS[op_id]

    assert "capsule_dir" in op.stores and set(op.stores) <= set(STORE_TENANCY)
    assert required_scope("POST", op.path) is op.scope is Scope.read
    assert "run_id" in op.params.model_fields


def test_only_an_operation_with_a_run_id_reads_a_store() -> None:
    bound = {op.id for op in UPLOAD_OPERATIONS.values() if op.stores}

    assert bound == set(RUN_BOUND)


# ---------------------------------------------------------------------------
# A report stays in proportion to what it was made from
# ---------------------------------------------------------------------------


def _replaced(case: Any, node_type: str, **update: Any) -> Any:
    """*case* with *update* on its first node of *node_type*, hashed again."""
    index = next(i for i, n in enumerate(case.nodes) if n.node_type == node_type)
    nodes = list(case.nodes)
    nodes[index] = nodes[index].model_copy(update=update)
    return case.model_copy(update={"nodes": nodes}).with_case_hash()


def test_a_failure_message_shortens_the_ids_it_quotes(server: _Server) -> None:
    case = SafetyCaseCompiler().build(server.run, "clymer-generic-v0")
    long = "c" * 20_000
    case = _replaced(case, "claim", id=long, evidence_ids=[long + "e"], children=[long + "f"])
    case = case.model_copy(update={"top_claim_id": long + "t"}).with_case_hash()

    verdict = verify_safety_case(case, server.run)

    assert verdict.i1_failures and not verdict.ok
    assert max(map(len, verdict.i1_failures)) < 1_000


def test_the_reason_of_a_stale_claim_is_shortened(server: _Server) -> None:
    case = SafetyCaseCompiler().build(server.run, "clymer-generic-v0")
    replay = next(
        n for n in case.nodes
        if isinstance(n, Evidence) and n.evidence_kind.value == "replay_attestation"
    )
    case = _replaced(
        case, "claim", backing_state=BackingState.SUPPORTED, evidence_ids=[replay.id]
    )
    statement = {"predicate": {"match": "m" * 100_000}}
    (server.run / "attestations" / "reperformance.json").write_bytes(
        _json({"payload": _b64(_json(statement))})
    )

    verdict = verify_safety_case(case, server.run)

    assert verdict.stale_failures
    assert max(map(len, verdict.stale_failures)) < 1_000


def test_failures_are_kept_up_to_a_limit_and_every_reference_is_timed(server: _Server) -> None:
    case = SafetyCaseCompiler().build(server.run, "clymer-generic-v0")
    case = _replaced(
        case,
        "claim",
        evidence_ids=[f"e{n}" for n in range(50)],
        children=[f"c{n}" for n in range(50)],
    )
    looks: list[None] = []

    verdict = verify_safety_case(
        case, server.run, check=lambda: looks.append(None), max_failures=5
    )

    assert len(verdict.i1_failures) == 5 and not verdict.i1_ok
    assert len(looks) >= 100
    assert type(verdict.i1_failures) is list


@pytest.mark.parametrize("where", ["id", "evidence_ids", "children", "top_claim_id"])
def test_a_case_with_an_over_long_id_is_refused(server: _Server, where: str) -> None:
    long = "c" * 300

    def change(document: dict[str, Any]) -> None:
        claim = next(n for n in document["nodes"] if n["node_type"] == "claim")
        if where == "top_claim_id":
            document[where] = long
        else:
            claim[where] = long if where == "id" else [long]

    response = _case_with(server, change)

    assert response.status_code == 413, response.text
    assert long not in response.text


def _with_an_external_artifact(server: _Server) -> Any:
    case = SafetyCaseCompiler().build(server.run, "clymer-generic-v0")
    evidence = next(n for n in case.nodes if isinstance(n, Evidence))
    outside = evidence.artifact_ref.model_copy(
        update={"path_in_bundle": None, "external_id": "ticket-7"}
    )
    return _replaced(case, "evidence", artifact_ref=outside)


def test_an_artifact_that_is_not_in_the_capsule_is_counted_as_not_checked(
    server: _Server,
) -> None:
    case = _with_an_external_artifact(server)

    verdict = verify_safety_case(case, server.run)

    assert verdict.ok and verdict.unchecked_artifacts == 1
    assert "1 artifact(s) not checked" in verdict.summary()
    assert "artifacts verified" not in verdict.summary()
    case_file = server.tmp / "external.json"
    case_file.write_bytes(_json(case.to_record()))
    done = CliRunner().invoke(
        nova, ["safety-case", "verify", str(case_file), "--capsule", str(server.run)]
    )
    assert done.exit_code == 0, done.output
    assert "1 artifact(s) not checked" in " ".join(done.output.split())


def test_the_console_says_how_many_artifacts_were_not_checked(server: _Server) -> None:
    case = _with_an_external_artifact(server)
    body = server.body("safety-case.verify", case=_b64(_json(case.to_record())))

    answer = server.post("safety-case.verify", body).json()

    assert answer["result"]["unchecked_artifacts"] == 1
    assert any("1 artifact(s)" in text and "not checked" in text for text in answer["warnings"])


def test_the_findings_of_a_chain_are_bounded_while_they_are_made() -> None:
    document = json.loads(
        (FIXTURES / "eval-suite-chain" / "valid" / "provenance.json").read_bytes()
    )
    task = document["tasks"][0]
    document["tasks"] = [
        {**task, "task_id": f"t{n}", "scorers": [f"absent{m}" for m in range(20)]}
        for n in range(10)
    ]
    provenance = SuiteProvenance.model_validate(document)
    looks: list[None] = []

    report = verify_suite_chain(provenance, check=lambda: looks.append(None), max_findings=3)

    assert len(report.findings) == 3 and report.verdict.value == "broken"
    assert len(looks) >= 200


def _replay_claim(case: Any) -> tuple[Any, Any]:
    """The replay evidence of *case*, and the claim that cites it."""
    replay = next(
        n for n in case.nodes
        if isinstance(n, Evidence) and n.evidence_kind.value == "replay_attestation"
    )
    claim = next(
        n for n in case.nodes
        if n.node_type == "claim" and replay.id in n.evidence_ids
    )
    return replay, claim


def _on_files(server: _Server, contents: list[bytes], times: int = 1) -> Any:
    """A case whose replay claim is SUPPORTED on one run file for each of *contents*."""
    case = SafetyCaseCompiler().build(server.run, "clymer-generic-v0")
    replay, claim = _replay_claim(case)
    added = []
    for n, content in enumerate(contents):
        member = f"attestations/cited-{n}.json"
        (server.run / member).write_bytes(content)
        ref = replay.artifact_ref.model_copy(
            update={
                "path_in_bundle": member,
                "sha256": "sha256:" + hashlib.sha256(content).hexdigest(),
            }
        )
        added.append(replay.model_copy(update={"id": f"cited-{n}", "artifact_ref": ref}))
    supported = claim.model_copy(
        update={
            "backing_state": BackingState.SUPPORTED,
            "evidence_ids": [e.id for e in added] * times,
        }
    )
    nodes = [supported if n.id == claim.id else n for n in case.nodes]
    return case.model_copy(update={"nodes": nodes + added}).with_case_hash()


def _statement(predicate: dict[str, Any]) -> bytes:
    return _json({"payload": _b64(_json({"predicate": predicate}))})


@pytest.mark.parametrize(
    "content",
    [b"{}", b"[]", b"not json", b"[" * 100_000, _json({"payload": _b64(b"{}")})],
    ids=["empty-object", "list", "text", "deep", "no-predicate"],
)
def test_a_supported_claim_on_a_file_that_is_no_attestation_is_not_ok(
    server: _Server, content: bytes
) -> None:
    verdict = verify_safety_case(_on_files(server, [content]), server.run)

    assert not verdict.artifact_failures and verdict.i1_ok
    assert not verdict.ok and verify_exit_code(verdict) == 7
    assert "cannot be read as an attestation" in verdict.stale_failures[0]


def test_a_readable_attestation_is_not_called_unreadable(server: _Server) -> None:
    backing = _statement({"match": "exact", "replay_mode": "exact", "fidelity": None})

    verdict = verify_safety_case(_on_files(server, [backing]), server.run)

    # Whether it backs this claim's scope is another rule; it is read.
    assert not any("cannot be read" in failure for failure in verdict.stale_failures)


def test_a_judged_attestation_is_not_kept(
    server: _Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _on_files(server, [_statement({"match": f"no {n}"}) for n in range(5)], times=2)
    real = verifier._attestation_predicate
    loaded: list[weakref.ref[Any]] = []
    held: list[int] = []

    class _Predicate(dict[str, object]):
        pass

    def load(*args: Any) -> _Predicate:
        held.append(sum(ref() is not None for ref in loaded))
        predicate = _Predicate(real(*args) or {})
        loaded.append(weakref.ref(predicate))
        return predicate

    monkeypatch.setattr(verifier, "_attestation_predicate", load)

    verdict = verify_safety_case(case, server.run)

    assert len(verdict.stale_failures) == 10
    assert len(loaded) == 5 and max(held) <= 1


def test_a_document_with_many_errors_is_counted_and_not_listed() -> None:
    document = _json({f"key{n}": 0 for n in range(2_000)})

    with pytest.raises(SuiteChainDocumentError) as refused:
        provenance_of_bytes(document, "the file")

    assert "2004 errors" in str(refused.value) and "key0" not in str(refused.value)


def test_references_are_counted_before_the_case_is_validated(server: _Server) -> None:
    def references(document: dict[str, Any]) -> None:
        claim = next(n for n in document["nodes"] if n["node_type"] == "claim")
        claim["evidence_ids"] = [0] * 10_001  # not even ids

    assert _case_with(server, references).status_code == 413


@pytest.mark.parametrize("manifest", [None, b"", b"\n"], ids=["absent", "empty", "blank"])
def test_a_replay_claim_is_not_ok_without_a_capsule_manifest(
    server: _Server, manifest: bytes | None
) -> None:
    case = _on_files(server, [_statement({"match": "exact", "replay_mode": "exact"})])
    path = server.run / "capsule.yaml"
    path.unlink()
    if manifest is not None:
        path.write_bytes(manifest)
    # The case names that manifest, so the subject check has nothing to say.
    digest = "sha256:" + hashlib.sha256(manifest or b"").hexdigest()
    subject = case.subject.model_copy(update={"capsule_hash": digest})
    case = case.model_copy(update={"subject": subject}).with_case_hash()

    verdict = verify_safety_case(case, server.run)

    assert not verdict.subject_failures and not verdict.artifact_failures
    assert not verdict.ok and verify_exit_code(verdict) == 7
    assert "no capsule.yaml" in verdict.stale_failures[0]


# ---------------------------------------------------------------------------
# A file the read scope is not served: the answer does not depend on it
# ---------------------------------------------------------------------------

#: Nothing serves these to the read scope, so the check must not say what they hold.
NOT_SERVED = (
    ".env",
    ".ledger/checkpoint.json",
    "inputs/.env",
    "outputs/nested/report.txt",
    "attestations/other.json",
    "eval-results/nested/a.json",
    "notes/private.txt",
)
#: The file route's files, and the places a compiled case names.
SERVED = (
    "report.txt",
    "inputs/data.csv",
    "outputs/report.txt",
    "eval-results/a.json",
    "criterion-bindings.json",
    ".seal/manifest.dsse",
)


def _write(run: Path, member: str, content: bytes) -> None:
    path = run / member
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def _naming_one(
    server: _Server, member: str, content: bytes, *, supported: bool = False
) -> dict[str, Any]:
    """The whole answer for a case whose evidence names *member* with the digest of *content*.

    With *supported*, the replay claim is stored SUPPORTED on it, so that it is read whole.
    """

    def named(document: dict[str, Any]) -> None:
        for node in document["nodes"]:
            if node["node_type"] != "evidence":
                continue
            node["artifact_ref"]["path_in_bundle"] = member
            node["artifact_ref"]["sha256"] = "sha256:" + hashlib.sha256(content).hexdigest()
            if supported and node["evidence_kind"] == "replay_attestation":
                claim = next(n for n in document["nodes"] if n["node_type"] == "claim")
                claim["backing_state"] = "SUPPORTED"
                claim["evidence_ids"] = [node["id"]]

    response = _case_with(server, named)
    return {"status": response.status_code, **response.json()}


@pytest.mark.parametrize("member", NOT_SERVED)
def test_a_file_that_is_not_served_answers_as_one_that_is_not_there(
    server: _Server, member: str
) -> None:
    absent = _naming_one(server, member, CANARY.encode())
    _write(server.run, member, CANARY.encode())

    matching = _naming_one(server, member, CANARY.encode())
    other = _naming_one(server, member, b"a wrong guess")

    assert absent == matching == other
    assert absent["status"] == 200
    assert all("refused" in text for text in absent["result"]["artifact_failures"])
    assert any("refused without being looked at" in text for text in absent["warnings"])


@pytest.mark.parametrize("member", NOT_SERVED)
def test_a_replay_claim_does_not_read_a_file_that_is_not_served(
    server: _Server, monkeypatch: pytest.MonkeyPatch, member: str
) -> None:
    # Over the limit, a file that is read is told apart from one that is not there.
    monkeypatch.setattr(console_upload, "_MAX_ATTESTATION_BYTES", 10)
    content = _statement({"match": "exact", "replay_mode": "exact"})
    absent = _naming_one(server, member, content, supported=True)
    _write(server.run, member, content)

    present = _naming_one(server, member, content, supported=True)

    assert absent == present
    assert absent["status"] == 200


@pytest.mark.parametrize(
    "member", ["attestations", "outputs/folder", "inputs/folder", "folder"]
)
def test_a_folder_answers_as_a_name_that_is_not_there(server: _Server, member: str) -> None:
    if member != "attestations":
        absent = _naming_one(server, member, b"x")
        (server.run / member).mkdir(parents=True)
    else:
        absent = _naming_one(server, "attestationz", b"x")

    there = _naming_one(server, member, b"x")

    said = [text.replace(member, "attestationz") for text in there["result"]["artifact_failures"]]
    wanted = [
        text.replace(member, "attestationz") for text in absent["result"]["artifact_failures"]
    ]
    assert said == wanted
    assert all("missing artifact" in text for text in said)


@pytest.mark.parametrize("member", SERVED)
def test_a_served_file_is_still_compared(server: _Server, member: str) -> None:
    missing = _naming_one(server, member, b"content")["result"]["artifact_failures"]
    _write(server.run, member, b"content")

    matching = _naming_one(server, member, b"content")
    other = _naming_one(server, member, b"something else")["result"]["artifact_failures"]

    assert missing and all("missing artifact" in text for text in missing)
    assert matching["result"]["artifact_failures"] == []
    assert not any("without being looked at" in text for text in matching["warnings"])
    assert other and all("digest mismatch" in text for text in other)


def test_the_command_still_compares_any_file_of_the_run(server: _Server) -> None:
    _write(server.run, "notes/private.txt", b"content")
    case = SafetyCaseCompiler().build(server.run, "clymer-generic-v0")
    replay, _ = _replay_claim(case)
    ref = replay.artifact_ref.model_copy(
        update={
            "path_in_bundle": "notes/private.txt",
            "sha256": "sha256:" + hashlib.sha256(b"content").hexdigest(),
        }
    )
    extra = replay.model_copy(update={"id": "mine", "artifact_ref": ref})
    case = case.model_copy(update={"nodes": [*case.nodes, extra]}).with_case_hash()

    assert not verify_safety_case(case, server.run).artifact_failures
