"""The console's preservation, ledger and PII status reads: what they refuse and never touch.

What every operation answers, bounds and leaves unchanged is in ``test_console_read.py``.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import console_read, token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "t" * 32
RUN = "01HZZZZZZZZZZZZZZZZZZZZZZA"
PEPPER = "pepper-of-this-test"
#: Never in an answer: it is only in files outside the capsule directory.
SECRET = "outside-9f27c1"
RESEAL = "/api/console/read/preservation-reseal-verify"
LTV = "/api/console/read/preservation-ltv-verify"
LEDGER = "/api/console/read/ledger-status"
PII = "/api/console/read/pii-status"
ROUTES = (RESEAL, LTV, LEDGER, PII)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = tmp_path / "home"
    (home / "capsules").mkdir(parents=True)
    for name in (
        "NOVAFABRIC_CAPSULE_DIR",
        "NOVAFABRIC_SERVE_TENANCY",
        "NOVAFABRIC_DB_PATH",
        "NOVAFABRIC_SERVE_PATH_ROOTS",
        "NOVA_PII_PEPPER",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home / "nova"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(home / "nova" / "audit.jsonl"))
    yield home


def _client(home: Path) -> TestClient:
    """The server's own token, which holds ``admin``."""
    app = create_app(token=TOKEN, capsule_dir=home / "capsules", console_read_enabled=True)
    return TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"Authorization": f"Bearer {TOKEN}"},
        raise_server_exceptions=False,
    )


def _post(client: TestClient, route: str, run_id: str = RUN) -> Any:
    return client.post(route, json={"run_id": run_id})


def _run(home: Path, run_id: str = RUN, **fields: Any) -> Path:
    directory = home / "capsules" / run_id
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "capsule.yaml").write_text(
        json.dumps({"run_id": run_id, **fields}), encoding="utf-8"
    )
    return directory


def _manifest_of_pii(directory: Path, hmac: str = "sha256:" + "0" * 64) -> None:
    entry = {
        "field_path": "model_calls[0].messages[0].content",
        "detection_rule_id": "EMAIL",
        "legal_basis": "gdpr-art17",
        "redacted_at_utc": "2026-07-15T09:00:00Z",
        "subject_id_hmac": hmac,
    }
    (directory / "redaction_manifest.json").write_text(
        json.dumps({"capsule_id": directory.name, "entries": [entry]}), encoding="utf-8"
    )


def _says_nothing_of(response: Any, tmp_path: Path) -> None:
    for secret in (str(tmp_path), SECRET, "Traceback"):
        assert secret not in response.text


@pytest.mark.parametrize("route", ROUTES)
def test_a_name_that_is_not_one_run_is_refused(home: Path, tmp_path: Path, route: str) -> None:
    _run(tmp_path, "elsewhere")
    client = _client(home)

    for run_id, status in (("a/b", 400), ("no-such-run", 404), ("../elsewhere", 422)):
        response = _post(client, route, run_id)
        assert response.status_code == status, f"{run_id}: {response.text}"
        _says_nothing_of(response, tmp_path)


@pytest.mark.parametrize("route", ROUTES)
def test_a_linked_run_directory_outside_the_roots_is_refused(
    home: Path, tmp_path: Path, route: str
) -> None:
    outside = _run(tmp_path, "outside", note=SECRET)
    (home / "capsules" / "linked").symlink_to(outside, target_is_directory=True)

    response = _post(_client(home), route, "linked")

    assert response.status_code == 403, response.text
    _says_nothing_of(response, tmp_path)


@pytest.mark.parametrize("route", ROUTES)
def test_a_symlinked_manifest_is_never_followed(home: Path, tmp_path: Path, route: str) -> None:
    outside = _run(tmp_path, "outside", note=SECRET)
    run = home / "capsules" / RUN
    run.mkdir()
    (run / "capsule.yaml").symlink_to(outside / "capsule.yaml")

    response = _post(_client(home), route)

    assert response.status_code == 403, response.text
    _says_nothing_of(response, tmp_path)


