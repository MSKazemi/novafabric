"""The console reads of ``energy verify``, ``ledger verify``, ``kg query`` and ``kg audit``.

That each answers what its command prints, changes no byte and needs its scope is in
``test_console_read.py``; which run a request can reach is in
``test_console_read_runid.py``. These are their verdicts and their limits.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from novafabric.cli.energy import app as energy_app  # noqa: E402
from novafabric.cli.ledger import ledger_app  # noqa: E402
from novafabric.compliance.export import _seal_guard  # noqa: E402
from novafabric.energy._receipt import ActionKind, ActionRef, unavailable_receipt  # noqa: E402
from novafabric.evidence.signing import LocalSigner, generate_keypair  # noqa: E402
from novafabric.serve import console_read, reader_text, token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.trust.ledger._anchor import anchor_capsule  # noqa: E402
from novafabric.trust.ledger._seal_binding import SEAL_BINDING_KEY  # noqa: E402
from novafabric.trust.novaseal.capsule_verify import SealVerdict  # noqa: E402

TOKEN = "t" * 32
RUN = "01HZZZZZZZZZZZZZZZZZZZZZZA"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = tmp_path / "home"
    (home / "capsules").mkdir(parents=True)
    for name in (
        "NOVAFABRIC_CAPSULE_DIR",
        "NOVAFABRIC_SERVE_TENANCY",
        "NOVAFABRIC_DB_PATH",
        "NOVA_KG_PATH",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home / "nova"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(home / "nova" / "audit.jsonl"))
    yield home


def _client(home: Path) -> TestClient:
    app = create_app(token=TOKEN, capsule_dir=home / "capsules", console_read_enabled=True)
    return TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"Authorization": f"Bearer {TOKEN}"},
        raise_server_exceptions=False,
    )


def _run(home: Path) -> Path:
    directory = home / "capsules" / RUN
    directory.mkdir(exist_ok=True)
    (directory / "capsule.yaml").write_text(json.dumps({"run_id": RUN}), encoding="utf-8")
    return directory


def _post(home: Path, slug: str, params: dict[str, Any]) -> Any:
    return _client(home).post(f"/api/console/read/{slug}", json=params)


def _read(home: Path, slug: str, params: dict[str, Any]) -> Any:
    """As :func:`_post`, for a caller with the ``read`` scope only."""
    client = _client(home)
    secret = "issued-read-" + "k" * 20
    token_store.issue("test-read", secret, "read")
    client.headers["Authorization"] = f"Bearer {secret}"
    return client.post(f"/api/console/read/{slug}", json=params)


def _tree(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


# ---------------------------------------------------------------------------
# energy verify
# ---------------------------------------------------------------------------


def _receipt(number: int = 1, **changes: Any) -> dict[str, Any]:
    receipt = unavailable_receipt(
        action_ref=ActionRef(kind=ActionKind.MODEL_CALL, id=f"call-{number}"),
        run_id=RUN,
        capsule_id=RUN,
        node_id="n1",
    ).to_record()
    return {**receipt, **changes}


def _receipts(directory: Path, *lines: str) -> None:
    (directory / "energy-receipts.jsonl").write_text(
        "".join(line + "\n" for line in lines), encoding="utf-8"
    )


def _energy(home: Path) -> tuple[Any, Any]:
    """The console's answer and the command's, for the same run."""
    response = _post(home, "energy-verify", {"run_id": RUN})
    command = CliRunner().invoke(
        energy_app, ["verify", str(home / "capsules" / RUN), "--json"]
    )
    return response, command


def test_an_edited_receipt_fails_in_both(home: Path) -> None:
    _receipts(_run(home), json.dumps(_receipt(wall_clock_s=99.0)))

    response, command = _energy(home)

    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert result == json.loads(command.stdout)
    assert (result["verdict"], result["exit_code"], command.exit_code) == ("failed", 3, 3)
    assert result["reason"] == "receipt_integrity"
    assert "payload_hash mismatch" in result["failures"][0]["errors"][0]


def test_a_line_that_is_not_a_receipt_is_named_by_number_only(home: Path) -> None:
    _receipts(_run(home), json.dumps(_receipt()), '{"secret_value": "hunter2"}')

    response, command = _energy(home)

    result = response.json()["result"]
    assert result == json.loads(command.stdout)
    assert (result["verdict"], result["unreadable_line"], command.exit_code) == ("failed", 2, 3)
    assert "hunter2" not in response.text and "hunter2" not in command.stdout


def test_a_run_with_no_receipt_is_not_a_pass(home: Path) -> None:
    _run(home)

    response, command = _energy(home)

    assert response.json()["result"]["verdict"] == "no_receipts"
    assert response.json()["warnings"]
    assert command.exit_code == 0


def test_a_long_recorded_text_is_not_repeated_whole(home: Path) -> None:
    _receipts(_run(home), json.dumps(_receipt(payload_hash="x" * 100_000)))

    response, _command = _energy(home)

    assert response.json()["result"]["verdict"] == "failed"
    assert len(response.content) < 4_000


def test_many_bad_receipts_are_cut_and_counted(home: Path) -> None:
    lines = [json.dumps(_receipt(n, payload_hash="")) for n in range(2_000)]
    _receipts(_run(home), *lines)

    body = _post(home, "energy-verify", {"run_id": RUN}).json()

    assert body["truncated"] is True
    assert body["result"]["receipts_failed"] == 2_000
    assert len(body["result"]["failures"]) == console_read.MAX_LISTED_ROWS


def test_a_receipts_file_over_the_limit_is_refused(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _receipts(_run(home), json.dumps(_receipt()))
    monkeypatch.setattr(console_read, "_MAX_LOG_BYTES", 10)

    assert _post(home, "energy-verify", {"run_id": RUN}).status_code == 413


# ---------------------------------------------------------------------------
# ledger verify
# ---------------------------------------------------------------------------


def _anchored(home: Path, tmp_path: Path) -> tuple[Path, Path]:
    """A run with an anchored ledger of two records, and the signer's public key file."""
    directory = _run(home)
    (directory / "tool-calls.jsonl").write_text('{"n": 1}\n{"n": 2}\n', encoding="utf-8")
    private, public = generate_keypair(tmp_path / "keys")
    anchor_capsule(directory, LocalSigner(private), node_id="n1", epoch=0)
    return directory, public


