"""No credential a caller sends inside a value reaches the dashboard audit log or its export.

The log is append-only, so what is written stays.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import itertools
import json
import re
import shlex
import threading
import time
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("fastapi")

from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric._command_line import gap, nova_command  # noqa: E402
from novafabric._dsn import url_credential_spans  # noqa: E402
from novafabric.audit.siem_export import redact_record  # noqa: E402
from novafabric.serve import audit  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.support_bundle._redact import mask_record_text, redact_line  # noqa: E402

TOKEN = "credential-token-0123456789abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
PASSWORD = "hunter2" + "-Zq9xkLmPassw"  # two pieces: no secret scanner reads this file as one
DSN = f"postgresql://admin:{PASSWORD}@db/x"


@pytest.fixture()
def audit_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVA_OCS_BACKEND", raising=False)
    (tmp_path / "runs").mkdir()
    return tmp_path / "audit.jsonl"


def _client(tmp_path: Path) -> TestClient:
    return TestClient(
        create_app(
            token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db",
            static_dir=None,
        ),
        raise_server_exceptions=False,
    )


def _records(audit_file: Path, action: str) -> list[dict[str, Any]]:
    lines = audit_file.read_text().splitlines() if audit_file.exists() else []
    return [r for r in map(json.loads, lines) if r["action"] == action]


def _source_dir(tmp_path: Path) -> None:
    """A directory a request can name by the DSN, under the first read root."""
    (tmp_path / "home" / f"postgresql:/admin:{PASSWORD}@db/x").mkdir(parents=True)


def _signing_material(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "admin")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    keys = tmp_path / "keys"
    keys.mkdir()
    (keys / "admin.pem").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    (keys / "admin.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    monkeypatch.setenv("NOVAFABRIC_SERVE_PATH_ROOTS", str(keys))
    return {"key_path": str(keys / "admin.pem"), "cert_path": str(keys / "admin.crt")}


def _accept(action: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stand in for the work that needs a real store or an old capsule."""
    if action == "capsule_migrate":
        from novafabric.capsule_migration._converter import CapsuleMigrator

        monkeypatch.setattr(
            CapsuleMigrator,
            "migrate",
            lambda self, source, output: SimpleNamespace(
                files_updated=[], lineage_edge_id=None, warning=None
            ),
        )
    if action == "rebuild_metadata_db":
        from novafabric.object_capsule_store import backend_router, rebuild

        monkeypatch.setattr(backend_router, "make_adapter", lambda **kwargs: object())
        monkeypatch.setattr(rebuild, "require_durable_source", lambda adapter: None)
        monkeypatch.setattr(
            rebuild,
            "rebuild_metadata_db",
            lambda **kwargs: SimpleNamespace(
                failures=0, capsules_found=0, time_to_replay_seconds=0.0, integrity_warnings=()
            ),
        )


# (action, path, body, whether the request is accepted)
CASES: list[tuple[str, str, dict[str, Any], bool]] = [
    ("lineage_import", "/api/lineage/import", {"capsule_path": DSN}, False),
    ("kg_ingest", "/api/kg/ingest", {"capsule_path": DSN}, False),
    ("kg_ingest_all", "/api/kg/ingest-all", {"capsule_base": DSN}, False),
    ("capsule_migrate", "/api/capsule-migrate", {"source": DSN, "output": DSN}, False),
    ("policy_sign", "/api/policy/sign", {"db_path": DSN}, False),
    ("rebuild_metadata_db", "/api/admin/rebuild-metadata-db",
     {"confirmed": True, "backend": DSN, "prefix": DSN, "target_db": DSN}, False),
    ("kg_ingest_all", "/api/kg/ingest-all", {"capsule_base": DSN}, True),
    ("lineage_import", "/api/lineage/import", {"capsule_path": DSN}, True),
    ("policy_sign", "/api/policy/sign",
     {"db_path": DSN, "proposer_subjects": ["p"], "approver_subjects": ["a"]}, True),
    ("kg_ingest", "/api/kg/ingest", {"capsule_path": DSN}, True),
    ("capsule_migrate", "/api/capsule-migrate", {"source": DSN, "output": DSN}, True),
    ("rebuild_metadata_db", "/api/admin/rebuild-metadata-db",
     {"confirmed": True, "backend": "s3", "prefix": DSN, "target_db": DSN}, True),
]