@pytest.mark.parametrize("route", [RESEAL, LTV])
@pytest.mark.parametrize("facets", [None, {}, {"other": {}}])
def test_a_run_without_a_preservation_record_is_not_found(
    home: Path, route: str, facets: object
) -> None:
    _run(home, **({} if facets is None else {"facets": facets}))

    response = _post(_client(home), route)

    assert response.status_code == 404, response.text
    assert "preservation" in response.json()["detail"]


@pytest.mark.parametrize("route", [RESEAL, LTV])
@pytest.mark.parametrize(
    "block",
    [SECRET, {"preservation_id": SECRET}, [SECRET]],
    ids=["text", "incomplete", "list"],
)
def test_a_preservation_record_that_cannot_be_used_is_not_repeated(
    home: Path, tmp_path: Path, route: str, block: object
) -> None:
    _run(home, facets={"preservation": block})

    response = _post(_client(home), route)

    assert response.status_code == 422, response.text
    _says_nothing_of(response, tmp_path)


def test_a_run_without_sidecar_chains_has_no_streams(home: Path) -> None:
    directory = _run(home)
    (directory / "model-calls.jsonl").write_text("{}\n", encoding="utf-8")

    response = _post(_client(home), LEDGER)

    assert response.status_code == 200, response.text
    assert response.json()["result"] == {"streams": []}


@pytest.mark.parametrize("linked", [".ledger", "chain", "stream"])
def test_a_link_in_a_ledger_is_never_followed(home: Path, tmp_path: Path, linked: str) -> None:
    from novafabric.trust.ledger._chain import write_chain

    directory = _run(home)
    stream = directory / "model-calls.jsonl"
    stream.write_text(f'{{"n": "{SECRET}"}}\n', encoding="utf-8")
    write_chain(directory, "model-calls")
    target = {
        ".ledger": directory / ".ledger",
        "chain": directory / ".ledger" / "model-calls.chain.json",
        "stream": stream,
    }[linked]
    outside = tmp_path / SECRET
    target.rename(outside)
    target.symlink_to(outside, target_is_directory=outside.is_dir())

    response = _post(_client(home), LEDGER)

    assert response.status_code == (422 if linked == "chain" else 403), response.text
    _says_nothing_of(response, tmp_path)