def _ledger(home: Path, public: Path | None = None) -> tuple[Any, Any]:
    params: dict[str, Any] = {"run_id": RUN}
    arguments = ["verify", str(home / "capsules" / RUN), "--json"]
    if public is not None:
        params["public_key"] = public.read_text(encoding="ascii")
        arguments += ["--pubkey", str(public)]
    return _post(home, "ledger-verify", params), CliRunner().invoke(ledger_app, arguments)


def test_without_a_key_the_ledger_is_not_verified(home: Path, tmp_path: Path) -> None:
    _anchored(home, tmp_path)

    response, command = _ledger(home)

    result = response.json()["result"]
    assert result == json.loads(command.stdout)
    assert (result["verdict"], result["signature_checked"]) == ("structure_only", False)
    assert any("not verified" in w for w in response.json()["warnings"])


def test_with_the_signers_key_it_is(home: Path, tmp_path: Path) -> None:
    _directory, public = _anchored(home, tmp_path)

    response, command = _ledger(home, public)

    result = response.json()["result"]
    assert result == json.loads(command.stdout)
    assert (result["verdict"], result["records_checked"], command.exit_code) == ("verified", 2, 0)


def test_another_key_fails(home: Path, tmp_path: Path) -> None:
    _anchored(home, tmp_path)
    _private, other = generate_keypair(tmp_path / "other")

    response, command = _ledger(home, other)

    result = response.json()["result"]
    assert (result["verdict"], result["exit_code"], command.exit_code) == ("failed", 6, 6)