@pytest.mark.parametrize(
    ("action", "path", "body", "accepted"),
    CASES,
    ids=[f"{c[0]}-{'accepted' if c[3] else 'refused'}" for c in CASES],
)
def test_a_password_in_a_field_is_not_written(
    tmp_path: Path, audit_file: Path, monkeypatch: pytest.MonkeyPatch,
    action: str, path: str, body: dict[str, Any], accepted: bool,
) -> None:
    if accepted:
        _source_dir(tmp_path)
        _accept(action, monkeypatch)
        if action == "policy_sign":
            body = {**body, **_signing_material(tmp_path, monkeypatch)}

    answer = _client(tmp_path).post(path, headers=HEADERS, json=body)

    if accepted:
        assert answer.status_code == 200, answer.text
    else:
        assert answer.status_code >= 400 or answer.json().get("ok") is False, answer.text
    (record,) = _records(audit_file, action)
    written = audit_file.read_text()
    assert PASSWORD not in written
    assert "[REDACTED]@db/x" in written, record


@pytest.mark.parametrize(
    "field",
    ["args", "cli_equivalent", "error", "extra", "resource"],
)
def test_every_text_field_is_read_by_the_rules(audit_file: Path, field: str) -> None:
    values: dict[str, Any] = {
        "args": {"a": [{"b": DSN}]},
        "cli_equivalent": f"nova x {DSN} --token {PASSWORD}",
        "error": f"cannot open {DSN}",
        "extra": {"where": DSN},
        "resource": f"db:{DSN}",
    }
    record = audit.append(
        **{"action": "probe", "args": {}, "cli_equivalent": "", "actor_token_fp": "fp",
           field: values[field]}
    )
    assert PASSWORD not in audit_file.read_text() and PASSWORD not in json.dumps(record)
    assert "[REDACTED]" in json.dumps(record[field])


def test_a_password_past_the_cut_does_not_leave_its_head(audit_file: Path) -> None:
    long = f"{'x' * (audit.MAX_FIELD_CHARS - 40)} postgresql://admin:{PASSWORD}{'y' * 200}@db/x"
    audit.append(action="probe", args={"p": long}, cli_equivalent="", actor_token_fp="fp")
    assert PASSWORD not in audit_file.read_text()
    huge = DSN + " " + "z" * 200_000
    record = audit.append(
        action="probe", args={"p": huge}, cli_equivalent="", actor_token_fp="fp"
    )
    assert PASSWORD not in audit_file.read_text()
    assert f"of {len(huge):,} characters" in record["args"]["p"]


def test_a_url_read_as_a_path_loses_its_password(audit_file: Path) -> None:
    resolved = f"/home/nova/exports/postgresql:/admin:{PASSWORD}@db/x"
    record = audit.append(
        action="probe", args={"target_db": resolved}, cli_equivalent="", actor_token_fp="fp"
    )
    assert record["args"]["target_db"] == "/home/nova/exports/postgresql:/admin:[REDACTED]@db/x"
    assert PASSWORD not in json.dumps(redact_record({"args": {"p": resolved}}, "dashboard"))


def test_ordinary_values_are_written_as_they_are(audit_file: Path) -> None:
    args = {
        "run_id": "01J9ZK3V7Q8W2Y4N6M8P0R2T4V",
        "capsule_path": "/srv/nova/capsules/run-2026_01",
        "key_path": "/home/op/keys/signing_key.pem",
        "name": "support-agent@example.org",
        "bytes": 12,
    }
    command = "nova export-evidence /srv/c --output /srv/o.zip --key /home/op/keys/signing_key.pem"
    record = audit.append(
        action="probe", args=args, cli_equivalent=command, actor_token_fp="fp",
        extra={"key_autogenerated_at": "/home/op/keys/signing_key.pem"},
    )
    assert (record["args"], record["cli_equivalent"]) == (args, command)
    assert record["extra"] == {"key_autogenerated_at": "/home/op/keys/signing_key.pem"}