def test_streams_over_the_size_limit_are_refused_before_they_are_read(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.trust.ledger import _chain

    directory = _run(home)
    (directory / "model-calls.jsonl").write_text("{}\n" * 100, encoding="utf-8")
    _chain.write_chain(directory, "model-calls")
    monkeypatch.setattr(console_read, "_MAX_LEDGER_BYTES", 100)
    read: list[str] = []
    monkeypatch.setattr(_chain, "read_capsule_file", lambda *a, **k: read.append("read"))

    response = _post(_client(home), LEDGER)

    assert response.status_code == 413, response.text
    assert "nova ledger status" in response.json()["detail"]
    assert read == []


TOO_LARGE = (
    "ledger.status: the evidence streams of this run are over the read limit; "
    "`nova ledger status` prints it"
)


def _ledger_of(directory: Path, *streams: str) -> None:
    from novafabric.trust.ledger._chain import write_chain

    for stream in streams:
        (directory / f"{stream}.jsonl").write_text("{}\n" * 3, encoding="utf-8")
        write_chain(directory, stream)


def _chains_built(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The streams a chain is built of from here on."""
    from novafabric.trust.ledger import _chain

    built: list[str] = []
    real = _chain.build_chain

    def spy(capsule_dir: Path, stream: str) -> Any:
        built.append(stream)
        return real(capsule_dir, stream)

    monkeypatch.setattr(_chain, "build_chain", spy)
    return built


@pytest.mark.parametrize("held", ["records of the streams", "commas of a chain"])
def test_a_ledger_over_the_record_limit_is_refused_before_a_chain_is_built(
    home: Path, monkeypatch: pytest.MonkeyPatch, held: str
) -> None:
    directory = _run(home)
    _ledger_of(directory, "model-calls", "tool-calls")  # six records together
    client = _client(home)
    if held == "commas of a chain":
        chain = directory / ".ledger" / "tool-calls.chain.json"
        chain.write_text(json.dumps([0] * 100), encoding="utf-8")  # no entry at all
        monkeypatch.setattr(console_read, "_MAX_CHAIN_COMMAS", 50)
    else:
        monkeypatch.setattr(console_read, "_MAX_LEDGER_RECORDS", 5)
    built = _chains_built(monkeypatch)

    response = _post(client, LEDGER)

    assert response.status_code == 413, response.text
    assert response.json()["detail"] == TOO_LARGE
    assert built == []


def test_a_ledger_at_the_record_limit_is_read(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ledger_of(_run(home), "model-calls", "tool-calls")
    monkeypatch.setattr(console_read, "_MAX_LEDGER_RECORDS", 6)

    response = _post(_client(home), LEDGER)

    assert response.status_code == 200, response.text
    assert [row["record_count"] for row in response.json()["result"]["streams"]] == [3, 3]


def test_the_deadline_stops_a_ledger_read_between_streams(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ledger_of(_run(home), "model-calls", "tool-calls")
    client = _client(home)
    built = _chains_built(monkeypatch)

    def check(stores: object) -> None:
        if built:  # the time is up once the first stream is read
            raise TimeoutError

    monkeypatch.setattr(console_read, "_check_time", check)

    response = _post(client, LEDGER)

    assert response.status_code == 504, response.text
    assert built == ["model-calls"]


def test_a_reader_gets_a_stream_file_name_cleaned(home: Path) -> None:
    name = "password=hunter2-of-the-run"
    _ledger_of(_run(home), name)
    client = _client(home)
    secret = "issued-read-" + "k" * 24
    token_store.issue("test-read", secret, "read")

    whole = _post(client, LEDGER).json()["result"]["streams"]
    client.headers["Authorization"] = f"Bearer {secret}"
    response = _post(client, LEDGER)

    assert response.status_code == 200, response.text
    assert "hunter2" not in response.text
    assert [row["stream"] for row in whole] == [name]
    shown = response.json()["result"]["streams"]
    # Only the name is changed: the head and the state are what the command prints.
    assert [{**row, "stream": name} for row in shown] == whole


def test_pii_status_is_for_admin_only(home: Path) -> None:
    _run(home)
    secret = "issued-operate-" + "k" * 20
    token_store.issue("test-operate", secret, "operate")

    response = _client(home).post(
        PII, json={"run_id": RUN}, headers={"Authorization": f"Bearer {secret}"}
    )

    assert response.status_code == 403, response.text


def test_without_a_key_store_none_is_made(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_PII_PEPPER", PEPPER)
    _manifest_of_pii(_run(home))

    response = _post(_client(home), PII)

    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert result["dek_store_present"] is False
    assert [s["dek_state"] for s in result["subjects"]] == ["erased"]
    assert not (home / "nova" / "dek.db").exists()


def _key_store(home: Path) -> Path:
    from novafabric.pii.dek import open_dek_store

    store = open_dek_store()
    store.get_or_create_dek("subject-one")
    store.close()
    return home / "nova" / "dek.db"


def test_no_key_leaves_the_key_store(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sqlite3

    monkeypatch.setenv("NOVA_PII_PEPPER", PEPPER)
    database = _key_store(home)
    with sqlite3.connect(database) as conn:
        (key,) = conn.execute("SELECT dek_hex FROM data_subject_deks").fetchone()
    conn.close()
    _manifest_of_pii(_run(home))

    response = _post(_client(home), PII)

    assert response.status_code == 200, response.text
    for value in (key, "subject-one", PEPPER):
        assert value not in response.text


def test_a_key_store_that_only_a_copy_could_read_is_not_copied(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A copy of ``dek.db`` would be a copy of the keys, which an erasure would not reach."""
    from novafabric import _sqlite_snapshot

    monkeypatch.setenv("NOVA_PII_PEPPER", PEPPER)
    database = _key_store(home)
    # A WAL that a killed process left, without its index.
    database.with_name("dek.db-wal").write_bytes(b"x" * 100)
    _manifest_of_pii(_run(home))
    copied: list[object] = []
    monkeypatch.setattr(_sqlite_snapshot, "_copy_once", lambda *a: copied.append(a))

    response = _post(_client(home), PII)

    assert response.status_code == 503, response.text
    assert "key store" in response.json()["detail"]
    assert copied == []
    assert not database.with_name("dek.db-shm").exists()
    _says_nothing_of(response, tmp_path)


def test_a_key_store_in_use_is_read_where_it_is(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric import _sqlite_snapshot
    from novafabric.pii.dek import open_dek_store

    monkeypatch.setenv("NOVA_PII_PEPPER", PEPPER)
    _manifest_of_pii(_run(home))
    store = open_dek_store()
    store.get_or_create_dek("subject-one")
    copied: list[object] = []
    monkeypatch.setattr(_sqlite_snapshot, "_copy_once", lambda *a: copied.append(a))
    try:
        assert (home / "nova" / "dek.db-wal").exists()
        response = _post(_client(home), PII)
    finally:
        store.close()

    assert response.status_code == 200, response.text
    # The one key is of nobody the manifest names: the state is not a claim of erasure.
    assert [s["dek_state"] for s in response.json()["result"]["subjects"]] == ["unknown"]
    assert copied == []


def test_a_linked_key_store_is_refused(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_PII_PEPPER", PEPPER)
    database = _key_store(home)
    outside = tmp_path / SECRET
    database.rename(outside)
    database.symlink_to(outside)
    _manifest_of_pii(_run(home))

    response = _post(_client(home), PII)

    assert response.status_code == 422, response.text
    _says_nothing_of(response, tmp_path)


def test_a_linked_redaction_manifest_is_never_followed(home: Path, tmp_path: Path) -> None:
    outside = _run(tmp_path, "outside")
    _manifest_of_pii(outside, hmac=SECRET)
    run = _run(home)
    (run / "redaction_manifest.json").symlink_to(outside / "redaction_manifest.json")

    response = _post(_client(home), PII)

    assert response.status_code == 403, response.text
    _says_nothing_of(response, tmp_path)


def test_a_redaction_manifest_that_cannot_be_used_is_not_repeated(
    home: Path, tmp_path: Path
) -> None:
    (_run(home) / "redaction_manifest.json").write_text(f'{{"{SECRET}": 1}}', encoding="utf-8")

    response = _post(_client(home), PII)

    assert response.status_code == 422, response.text
    _says_nothing_of(response, tmp_path)


def test_an_erased_subject_is_reported_as_the_command_reports_it(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from novafabric.cli.pii_erase import app

    monkeypatch.setenv("NOVA_PII_PEPPER", PEPPER)
    directory = _run(home)
    _manifest_of_pii(directory)  # no key store: the subject's key is gone
    printed = CliRunner().invoke(app, ["status", str(directory), "--json"])
    assert printed.exit_code == 0, printed.output

    result = _post(_client(home), PII).json()["result"]

    expected = json.loads(printed.stdout)
    expected.pop("generated_at")
    result.pop("generated_at")
    assert result == expected


def test_a_redaction_manifest_over_the_size_limit_is_413(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _manifest_of_pii(_run(home))
    monkeypatch.setattr(console_read, "_MAX_REDACTION_BYTES", 10)

    response = _post(_client(home), PII)

    assert response.status_code == 413, response.text
    assert "redaction_manifest.json" in response.json()["detail"]