@pytest.mark.parametrize(
    ("damage", "verdict", "exit_code"),
    [
        (lambda d: (d / "tool-calls.jsonl").write_text('{"n": 9}\n{"n": 2}\n'), "failed", 3),
        (lambda d: (d / "tool-calls.jsonl").unlink(), "failed", 5),
        (lambda d: (d / ".ledger" / "tool-calls.chain.json").unlink(), "failed", 5),
        (lambda d: (d / ".ledger" / "tool-calls.chain.json").write_text("{x"), "failed", 3),
        (lambda d: (d / ".ledger" / "checkpoint.json").unlink(), "no_checkpoint", 10),
    ],
)
def test_a_damaged_ledger_names_no_path(
    home: Path, tmp_path: Path, damage: Any, verdict: str, exit_code: int
) -> None:
    directory, _public = _anchored(home, tmp_path)
    damage(directory)

    response, command = _ledger(home)

    result = response.json()["result"]
    assert result == json.loads(command.stdout)
    assert (result["verdict"], result["exit_code"]) == (verdict, exit_code)
    assert str(tmp_path) not in response.text and str(tmp_path) not in command.stdout
    assert "Expecting" not in response.text


def test_a_file_no_head_covers_is_said(home: Path, tmp_path: Path) -> None:
    directory, public = _anchored(home, tmp_path)
    (directory / "later.jsonl").write_text("{}\n", encoding="utf-8")

    response, _command = _ledger(home, public)

    assert response.json()["result"]["unanchored_streams"] == ["later.jsonl"]
    assert any("not covered" in w for w in response.json()["warnings"])


def _repeat_heads(directory: Path, times: int) -> None:
    path = directory / ".ledger" / "checkpoint.json"
    checkpoint = json.loads(path.read_text(encoding="utf-8"))
    checkpoint["streams"] = checkpoint["streams"][:1] * times
    path.write_text(json.dumps(checkpoint), encoding="utf-8")


def test_a_checkpoint_naming_a_stream_too_often_is_refused(home: Path, tmp_path: Path) -> None:
    directory, _public = _anchored(home, tmp_path)
    _repeat_heads(directory, console_read.MAX_LISTED_ROWS + 1)

    assert _post(home, "ledger-verify", {"run_id": RUN}).status_code == 413


@pytest.mark.parametrize(
    ("limit", "value"),
    [
        ("_MAX_LEDGER_BYTES", 10),
        ("_MAX_LEDGER_RECORDS", 1),
        ("_MAX_CHAIN_COMMAS", 1),
        ("_MAX_STORED_RECORD_BYTES", 10),
    ],
)
def test_each_stream_is_held_to_the_limits(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str, value: int
) -> None:
    _anchored(home, tmp_path)
    monkeypatch.setattr(console_read, limit, value)

    response = _post(home, "ledger-verify", {"run_id": RUN})

    assert response.status_code == 413, response.text
    assert str(tmp_path) not in response.text