def test_the_export_redacts_the_command_of_an_older_record() -> None:
    """A record written before this rule keeps the password; the export does not send it."""
    old = {
        "audit_id": "1", "ts": "2026-01-01T00:00:00Z", "action": "lineage_import",
        "args": {"capsule_path": DSN}, "cli_equivalent": f"nova lineage import {DSN}",
        "actor_token_fp": "fp", "result": "error", "error": f"no {DSN}",
    }
    sent = redact_record(old, "dashboard")
    assert PASSWORD not in json.dumps(sent)
    assert sent["cli_equivalent"] == "nova lineage import postgresql://admin:[REDACTED]@db/x"


def _seconds(text: str) -> float:
    started = time.process_time()
    audit._safe_text(text)
    return time.process_time() - started


@pytest.mark.parametrize(
    "unit",
    ["postgresql:/", "postgresql://", "http://a:", "://a@", "a", "a@", "password=",
     "Password=a ", "?code=", "Bearer ", "'", "\u200b", "%26",
     # An apostrophe before a flag takes the next flag into the value of the one before.
     "x'--token ://a:", "x'--secret =b ", "x'token: \"--token ", "--token 'x'--token :a "],
)
def test_the_time_to_redact_grows_with_the_length_not_its_square(unit: str) -> None:
    """A value a caller sends is read on the event loop."""
    small = (unit * 5_000)[: audit._MAX_REDACTED_CHARS // 4]
    big = (unit * 20_000)[: audit._MAX_REDACTED_CHARS]
    base = min(_seconds(small) for _ in range(3))
    # Four times the text: about 4 times the time, a square about 16 times.
    assert min(_seconds(big) for _ in range(3)) < 10 * base + 0.05


@pytest.mark.parametrize("unit", ["postgresql:/", "a:/b:", "://a@b@", "password="])
def test_the_url_rule_alone_is_linear(unit: str) -> None:
    def timed(length: int) -> float:
        text = (unit * length)[:length]
        started = time.process_time()
        url_credential_spans(text, cut=True)
        return time.process_time() - started

    base = min(timed(4_000) for _ in range(3))
    assert min(timed(16_000) for _ in range(3)) < 10 * base + 0.02


def test_a_longer_value_is_read_no_further_than_the_window(audit_file: Path) -> None:
    started = time.process_time()
    audit.append(
        action="probe", args={"p": "postgresql:/" * 300_000}, cli_equivalent="",
        actor_token_fp="fp",
    )
    assert time.process_time() - started < 5


HEAD = "hunter2" + "-head"


@pytest.mark.parametrize(
    "value",
    [
        # the "@" that shows each is a password lies past what is read
        f"postgresql://admin:{HEAD}{'y' * 30_000}@db/x",
        f"postgresql://admin:{HEAD} more{'y' * 30_000}@db/x",
        f"postgresql:/admin:{HEAD} more {'y ' * 30_000}@db/x",
        f"Password={HEAD} more {'y ' * 30_000};",
        f"https://{HEAD}{'y' * 30_000}@h/d",
        f"{'x' * 9_990} postgresql://admin:{HEAD} {'y' * 30_000}@db/x",
    ],
    ids=["one-run", "space", "collapsed", "keyword", "token", "late"],
)
def test_the_cut_leaves_no_half_of_a_password(audit_file: Path, value: str) -> None:
    record = audit.append(action="probe", args={"p": value}, cli_equivalent="", actor_token_fp="fp")
    assert "hunter2" not in audit_file.read_text()
    assert f"of {len(value):,} characters]" in record["args"]["p"]


SPLIT = "Zq9" + "-tail"


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/kg/ingest", {"capsule_path": f"https://h/x?token=ab'{SPLIT}"}),
        ("/api/admin/rebuild-metadata-db",
         {"confirmed": True, "prefix": f"password=ab'{SPLIT}"}),
        ("/api/admin/rebuild-metadata-db",
         {"confirmed": True, "target_db": f"postgresql://u:ab'{SPLIT}@h/d"}),
        ("/api/admin/rebuild-metadata-db",
         {"confirmed": True, "target_db": f"https://{SPLIT}@h/d"}),
    ],
    ids=["ingest-query", "rebuild-prefix", "rebuild-password", "rebuild-token"],
)
def test_a_quote_does_not_split_a_secret_out_of_the_command(
    tmp_path: Path, audit_file: Path, path: str, body: dict[str, Any]
) -> None:
    _client(tmp_path).post(path, headers=HEADERS, json=body)
    written = audit_file.read_text()
    assert "[REDACTED]" in written
    assert SPLIT not in written