def test_attestation_lines_are_bounded_when_a_root_key_checks_each(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory, public = _anchored(home, tmp_path)
    (directory / "attestations.jsonl").write_text("{}\n{}\n", encoding="utf-8")
    monkeypatch.setattr(console_read, "_MAX_ATTESTATION_LINES", 1)
    key = public.read_text(encoding="ascii")

    response = _post(home, "ledger-verify", {"run_id": RUN, "root_public_key": key})

    assert response.status_code == 413, response.text


def test_a_deadline_in_the_attestation_lines_is_no_verdict(tmp_path: Path) -> None:
    """``TimeoutError`` is an ``OSError``, which the line check turns into a finding."""
    from novafabric.trust.ledger._verify import verify_ledger

    directory = tmp_path / "run"
    directory.mkdir()
    (directory / "capsule.yaml").write_text("run_id: x\n", encoding="utf-8")
    (directory / "tool-calls.jsonl").write_text("{}\n", encoding="utf-8")
    private, public = generate_keypair(tmp_path / "keys")
    anchor_capsule(directory, LocalSigner(private), node_id="n1", epoch=0)
    (directory / "attestations.jsonl").write_text("{}\n", encoding="utf-8")

    def late() -> None:
        raise TimeoutError

    with pytest.raises(TimeoutError):
        verify_ledger(directory, root_public_pem=public.read_bytes(), check=late)


@pytest.mark.parametrize("name", ["public_key", "root_public_key"])
def test_a_private_key_or_a_path_is_not_taken(home: Path, tmp_path: Path, name: str) -> None:
    private, _public = generate_keypair(tmp_path / "keys")
    _run(home)
    for value in (private.read_text(encoding="ascii"), str(private)):
        response = _post(home, "ledger-verify", {"run_id": RUN, name: value})

        assert response.status_code == 422, response.text


# ---------------------------------------------------------------------------
# The knowledge graph
# ---------------------------------------------------------------------------


def _graph_path(home: Path) -> Path:
    return home / "capsules" / ".nova" / "kg" / "nova_kg.kuzu"


def _graph(home: Path, models: int = 2) -> Path:
    pytest.importorskip("kuzu")
    from novafabric.kg.store import KGStore

    path = _graph_path(home)
    store = KGStore(path)
    store.init_schema()
    for number in range(models):
        store.upsert_calls_edge("agent-a", f"model-{number:04d}", 1, 0, 0.0, "")
    store.close()
    return path


@pytest.mark.parametrize(
    ("slug", "params"), [("kg-query", {"agent_id": "agent-a"}), ("kg-audit", {})]
)
def test_an_absent_graph_is_said_and_not_created(
    home: Path, tmp_path: Path, slug: str, params: dict[str, Any]
) -> None:
    response = _post(home, slug, params)

    assert response.status_code == 200, response.text
    assert response.json()["warnings"]
    assert response.json()["result"].get("store_health") != "ok"
    assert not _graph_path(home).parent.exists()


def test_the_command_does_not_create_the_graph_it_queries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("kuzu")
    from novafabric.cli.kg import kg_app

    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(kg_app, ["query", "agent-a"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["models"] == []
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("slug", "params"), [("kg-query", {"agent_id": "agent-a"}), ("kg-audit", {})]
)
@pytest.mark.parametrize("content", [b"not a graph store" * 1000, b""])
def test_a_store_that_cannot_be_read_is_an_error_and_stays_as_it_is(
    home: Path, tmp_path: Path, slug: str, params: dict[str, Any], content: bytes
) -> None:
    pytest.importorskip("kuzu")
    _graph_path(home).parent.mkdir(parents=True)
    _graph_path(home).write_bytes(content)
    client = _client(home)
    before = _tree(tmp_path / "home" / "capsules")

    response = client.post(f"/api/console/read/{slug}", json=params)

    assert response.status_code == 422, response.text
    assert str(tmp_path) not in response.text
    assert _tree(tmp_path / "home" / "capsules") == before
    # The graph is not paused for it: a writer may be able to open what a read cannot.
    assert client.app.state.kg_worker.disabled_reason is None  # type: ignore[attr-defined]


def test_a_long_list_of_an_agent_is_cut(home: Path) -> None:
    _graph(home, models=console_read.MAX_LISTED_ROWS + 5)

    body = _post(home, "kg-query", {"agent_id": "agent-a"}).json()

    assert body["truncated"] is True
    assert len(body["result"]["models"]) == console_read.MAX_LISTED_ROWS


def test_an_audit_of_an_empty_graph_says_that_nothing_was_checked(home: Path) -> None:
    _graph(home, models=0)

    body = _post(home, "kg-audit", {}).json()

    assert body["result"]["issues"] == []
    assert any("nothing to check" in w for w in body["warnings"])
    assert "db_path" not in body["result"]


def test_a_store_opened_never_to_write_is_not_made(tmp_path: Path) -> None:
    pytest.importorskip("kuzu")
    from novafabric.kg.store import KGStore

    with pytest.raises(FileNotFoundError):
        KGStore(tmp_path / "kg" / "store.kuzu", never_write=True)

    assert list(tmp_path.iterdir()) == []


# ---------------------------------------------------------------------------
# A recorded text is cleaned whole, then cut
# ---------------------------------------------------------------------------

MAIL = "jane.roe@example.org"
ACCESS_KEY = "AKIA" + "Q7RSTUVWXYZ23456"  # in two pieces: push protection
#: Each puts a cut at 300 characters inside a value.
ACROSS_THE_CUT = [(MAIL + " ") * 40, "x" * 290 + " " + ACCESS_KEY, "x" * 295 + " " + MAIL]


def _assert_no_part(response: Any) -> None:
    assert response.status_code == 200, response.text
    assert "jane" not in response.text
    assert ACCESS_KEY[:6] not in response.text


@pytest.mark.parametrize("value", ACROSS_THE_CUT, ids=["addresses", "key", "address"])
def test_a_reader_gets_no_part_of_a_value_in_a_receipt(home: Path, value: str) -> None:
    _receipts(_run(home), json.dumps(_receipt(receipt_id=value, payload_hash="")))

    response = _read(home, "energy-verify", {"run_id": RUN})

    _assert_no_part(response)
    assert len(response.json()["result"]["failures"][0]["receipt_id"]) <= 303


def test_a_text_too_long_to_clean_is_withheld_whole(home: Path) -> None:
    value = "x" * reader_text.MAX_CHECKED_CHARS + " " + MAIL
    _receipts(_run(home), json.dumps(_receipt(receipt_id=value, payload_hash="")))

    response = _read(home, "energy-verify", {"run_id": RUN})

    _assert_no_part(response)
    assert response.json()["result"]["failures"][0]["receipt_id"].startswith("[withheld")


def test_the_console_cuts_a_long_text_and_the_command_prints_it_whole(home: Path) -> None:
    value = (MAIL + " ") * 40
    _receipts(_run(home), json.dumps(_receipt(receipt_id=value, payload_hash="")))

    response, command = _energy(home)
    printed = CliRunner().invoke(energy_app, ["verify", str(home / "capsules" / RUN)])

    body = response.json()
    assert body["result"]["failures"][0]["receipt_id"] == value[:300] + "..."
    assert any("cut after 300 characters" in w for w in body["warnings"])
    assert json.loads(command.stdout)["failures"][0]["receipt_id"] == value
    assert f"[{value}]" in printed.stdout


def test_a_text_over_what_is_cleaned_is_still_printed_whole(home: Path) -> None:
    value = "x" * (2 * reader_text.MAX_CHECKED_CHARS)
    _receipts(_run(home), json.dumps(_receipt(receipt_id=value, payload_hash="")))

    _response, command = _energy(home)

    assert json.loads(command.stdout)["failures"][0]["receipt_id"] == value


def test_the_row_limit_counts_each_text_as_it_is_shown(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = [json.dumps(_receipt(n, receipt_id="x" * 5_000, payload_hash="")) for n in range(20)]
    _receipts(_run(home), *lines)
    # Room for the 20 rows as they are shown, and for only a few as they are recorded.
    monkeypatch.setattr(
        console_read, "MAX_RESPONSE_BYTES", console_read._ENVELOPE_BYTES + 20_000
    )

    body = _post(home, "energy-verify", {"run_id": RUN}).json()

    assert (len(body["result"]["failures"]), body["truncated"]) == (20, False)


#: A text that the cleaner is slowest on, just under what it searches.
_SLOW_TO_CLEAN = "/a " * 5_400


def test_a_reader_gets_the_verdict_when_the_texts_cannot_all_be_cleaned_in_time(
    home: Path,
) -> None:
    lines = [
        json.dumps(_receipt(n, receipt_id=_SLOW_TO_CLEAN, payload_hash="0" * 64))
        for n in range(50)
    ]
    _receipts(_run(home), *lines)

    response = _read(home, "energy-verify", {"run_id": RUN})

    assert response.status_code == 200, response.text[:200]
    result = response.json()["result"]
    assert (result["verdict"], result["receipts_failed"]) == ("failed", 50)
    assert len(result["failures"]) == 50


def test_a_text_not_cleaned_in_time_is_withheld_and_the_verdict_stays(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A clock that only cleaning moves, so the runner's speed plays no part.
    clock = [1000.0]

    def slow(text: str) -> str:
        clock[0] += 0.1
        return text

    monkeypatch.setattr(console_read, "clean_text", slow)
    monkeypatch.setattr(console_read, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    stores = replace(console_read.ReadStores.of_this_server(), deadline=1001.0)
    failure = {"receipt_id": "one", "errors": ["two"]}

    cleaned = console_read._verdict_for_reader(
        stores, {"verdict": "failed", "failures": [failure] * 20}
    )

    # Cleaning stopped at half of the time, with the rest left to answer in.
    assert clock[0] < 1000.7
    assert cleaned["verdict"] == "failed"
    assert cleaned["failures"][0] == failure
    assert cleaned["failures"][-1]["receipt_id"].startswith("[withheld")
    assert cleaned["failures"][-1]["errors"][0].startswith("[withheld")


def _checkpoint(directory: Path, change: Any) -> None:
    path = directory / ".ledger" / "checkpoint.json"
    checkpoint = json.loads(path.read_text(encoding="utf-8"))
    change(checkpoint)
    path.write_text(json.dumps(checkpoint), encoding="utf-8")


def _long_head(checkpoint: dict[str, Any]) -> None:
    head = next(key for key in checkpoint["streams"][0] if "head" in key)
    checkpoint["streams"][0][head] = (MAIL + " ") * 40


def _seal_named(checkpoint: dict[str, Any]) -> None:
    checkpoint.setdefault("extensions", {})[SEAL_BINDING_KEY] = MAIL


@pytest.mark.parametrize("change", [_long_head, _seal_named], ids=["head", "seal"])
def test_a_reader_gets_no_part_of_a_value_in_a_checkpoint(
    home: Path, tmp_path: Path, change: Any
) -> None:
    directory, _public = _anchored(home, tmp_path)
    _checkpoint(directory, change)

    response = _read(home, "ledger-verify", {"run_id": RUN})

    _assert_no_part(response)
    assert response.json()["result"]["verdict"] == "failed"


def test_a_reader_gets_no_part_of_an_attestation_keyid(home: Path, tmp_path: Path) -> None:
    directory, public = _anchored(home, tmp_path)
    signature = {"sig": "eHh4eA==", "keyid": "a" * 68 + " " + MAIL}
    (directory / "attestations.jsonl").write_text(json.dumps({"signature": signature}) + "\n")

    response = _read(
        home, "ledger-verify", {"run_id": RUN, "root_public_key": public.read_text()}
    )

    _assert_no_part(response)
    assert "keyid" in response.json()["result"]["reasons"][0]


# ---------------------------------------------------------------------------
# What a pass of energy verify rests on
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("coverage", "warned"), [("absent", True), ("unbound", True), ("bound", False)]
)
def test_a_pass_without_a_seal_over_the_receipts_says_so(
    home: Path, monkeypatch: pytest.MonkeyPatch, coverage: Any, warned: bool
) -> None:
    _receipts(_run(home), json.dumps(_receipt()))
    monkeypatch.setattr(
        _seal_guard, "seal_verdict", lambda *a, **k: SealVerdict(coverage, "valid")
    )

    body = _post(home, "energy-verify", {"run_id": RUN}).json()

    assert body["result"]["verdict"] == "passed"
    assert [("no seal or signature" in w) for w in body["warnings"]] == ([True] if warned else [])


# ---------------------------------------------------------------------------
# Cleaned as recorded, then escaped, then cut
# ---------------------------------------------------------------------------

#: A recorded text, and what of it no reader may get. Escaped before the cleaning, the
#: newline or tab becomes a letter before the path, and the value after a password moves.
HIDDEN_BY_AN_ESCAPE = [
    pytest.param("x\n/srv/nova/keys/prod.pem", "/srv", id="newline-path"),
    pytest.param("x\nC:\\Users\\jane\\k.pem", "Users", id="newline-windows-path"),
    pytest.param("x\t/home/jane/notes.txt", "/home", id="tab-path"),
    pytest.param("password:\n hunter2secret", "hunter2", id="password-on-the-next-line"),
]


@pytest.mark.parametrize(("value", "hidden"), HIDDEN_BY_AN_ESCAPE)
def test_a_receipt_text_is_cleaned_before_it_is_escaped(
    home: Path, value: str, hidden: str
) -> None:
    _receipts(_run(home), json.dumps(_receipt(receipt_id=value, payload_hash="")))

    response = _read(home, "energy-verify", {"run_id": RUN})

    assert response.status_code == 200, response.text
    shown = response.json()["result"]["failures"][0]["receipt_id"]
    assert hidden not in shown
    assert "\n" not in shown and "\t" not in shown  # still escaped for who reads it


@pytest.mark.parametrize(("value", "hidden"), HIDDEN_BY_AN_ESCAPE)
def test_a_checkpoint_text_is_cleaned_before_it_is_escaped(
    home: Path, tmp_path: Path, value: str, hidden: str
) -> None:
    directory, _public = _anchored(home, tmp_path)

    def recorded(checkpoint: dict[str, Any]) -> None:
        head = next(key for key in checkpoint["streams"][0] if "head" in key)
        checkpoint["streams"][0][head] = value

    _checkpoint(directory, recorded)

    response = _read(home, "ledger-verify", {"run_id": RUN})

    assert response.status_code == 200, response.text
    reasons = response.json()["result"]["reasons"]
    assert reasons and not any(hidden in reason for reason in reasons)


def test_a_text_cut_after_the_cleaning_is_announced(home: Path) -> None:
    _receipts(_run(home), json.dumps(_receipt(payload_hash="x" * 5_000)))

    body = _post(home, "energy-verify", {"run_id": RUN}).json()

    assert body["truncated"] is False  # no list was cut
    assert any("cut after 300 characters" in w for w in body["warnings"])


def test_nothing_is_announced_when_no_text_is_cut(home: Path) -> None:
    _receipts(_run(home), json.dumps(_receipt(payload_hash="")))

    body = _post(home, "energy-verify", {"run_id": RUN}).json()

    assert not any("cut after" in w for w in body["warnings"])


@pytest.mark.parametrize("content", ["{x", "[]", "null", ""])
def test_a_checkpoint_that_cannot_be_read_is_not_called_absent(
    home: Path, tmp_path: Path, content: str
) -> None:
    directory, _public = _anchored(home, tmp_path)
    (directory / ".ledger" / "checkpoint.json").write_text(content, encoding="utf-8")

    response, command = _ledger(home)

    result = response.json()["result"]
    assert result == json.loads(command.stdout)
    assert (result["verdict"], result["exit_code"], command.exit_code) == ("failed", 10, 10)
    # A reader of ``exit`` alone must not take it for a run that was never anchored.
    assert result["exit"] == "CHECKPOINT_UNREADABLE"
    assert result["reasons"] == ["the checkpoint at .ledger/checkpoint.json cannot be read"]


# ---------------------------------------------------------------------------
# A checkpoint that is there is never called absent
# ---------------------------------------------------------------------------

_UNREADABLE = ["the checkpoint at .ledger/checkpoint.json cannot be read"]


def test_the_run_route_says_an_unreadable_checkpoint_is_unreadable(
    home: Path, tmp_path: Path
) -> None:
    directory, _public = _anchored(home, tmp_path)
    (directory / ".ledger" / "checkpoint.json").write_text("{", encoding="utf-8")

    body = _client(home).get(f"/api/runs/{RUN}/ledger").json()

    assert (body["ok"], body["status"], body["exit_code"]) == (False, "CHECKPOINT_UNREADABLE", 10)


def test_a_run_that_was_never_anchored_still_has_no_checkpoint(home: Path) -> None:
    _run(home)

    body = _client(home).get(f"/api/runs/{RUN}/ledger").json()
    result = _post(home, "ledger-verify", {"run_id": RUN}).json()["result"]

    assert (body["status"], result["verdict"]) == ("NO_CHECKPOINT", "no_checkpoint")
    assert result["exit"] == "NO_CHECKPOINT"


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root reads a directory of mode 000"
)
def test_a_ledger_directory_without_permission_is_a_failed_verdict(
    home: Path, tmp_path: Path
) -> None:
    directory, _public = _anchored(home, tmp_path)
    ledger = directory / ".ledger"
    ledger.chmod(0)
    try:
        response, command = _ledger(home)
    finally:
        ledger.chmod(0o755)

    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert result == json.loads(command.stdout)
    assert (result["verdict"], result["reasons"]) == ("failed", _UNREADABLE)


@pytest.mark.parametrize("linked", ["checkpoint.json", "."], ids=["the-file", "the-directory"])
def test_a_link_that_leads_nowhere_is_not_an_absent_checkpoint(
    home: Path, tmp_path: Path, linked: str
) -> None:
    directory, _public = _anchored(home, tmp_path)
    place = directory / ".ledger" / linked
    if linked == ".":
        place = directory / ".ledger"
        place.rename(directory / "moved")
    else:
        place.unlink()
    place.symlink_to(tmp_path / "nowhere")

    command = CliRunner().invoke(ledger_app, ["verify", str(directory), "--json"])

    result = json.loads(command.stdout)
    assert (result["verdict"], result["reasons"], command.exit_code) == ("failed", _UNREADABLE, 10)



@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root reads a file of mode 000"
)
@pytest.mark.parametrize("name", ["tool-calls.jsonl", "attestations.jsonl"])
def test_a_ledger_file_without_permission_is_a_failed_verdict(
    home: Path, tmp_path: Path, name: str
) -> None:
    directory, public = _anchored(home, tmp_path)
    params: dict[str, Any] = {"run_id": RUN}
    if name == "attestations.jsonl":
        (directory / name).write_text("{}\n", encoding="utf-8")
        params["root_public_key"] = public.read_text(encoding="ascii")
    (directory / name).chmod(0)
    try:
        response = _post(home, "ledger-verify", params)
        route = _client(home).get(f"/api/runs/{RUN}/ledger")
    finally:
        (directory / name).chmod(0o644)

    assert response.status_code == 200, response.text
    assert response.json()["result"]["verdict"] == "failed"
    assert str(tmp_path) not in response.text
    assert route.status_code == 200, route.text
    # The route takes no root key, so it does not read the attestation lines.
    assert route.json()["ok"] is (name == "attestations.jsonl")


@pytest.mark.parametrize("length", [250, 255], ids=["the-stream-file", "and-past-it"])
def test_a_stream_name_too_long_for_a_file_is_a_failed_verdict(
    home: Path, tmp_path: Path, length: int
) -> None:
    directory, _public = _anchored(home, tmp_path)

    def renamed(checkpoint: dict[str, Any]) -> None:
        checkpoint["streams"][0]["stream"] = "a" * length

    _checkpoint(directory, renamed)

    response, command = _ledger(home)
    route = _client(home).get(f"/api/runs/{RUN}/ledger")

    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert (result["verdict"], result["exit_code"], command.exit_code) == ("failed", 3, 3)
    assert str(tmp_path) not in response.text
    assert route.status_code == 200, route.text
    assert route.json()["status"] == "TAMPER"


@pytest.mark.parametrize(
    ("slug", "params"), [("kg-query", {"agent_id": "agent-a"}), ("kg-audit", {})]
)
@pytest.mark.parametrize("place", ["a-dangling-link", "under-a-file", "under-a-dangling-link"])
def test_a_graph_place_that_cannot_hold_one_is_not_called_unbuilt(
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    slug: str,
    params: dict[str, Any],
    place: str,
) -> None:
    path = tmp_path / "graph"
    if place == "a-dangling-link":
        path.symlink_to(tmp_path / "nowhere")
    elif place == "under-a-file":
        path.write_text("not a directory", encoding="utf-8")
        path = path / "nova_kg.kuzu"
    else:
        path.symlink_to(tmp_path / "nowhere")
        path = path / "nova_kg.kuzu"
    monkeypatch.setenv("NOVA_KG_PATH", str(path))

    response = _post(home, slug, params)

    assert response.status_code == 422, response.text
    assert str(tmp_path) not in response.text
    assert not (tmp_path / "nowhere").exists()


def test_a_graph_place_that_is_only_empty_is_still_unbuilt(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_KG_PATH", str(tmp_path / "not-yet" / "nova_kg.kuzu"))

    response = _post(home, "kg-audit", {})

    assert response.status_code == 200, response.text
    assert response.json()["result"]["store_health"] == "absent"
    assert not (tmp_path / "not-yet").exists()