@pytest.mark.parametrize(
    "value",
    [
        f"postgresql://u:ab'{SPLIT}@h/d",
        f"postgresql:/u:ab'{SPLIT}@h/d",
        f"postgresql://u:ab {SPLIT}@h/d",
        f"postgresql://u:ab\n{SPLIT}@h/d",
        f"postgresql://u@corp:ab'{SPLIT}@h/d",
        f"redis://:ab'{SPLIT}@h/0",
        f"https://{SPLIT}@h/d",
        f"https:/{SPLIT}@h/d",
        f"Server=db;Password=ab {SPLIT};Timeout=5",
        f"Pwd=ab\n{SPLIT};",
        f"pass\u200bword={SPLIT}",
    ],
)
def test_more_forms_of_a_credential(audit_file: Path, value: str) -> None:
    quoted = audit.command_line(["nova", "x", value])
    record = audit.append(
        action="probe", args={"p": value}, cli_equivalent=quoted, actor_token_fp="fp",
        error=f"cannot open {value}",
    )
    assert SPLIT not in audit_file.read_text(), record
    old = {"args": {"p": value}, "cli_equivalent": f"nova x {value}", "error": value}
    if "://" in value or ":/" in value:
        assert SPLIT not in json.dumps(redact_record(old, "dashboard"))


LINE_VALUES = [
    f"password=ab'{SPLIT}", f"password='{SPLIT}'", f"{{'token': '{SPLIT}'}}", f"token={SPLIT}\nx",
    f'password="{SPLIT}"', f"https://u:ab'{SPLIT}@h/", f"--token=ab'{SPLIT}", f"--token={SPLIT}",
]


@pytest.mark.parametrize("value", LINE_VALUES)
def test_a_line_is_redacted_by_its_words_before_it_is_quoted(
    audit_file: Path, value: str
) -> None:
    for line in (
        nova_command("nova rollback", "asset", options=[("--to", value)]),
        nova_command("nova unregister", value, options=["--force"]),
        nova_command("nova verify", PurePosixPath("~") / f"d {value}"),
    ):
        record = audit.append(
            action="probe", args={}, cli_equivalent=line, actor_token_fp="fp"
        )
        shown = shlex.split(record["cli_equivalent"])
        assert SPLIT not in audit_file.read_text(), record
        assert "[REDACTED]" in record["cli_equivalent"]
        assert len(shown) == len(line.words), "a word was split or lost"


def test_a_secret_in_the_word_after_its_option_is_masked(audit_file: Path) -> None:
    line = nova_command("nova x", "-n", options=[("--token", f"ab'{SPLIT}"), ("--to", "1.0")])
    record = audit.append(action="probe", args={}, cli_equivalent=line, actor_token_fp="fp")
    assert record["cli_equivalent"] == "nova x --token '[REDACTED]' --to 1.0 -- -n"


@pytest.mark.parametrize(
    "before",
    ["password:", "db_password =", "Bearer", "Authorization: Bearer", "token=", '"api_key":',
     "pass\u200bword:"],
)
def test_a_secret_in_the_word_after_its_name_is_masked(audit_file: Path, before: str) -> None:
    line = nova_command("nova server revoke-role", before, SPLIT)
    record = audit.append(action="probe", args={}, cli_equivalent=line, actor_token_fp="fp")
    assert shlex.split(record["cli_equivalent"])[-1] == "[REDACTED]", record
    assert SPLIT not in audit_file.read_text()


@pytest.mark.parametrize("before", ["alice@corp", "token-reader", "bearers", "my-secret", "a=b"])
def test_a_word_after_an_ordinary_one_is_kept(audit_file: Path, before: str) -> None:
    line = nova_command("nova server revoke-role", before, "writer", options=["--force"])
    record = audit.append(action="probe", args={}, cli_equivalent=line, actor_token_fp="fp")
    assert record["cli_equivalent"] == line


@pytest.mark.parametrize(
    "value", [f"a\n--token {SPLIT}", f"password\n={SPLIT}", f"password\t={SPLIT}", f"a\r\npassword={SPLIT}"]
)
def test_a_line_that_is_no_nova_command_is_masked_before_it_is_escaped(
    audit_file: Path, value: str
) -> None:
    record = audit.append(
        action="probe", args={}, cli_equivalent=f"DELETE /v0/x/{value}/role", actor_token_fp="fp"
    )
    assert SPLIT not in audit_file.read_text(), record
    assert record["cli_equivalent"].isprintable()


def test_a_control_character_is_an_escape_in_a_recorded_line(audit_file: Path) -> None:
    line = nova_command("nova redact", "x\x15id\r")
    record = audit.append(action="probe", args={}, cli_equivalent=line, actor_token_fp="fp")
    assert record["cli_equivalent"] == r"nova redact $'x\025id\r'"


def test_an_ordinary_line_is_recorded_as_it_was_shown(audit_file: Path) -> None:
    line = nova_command(
        "nova capsule delete", "it's $(id)", gap("capsule_id"),
        options=[("--registry", PurePosixPath("~/a b/registry.db")), ("--reason", "=x")],
    )
    record = audit.append(action="probe", args={}, cli_equivalent=line, actor_token_fp="fp")
    assert record["cli_equivalent"] == line
    assert "'<capsule_id>'" in line and "~/'a b/registry.db'" in line


def test_a_long_line_is_cut_after_it_was_redacted(audit_file: Path) -> None:
    line = nova_command("nova x", "a" * 9_990, f"password=ab'{SPLIT}")
    record = audit.append(action="probe", args={}, cli_equivalent=line, actor_token_fp="fp")
    assert SPLIT[:3] not in record["cli_equivalent"]
    assert len(record["cli_equivalent"]) < audit.MAX_FIELD_CHARS + 100


@pytest.mark.parametrize(
    ("path", "body", "action"),
    [
        ("/api/assets/-n/rollback", {"confirmed": True, "to_version": f"password=ab'{SPLIT}"},
         "rollback_asset"),
        ("/api/admin/roles", {"subject": f"password=ab'{SPLIT}", "role": "writer"}, "assign_role"),
    ],
)
def test_a_route_leaves_no_secret_in_its_command(
    tmp_path: Path, audit_file: Path, path: str, body: dict[str, Any], action: str
) -> None:
    _client(tmp_path).post(path, headers=HEADERS, json=body)
    (record,) = _records(audit_file, action)
    assert "[REDACTED]" in record["cli_equivalent"]
    assert SPLIT not in record["cli_equivalent"]


def test_a_credential_as_a_key_or_under_a_key_that_names_it(audit_file: Path) -> None:
    record = audit.append(
        action="probe",
        args={
            "password": SPLIT, "api_key": SPLIT, "db-password": [SPLIT],
            "client_secret": {"v": SPLIT}, f"postgresql://u:{SPLIT}@h/d": 1,
            "key_path": "/home/op/key.pem", "token_id": "tk-1", "tokens": 12,
        },
        cli_equivalent=audit.command_line(["nova", "x", "--token", f"ab'{SPLIT}"]),
        actor_token_fp="fp",
        extra={"Api-Key": SPLIT},
    )
    assert SPLIT not in audit_file.read_text(), record
    assert record["args"]["key_path"] == "/home/op/key.pem"
    assert (record["args"]["token_id"], record["args"]["tokens"]) == ("tk-1", 12)


@pytest.mark.parametrize(
    "value",
    [
        "https://h:8080/a/b", "http://127.0.0.1:8080: version app@1.0.0 not found",
        "ssh://git@github.com/o/r.git", "postgresql://admin@db:5432/x", "s3://bucket/a@b",
        "git@github.com:o/r.git", "support-agent@2.1.0", "password=", "C:/Users/op/a@b",
        "a\u200db",
    ],
)
def test_an_ordinary_value_keeps_its_text(audit_file: Path, value: str) -> None:
    record = audit.append(action="probe", args={"p": value}, cli_equivalent="", actor_token_fp="fp")
    assert record["args"]["p"] == value


def test_a_cancelled_rebuild_is_recorded_and_lets_go_of_the_room(
    tmp_path: Path, audit_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.object_capsule_store import backend_router, rebuild
    from novafabric.serve import mutation_audit

    started, release = threading.Event(), threading.Event()

    def slow(**kwargs: object) -> None:
        started.set()
        release.wait(10)

    monkeypatch.setattr(backend_router, "make_adapter", lambda **kwargs: object())
    monkeypatch.setattr(rebuild, "require_durable_source", lambda adapter: None)
    monkeypatch.setattr(rebuild, "rebuild_metadata_db", slow)
    closed: list[bool] = []

    class Held(ExitStack):
        def close(self) -> None:
            closed.append(True)
            super().close()

    monkeypatch.setattr(mutation_audit, "ExitStack", Held)
    app = _client(tmp_path).app
    (endpoint,) = [
        r.endpoint for r in app.routes  # type: ignore[attr-defined]
        if getattr(r, "path", "") == "/api/admin/rebuild-metadata-db"
    ]

    async def cancel_while_rebuilding() -> None:
        call = asyncio.ensure_future(
            inspect.unwrap(endpoint)(body={"confirmed": True, "backend": "s3"}, actor_fp="fp")
        )
        await asyncio.to_thread(started.wait, 10)
        call.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await call

    asyncio.run(cancel_while_rebuilding())

    (record,) = _records(audit_file, "rebuild_metadata_db")
    assert record["result"] == "error" and "may still finish" in record["error"]
    assert closed


FIRST = "Zq9" + "first-Kp7x"
SECOND = "Wm4" + "second-Rt2y"
#: Forms a secret takes, each with ``{s}`` where it stands.
FORMS = [
    "password={s}",
    "Password=ab {s};",
    "secret='a;{s}'",
    'api_key="{s}"',
    "token: {s}",
    "Cookie: a=1; sid={s}",
    "Authorization: Token {s}",
    "Bearer {s}",
    "postgresql://u:{s}@h/d",
    "postgresql:/u:ab {s}@h/d",
    "postgresql://u:p Cookie: a@b; sid={s}",
    "https://{s}@h/d",
    "https://h/x?token={s}",
    "--token {s}",
    "curl -u admin:{s}",
    "user[password]={s}&a=1",
]


@pytest.mark.parametrize("between", [";", "; ", " ", "\n", "'", '"'])
def test_no_secret_form_hides_the_one_beside_it(between: str) -> None:
    left: list[str] = []
    for one, other in itertools.product(FORMS, FORMS):
        text = one.format(s=FIRST) + between + other.format(s=SECOND)
        old = {"args": {"p": text}, "cli_equivalent": text, "error": text}
        for shown in (audit._safe_text(text), json.dumps(redact_record(old, "dashboard"))):
            if FIRST in shown or SECOND in shown:
                left.append(f"{text!r} -> {shown[:200]!r}")
    assert not left, f"{len(left)} left a secret, such as {left[:6]}"


@pytest.mark.parametrize(
    "text",
    [
        f"password=x Cookie: a=1; sid={SECOND}",
        f"password=x\nCookie: a=1; sid={SECOND}",
        f"postgresql://u:p Cookie: a@b; sid={SECOND}",
        f"password=x secret='a;{SECOND}'",
    ],
)
def test_a_mask_does_not_take_the_name_of_the_next_secret(text: str) -> None:
    assert SECOND not in audit._safe_text(text)


def test_one_long_word_is_told_by_its_length_and_digest(audit_file: Path) -> None:
    word = "a" * (audit._MAX_REDACTED_CHARS + 1)
    record = audit.append(action="probe", args={"p": word}, cli_equivalent="", actor_token_fp="fp")
    shown = record["args"]["p"]
    assert f"of {len(word):,} characters" in shown
    assert hashlib.sha256(word.encode()).hexdigest() in shown


@pytest.mark.parametrize("name", ["password=", "https://u:", "token:", "secret-"])
def test_no_digest_of_a_long_word_that_may_hold_a_secret(audit_file: Path, name: str) -> None:
    """A digest of a short secret among known characters can be guessed back."""
    word = f"{name}hunter2" + "a" * audit._MAX_REDACTED_CHARS
    record = audit.append(action="probe", args={"p": word}, cli_equivalent="", actor_token_fp="fp")
    assert "sha256" not in record["args"]["p"]
    assert f"of {len(word):,} characters" in record["args"]["p"]


def _rebuild_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Any, list[int], threading.Event]:
    """A rebuild that runs until released: how to call it, its runs, and the release."""
    from novafabric.object_capsule_store import backend_router, rebuild

    runs: list[int] = []
    release = threading.Event()

    def slow(**kwargs: object) -> SimpleNamespace:
        runs.append(1)
        release.wait(10)
        return SimpleNamespace(
            failures=0, capsules_found=0, time_to_replay_seconds=0.0, integrity_warnings=()
        )

    monkeypatch.setattr(backend_router, "make_adapter", lambda **kwargs: object())
    monkeypatch.setattr(rebuild, "require_durable_source", lambda adapter: None)
    monkeypatch.setattr(rebuild, "rebuild_metadata_db", slow)
    (endpoint,) = [
        r.endpoint for r in _client(tmp_path).app.routes  # type: ignore[attr-defined]
        if getattr(r, "path", "") == "/api/admin/rebuild-metadata-db"
    ]

    def call() -> Any:
        return asyncio.ensure_future(
            inspect.unwrap(endpoint)(body={"confirmed": True, "backend": "s3"}, actor_fp="fp")
        )

    return call, runs, release


async def _until(done: Any) -> None:
    for _ in range(500):
        if done():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("did not happen")


def test_a_rebuild_is_refused_while_one_runs_even_a_cancelled_one(
    tmp_path: Path, audit_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A thread cannot be stopped: nobody waits behind one that may never end."""
    call, runs, release = _rebuild_call(tmp_path, monkeypatch)

    async def scenario() -> None:
        first = call()
        await _until(lambda: runs)
        for cancelled in (False, True):
            if cancelled:
                first.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await first
            with pytest.raises(HTTPException) as refused:
                await asyncio.wait_for(call(), 2)
            assert refused.value.status_code == 409
        release.set()
        for _ in range(200):
            try:
                assert (await call())["ok"] is True
                return
            except HTTPException:
                await asyncio.sleep(0.01)
        raise AssertionError("the turn was not given back")

    asyncio.run(scenario())
    assert len(runs) == 2
    errors = [r["error"] for r in _records(audit_file, "rebuild_metadata_db") if r.get("error")]
    assert sum("already running" in error for error in errors) >= 2
    assert sum("may still finish" in error for error in errors) == 1


@pytest.mark.parametrize("between", [";", " ", "\n", "'", '"', "/", ""])
def test_a_record_never_shows_more_than_the_line_rules_do(between: str) -> None:
    """What is kept is their answer, or its start and its end around one mark."""
    for one, other in itertools.product(FORMS, FORMS):
        text = one.format(s=FIRST) + between + other.format(s=SECOND)
        theirs, ours = redact_line(text), mask_record_text(text)
        if ours == theirs:
            continue
        marks = [m.start() for m in re.finditer(re.escape("[REDACTED]"), ours)]
        assert any(
            theirs.startswith(ours[:at]) and theirs.endswith(ours[at + len("[REDACTED]") :])
            for at in marks
        ), (text, theirs, ours)


@pytest.mark.parametrize(
    "text",
    [f"Bearer {FIRST}/Bearer {SECOND}", f"pass\u200bword={SECOND}", f"Bea\u200brer {SECOND}"],
)
def test_the_log_and_the_export_read_a_text_alike(audit_file: Path, text: str) -> None:
    record = audit.append(action="probe", args={"p": text}, cli_equivalent="", actor_token_fp="fp")
    old = {"args": {"p": text}, "cli_equivalent": text, "error": text}
    for shown in (json.dumps(record), json.dumps(redact_record(old, "dashboard"))):
        assert FIRST not in shown and SECOND not in shown


@pytest.mark.parametrize(
    "word",
    ["a%70" + "a" * 9_000, "ghp_" + "a1B2" * 10 + "/" + "a" * 9_000],
    ids=["percent", "masked"],
)
def test_no_digest_of_an_encoded_or_masked_long_word(audit_file: Path, word: str) -> None:
    record = audit.append(action="probe", args={"p": word}, cli_equivalent="", actor_token_fp="fp")
    assert "sha256" not in record["args"]["p"]


@pytest.mark.parametrize(
    "mark", ["\u2066", "\u2069", "\u061c", "\ufe0f", "\u034f", "\U000e0041"],
    ids=lambda mark: f"U+{ord(mark):04X}",
)
def test_a_character_that_prints_as_nothing_hides_no_name(audit_file: Path, mark: str) -> None:
    text = f"pass{mark}word={SECOND}"
    record = audit.append(action="probe", args={"p": text}, cli_equivalent="", actor_token_fp="fp")
    assert SECOND not in json.dumps(record, ensure_ascii=False)


@pytest.mark.parametrize(
    "text",
    [
        f"password {SECOND}", f"the Passphrase {SECOND} was refused", 'password "a plain phrase"',
        f"--credential {SECOND}", f"--auth {SECOND}", f"--cookie 'session={SECOND}; a=b'",
        f"--auth={SECOND}", f"--session-cookie {SECOND}", f"['--auth', '{SECOND}']",
    ],
)
def test_a_value_after_a_bare_name_or_option_is_masked(audit_file: Path, text: str) -> None:
    record = audit.append(action="probe", args={"p": text}, cli_equivalent=text, actor_token_fp="fp")
    shown = json.dumps(record)
    assert SECOND not in shown and "plain phrase" not in shown


@pytest.mark.parametrize("word", ["password", "passphrase", "--credential", "--auth", "--cookie"])
def test_the_word_after_a_bare_name_or_option_is_masked(audit_file: Path, word: str) -> None:
    line = audit.command_line(["nova", "probe", word, "onlyletters"])
    assert "onlyletters" not in line


@pytest.mark.parametrize(
    "text",
    [
        "password authentication failed for this user", "the password is required",
        "nova serve --no-auth --port 4321", "nova x --auth-mode oidc", "password_file /etc/x",
    ],
)
def test_words_about_a_password_are_kept(audit_file: Path, text: str) -> None:
    record = audit.append(action="probe", args={"p": text}, cli_equivalent="", actor_token_fp="fp")
    assert record["args"]["p"] == text


def test_a_long_value_is_not_read_to_its_end(audit_file: Path) -> None:
    """4 MiB took two seconds of the event loop: scanned for a name and hashed."""
    long = "a" * (4 * 1024 * 1024)
    started = time.process_time()
    record = audit.append(
        action="probe", args={"run_id": long}, error=long, actor_token_fp="fp",
        cli_equivalent=audit.command_line(["nova", "redact", long]),
    )
    taken = time.process_time() - started
    assert "sha256" not in record["args"]["run_id"]
    assert f"of {len(long):,} characters]" in record["args"]["run_id"]
    assert taken < 0.6, taken


@pytest.mark.parametrize("key", ["subject", "principal"])
def test_a_masked_subject_is_still_told_apart(audit_file: Path, key: str) -> None:
    def recorded(subject: str) -> dict[str, Any]:
        return audit.append(
            action="assign_role", args={key: subject, "role": "admin"}, cli_equivalent="",
            actor_token_fp="fp", resource=f"role:{subject}",
        )

    one, again, other = (recorded(f"api_key:{name}") for name in ("mallory", "mallory", "alice"))
    assert "mallory" not in json.dumps(one)
    assert one["args"][f"{key}_ref"].startswith("hmac-sha256:")
    assert one["args"][f"{key}_ref"] == again["args"][f"{key}_ref"]
    assert one["args"][f"{key}_ref"] != other["args"][f"{key}_ref"]
    assert redact_record(one, "dashboard")["args"][f"{key}_ref"] == one["args"][f"{key}_ref"]
    assert f"{key}_ref" not in recorded("svc:ci-runner")["args"]
