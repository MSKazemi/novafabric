"""The console's eval card, score config, prompt list and insights reads: their limits.

What every operation answers, bounds and leaves unchanged is in ``test_console_read.py``.
"""

from __future__ import annotations

import dataclasses
import itertools
import json
import sqlite3
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key  # noqa: E402
from cryptography.hazmat.primitives.serialization import (  # noqa: E402
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from fastapi.testclient import TestClient  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from novafabric.eval.card import Calibration, EvalCard, JudgeModel, sign_card  # noqa: E402
from novafabric.eval.registry import register_card  # noqa: E402
from novafabric.eval.score_config_catalog import register_config  # noqa: E402
from novafabric.eval.scores import ScoreSource, ScoreValueType  # noqa: E402
from novafabric.lineage._store import LineageStore  # noqa: E402
from novafabric.lineage._types import LineageEdge  # noqa: E402
from novafabric.registry.prompts import register_prompt_version  # noqa: E402
from novafabric.serve import console_read, token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.support_bundle._redact import REDACTED  # noqa: E402
from novafabric.trust.keyring import fingerprint_of  # noqa: E402

TOKEN = "t" * 32
BASE = "/api/console/read/"
SHOW, VERIFY = BASE + "eval-card-show", BASE + "eval-card-verify"
CONFIG_GET, CONFIG_SHOW = BASE + "eval-score-config-get", BASE + "eval-score-config-show"
PROMPTS = BASE + "prompt-list"
INSIGHTS = BASE + "insights"
CARD = "judge@1.0.0"
RUBRIC = "Is the answer helpful?"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home, project = tmp_path / "home", tmp_path / "project"
    home.mkdir()
    project.mkdir()
    for name in ("NOVAFABRIC_CAPSULE_DIR", "NOVAFABRIC_SERVE_TENANCY", "NOVAFABRIC_DB_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home / "nova"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(home / "nova" / "audit.jsonl"))
    monkeypatch.chdir(project)
    yield home


def _client(home: Path, token: str = TOKEN) -> TestClient:
    app = create_app(token=TOKEN, capsule_dir=home / "capsules", console_read_enabled=True)
    return TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"Authorization": f"Bearer {token}"},
        raise_server_exceptions=False,
    )


def _reader() -> str:
    """A token with the ``read`` scope."""
    secret = "issued-read-" + "k" * 20
    token_store.issue("test-read", secret, "read")
    return secret


def _post(home: Path, route: str, **params: Any) -> Any:
    return _client(home).post(route, json=params)


def _pem(key: Any) -> str:
    return key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode()


def _card(key: Ed25519PrivateKey, *, rubric: str = RUBRIC) -> None:
    card = EvalCard(
        card_id="judge",
        name="Helpfulness",
        version="1.0.0",
        source=ScoreSource.JUDGE,
        judge_model=JudgeModel(name="acme/model-1", endpoint_ref="local"),
        prompt_version="triage@1",
        rubric=rubric,
        dataset_version="golden@1",
        calibration=Calibration(human_agreement=0.9, n=100, metric="kappa"),
    )
    register_card(sign_card(card, key, fingerprint_of(key.public_key())))


def _lineage(run_id: str, asset: str) -> LineageEdge:
    return LineageEdge(
        edge_type="consumed",
        source={"kind": "run", "run_id": run_id},
        target={"kind": "asset", "registry": "local", "asset_ref": asset},
        confidence="high",
        capsule_run_id=run_id,
    )


def _edge(run_id: str, asset: str) -> None:
    with LineageStore() as store:
        store.insert_edge(_lineage(run_id, asset))


# ---------------------------------------------------------------------------
# Eval cards
# ---------------------------------------------------------------------------


def test_without_a_public_key_no_signature_is_checked_and_no_key_is_read(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _card(Ed25519PrivateKey.generate())

    def read(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the server read a private key")

    monkeypatch.setattr("novafabric.trust.keyring.ensure_keypair", read)

    body = _post(home, VERIFY, ref=CARD).json()

    found = body["result"]
    assert (found["key"], found["signature_ok"], found["ok"]) == ("none", None, None)
    assert found["key_fingerprint"] is None
    assert found["calibration_present"] is True
    assert "not checked" in found["notice"]
    assert not list(home.rglob("*.pem"))


def test_a_signature_of_another_key_is_not_ok(home: Path) -> None:
    _card(Ed25519PrivateKey.generate())
    other = Ed25519PrivateKey.generate()

    found = _post(home, VERIFY, ref=CARD, trusted_key=_pem(other)).json()["result"]

    assert (found["key"], found["signature_ok"], found["ok"]) == ("pinned", False, False)
    assert found["key_fingerprint"] == fingerprint_of(other.public_key())


def test_a_good_signature_says_what_it_does_not_show(home: Path) -> None:
    key = Ed25519PrivateKey.generate()
    _card(key)

    found = _post(home, VERIFY, ref=CARD, trusted_key=_pem(key)).json()["result"]

    assert (found["signature_ok"], found["ok"]) == (True, True)
    assert "the given public key" in found["notice"]
    assert "who holds" in found["notice"]


def _private(key: Any) -> str:
    return key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()).decode()


@pytest.mark.parametrize(
    "text",
    [
        _private(Ed25519PrivateKey.from_private_bytes(b"\x07" * 32)),
        _pem(Ed25519PrivateKey.from_private_bytes(b"\x07" * 32)) * 2,
        _pem(Ed25519PrivateKey.from_private_bytes(b"\x07" * 32))
        + _private(Ed25519PrivateKey.from_private_bytes(b"\x07" * 32)),
        "not a key",
        "-----BEGIN PUBLIC KEY-----\nAAAA\n-----END PUBLIC KEY-----\n",
    ],
    ids=["private", "two", "public-and-private", "text", "damaged"],
)
def test_only_one_public_key_is_taken(home: Path, text: str) -> None:
    _card(Ed25519PrivateKey.generate())

    response = _post(home, VERIFY, ref=CARD, trusted_key=text)

    assert response.status_code == 422, response.text
    assert "PRIVATE KEY-----" not in response.text
    assert "MC4CAQ" not in response.text  # the bytes of the private key


def test_a_key_of_another_kind_or_size_is_refused(home: Path) -> None:
    rsa = _pem(generate_private_key(public_exponent=65537, key_size=2048))
    long = _pem(Ed25519PrivateKey.generate()) + " " * 4096

    for text in (rsa, long):
        response = _post(home, VERIFY, ref=CARD, trusted_key=text)
        assert response.status_code == 422, response.text


@pytest.mark.parametrize("route", [SHOW, VERIFY])
def test_a_card_is_named_by_id_and_version(home: Path, route: str) -> None:
    _card(Ed25519PrivateKey.generate())

    assert _post(home, route, ref="judge@9.9.9").status_code == 404
    assert _post(home, route, ref="judge").status_code == 422


@pytest.mark.parametrize("route", [SHOW, VERIFY])
def test_a_card_over_the_size_limit_is_not_read(
    home: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    _card(Ed25519PrivateKey.generate())
    monkeypatch.setattr(console_read, "_MAX_STORED_RECORD_BYTES", 10)

    assert _post(home, route, ref=CARD).status_code == 413


def test_below_admin_a_card_with_withheld_text_shows_no_signature_or_digest(home: Path) -> None:
    _card(Ed25519PrivateKey.generate(), rubric="/home/alice/secret/rubric.md")
    reader = _client(home, _reader())

    shown = reader.post(SHOW, json={"ref": CARD}).json()["result"]
    checked = reader.post(VERIFY, json={"ref": CARD}).json()["result"]

    assert "alice" not in shown["rubric"]
    assert shown["signature"] == REDACTED
    assert checked["digest"] == REDACTED
    whole = _post(home, SHOW, ref=CARD).json()["result"]
    assert whole["signature"]["sig"]
    assert _post(home, VERIFY, ref=CARD).json()["result"]["digest"].startswith("sha256:")


def test_the_command_says_which_local_key_it_used(home: Path) -> None:
    from novafabric.cli.eval_card import card_app
    from novafabric.trust.keyring import ensure_keypair

    key, fingerprint = ensure_keypair("judge-key")
    _card(key)

    result = CliRunner().invoke(card_app, ["verify", CARD, "--identity", "judge-key", "--json"])

    assert result.exit_code == 0, result.output
    found = json.loads(result.stdout)
    assert (found["key"], found["key_fingerprint"], found["ok"]) == ("local", fingerprint, True)
    assert "not pinned" in found["notice"]


# ---------------------------------------------------------------------------
# Score configs
# ---------------------------------------------------------------------------


def test_a_score_config_is_found_by_name_version_or_digest(home: Path) -> None:
    for description in ("first", "second"):
        register_config("helpful", ScoreValueType.BOOLEAN, description)

    latest = _post(home, CONFIG_GET, ref="helpful").json()["result"]
    first = _post(home, CONFIG_GET, ref="helpful@1").json()["result"]
    by_digest = _post(home, CONFIG_GET, ref=first["content_digest"]).json()["result"]
    history = _post(home, CONFIG_SHOW, name="helpful").json()["result"]

    assert (latest["description"], first["description"]) == ("second", "first")
    assert by_digest == first
    assert history == [latest, first]


def test_below_admin_a_score_config_shows_no_host_path(home: Path) -> None:
    stored = "/home/alice/secret/notes.md"
    register_config("helpful", ScoreValueType.BOOLEAN, f"see {stored}")
    reader = _client(home, _reader())

    for route, params in ((CONFIG_GET, {"ref": "helpful"}), (CONFIG_SHOW, {"name": "helpful"})):
        response = reader.post(route, json=params)
        assert response.status_code == 200, response.text
        assert "alice" not in response.text
        assert "see notes.md" in response.text
        # admin gets the record as it is stored.
        assert stored in _post(home, route, **params).text


def test_an_unknown_score_config_is_not_found(home: Path) -> None:
    register_config("helpful", ScoreValueType.BOOLEAN, "first")

    for ref in ("other", "helpful@9", "sha256:" + "0" * 64):
        assert _post(home, CONFIG_GET, ref=ref).status_code == 404, ref
    assert _post(home, CONFIG_GET, ref="helpful@latest").status_code == 422
    assert _post(home, CONFIG_SHOW, name="other").status_code == 404


def test_a_score_config_over_the_size_limit_is_not_read(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    register_config("helpful", ScoreValueType.BOOLEAN, "first")
    monkeypatch.setattr(console_read, "_MAX_STORED_RECORD_BYTES", 10)

    assert _post(home, CONFIG_GET, ref="helpful").status_code == 413


def test_the_history_command_exits_1_for_an_unknown_name(home: Path) -> None:
    from novafabric.cli.score_config import config_app

    assert CliRunner().invoke(config_app, ["show", "other", "--json"]).exit_code == 1


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------


def _prompts() -> None:
    register_prompt_version("triage", "Sort {x}", ["x"], {})
    register_prompt_version("triage", "Order {x}", ["x"], {})
    register_prompt_version("summarise", "Shorten {x}", ["x"], {})


def _listed(*arguments: str) -> Any:
    from novafabric.cli.prompt import prompt_app

    result = CliRunner().invoke(prompt_app, ["list", *arguments, "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def test_one_prompt_lists_its_versions_without_their_text(home: Path) -> None:
    _prompts()

    found = _post(home, PROMPTS, prompt_id="triage").json()["result"]

    assert [v["version"] for v in found] == [1, 2]
    assert set(found[0]) == {"prompt_id", "version", "status", "created_at", "content_hash"}
    assert found == _listed("triage")


def test_a_status_narrows_both_lists(home: Path) -> None:
    _prompts()
    status = _listed("triage")[0]["status"]

    for params, arguments in (({}, ()), ({"prompt_id": "triage"}, ("triage",))):
        kept = _post(home, PROMPTS, **params, status=status).json()["result"]
        assert kept and kept == _listed(*arguments, "--status", status)
        assert _post(home, PROMPTS, **params, status="retired").json()["result"] == []


def test_an_unknown_prompt_is_not_found(home: Path) -> None:
    from novafabric.cli.prompt import prompt_app

    _prompts()

    assert _post(home, PROMPTS, prompt_id="other").status_code == 404
    assert _post(home, PROMPTS, prompt_id="../triage").status_code == 422
    assert CliRunner().invoke(prompt_app, ["list", "other", "--json"]).exit_code == 1


def test_a_prompt_over_the_size_limit_is_left_out_of_a_list_with_a_warning(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    register_prompt_version("large", "x" * 5_000, [], {})
    register_prompt_version("small", "y", [], {})
    monkeypatch.setattr(console_read, "_MAX_PROMPT_BYTES", 2_000)

    body = _post(home, PROMPTS).json()

    assert [p["prompt_id"] for p in body["result"]] == ["small"]
    assert body["warnings"] == ["1 prompt(s) are over the size limit and are not listed"]
    versions = _post(home, PROMPTS, prompt_id="large").json()
    assert versions["result"] == []
    assert versions["warnings"] == ["1 version(s) are over the size limit and are not listed"]


def test_the_deadline_holds_when_no_prompt_has_the_status(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _prompts()
    checks: list[None] = []
    monkeypatch.setattr(console_read, "_check_time", lambda stores: checks.append(None))

    assert _post(home, PROMPTS, status="retired").json()["result"] == []

    assert len(checks) >= 2  # one per prompt, though none is listed


def test_the_versions_of_all_prompts_are_read_in_one_query(home: Path) -> None:
    from novafabric.registry.prompts import iter_prompt_summaries
    from novafabric.registry.store import get_db_path

    _prompts()
    statements: list[str] = []
    checks: list[None] = []
    with closing(sqlite3.connect(get_db_path())) as conn:
        conn.row_factory = sqlite3.Row
        conn.set_trace_callback(statements.append)
        found = list(iter_prompt_summaries(conn, check=lambda: checks.append(None)))

    assert [(p["prompt_id"], p["versions"]) for p in found if p] == [
        ("summarise", 1),
        ("triage", 2),
    ]
    assert len(checks) == 2
    assert not [s for s in statements if "name =" in s]


def test_a_record_without_a_hash_is_left_out_with_a_warning(home: Path) -> None:
    from novafabric.cli.prompt import prompt_app
    from novafabric.registry.store import get_db_path

    _prompts()
    with closing(sqlite3.connect(get_db_path())) as conn, conn:
        conn.execute(
            "UPDATE assets SET spec_json = json_remove(spec_json, '$.content_hash') "
            "WHERE name = 'summarise'"
        )

    for params, result, noun in (
        ({}, ["triage"], "prompt(s)"),
        ({"prompt_id": "summarise"}, [], "version(s)"),
    ):
        response = _post(home, PROMPTS, **params)
        assert response.status_code == 200, response.text
        assert [p["prompt_id"] for p in response.json()["result"]] == result
        assert response.json()["warnings"] == [
            f"1 {noun} are incomplete records and are not listed"
        ]
    for arguments in ((), ("summarise",)):
        listed = CliRunner().invoke(prompt_app, ["list", *arguments, "--json"])
        assert listed.exit_code == 0, listed.output


# ---------------------------------------------------------------------------
# Insights
# ---------------------------------------------------------------------------


def _graph() -> None:
    for number in range(4):
        _edge(f"run-{number}", "prompt:triage@1")


@pytest.mark.parametrize("top", [-1, 501, "2"])
def test_the_number_of_hubs_is_bounded(home: Path, top: Any) -> None:
    assert _post(home, INSIGHTS, top=top).status_code == 422


def test_the_number_of_hubs_is_the_command_s(home: Path) -> None:
    from novafabric.cli.main import app

    _graph()

    found = _post(home, INSIGHTS, top=2).json()["result"]

    result = CliRunner().invoke(app, ["insights", "--top", "2", "--output", "json"])
    assert len(found["top_hubs"]) == 2
    assert found == json.loads(result.stdout)


@pytest.mark.parametrize(
    "limit", ["_MAX_GRAPH_NODES", "_MAX_GRAPH_EDGES", "_MAX_GRAPH_WORK", "_MAX_LOG_BYTES"]
)
def test_a_graph_over_a_limit_is_refused_before_it_is_loaded(
    home: Path, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    _graph()
    monkeypatch.setattr(console_read, limit, 3)

    def load(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the graph was loaded")

    monkeypatch.setattr(LineageStore, "all_nodes", load)

    assert _post(home, INSIGHTS).status_code == 413


def test_a_report_that_takes_too_long_is_a_timeout_and_stops(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.lineage.analytics import insights

    _graph()
    build, measured = insights.build_nx_graph, []

    def slow(store: Any) -> Any:
        time.sleep(0.5)
        return build(store)

    monkeypatch.setattr(insights, "build_nx_graph", slow)
    monkeypatch.setattr(
        insights, "compute_metrics_for_graph", lambda *a, **k: measured.append(True)
    )
    monkeypatch.setitem(
        console_read.OPERATIONS,
        "insights",
        dataclasses.replace(console_read.OPERATIONS["insights"], timeout_seconds=0.1),
    )

    with _client(home) as client:
        assert client.post(INSIGHTS, json={}).status_code == 504
    time.sleep(0.8)  # the thread outlives the answer: it must not start the next step
    assert measured == []


def test_below_admin_a_ref_that_is_a_path_shows_neither_it_nor_its_node_id(home: Path) -> None:
    _edge("run-0", "/home/alice/secret/data.csv")
    reader = _client(home, _reader())

    response = reader.post(INSIGHTS, json={})

    assert response.status_code == 200, response.text
    assert "alice" not in response.text
    hubs = response.json()["result"]["top_hubs"]
    hidden = [h for h in hubs if h["kind"] == "asset"]
    assert [h["node_id"] for h in hidden] == [REDACTED]
    assert all(h["node_id"] != REDACTED for h in hubs if h["kind"] == "run")


def test_reading_the_graph_creates_no_table(home: Path) -> None:
    import sqlite3

    (home / "nova").mkdir()
    database = home / "nova" / "registry.db"
    sqlite3.connect(database).close()

    assert _post(home, INSIGHTS).json()["result"]["health"]["node_count"] == 0

    with sqlite3.connect(database) as conn:
        assert conn.execute("SELECT count(*) FROM sqlite_master").fetchone() == (0,)
    conn.close()


@pytest.mark.parametrize(("runs", "assets"), [(2_001, 1), (91, 90)])
def test_the_graph_limits_are_those_of_a_report_of_seconds(
    home: Path, monkeypatch: pytest.MonkeyPatch, runs: int, assets: int
) -> None:
    # Over 2,000 nodes, and over 8,000 edges between a few nodes.
    with LineageStore() as store, store._conn:
        for run, asset in itertools.product(range(runs), range(assets)):
            LineageStore.insert_edge_uncommitted(store._conn, _lineage(f"r{run}", f"a{asset}@1"))

    def load(self: Any) -> None:
        raise AssertionError("the graph was loaded")

    monkeypatch.setattr(LineageStore, "all_nodes", load)

    assert _post(home, INSIGHTS).status_code == 413


def test_one_report_is_built_at_a_time_and_other_reads_go_on(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.lineage.analytics import insights

    _graph()
    build, started, go_on = insights.build_nx_graph, threading.Event(), threading.Event()

    def held(store: Any) -> Any:
        started.set()
        assert go_on.wait(10)
        return build(store)

    monkeypatch.setattr(insights, "build_nx_graph", held)

    with _client(home) as client, ThreadPoolExecutor(1) as pool:
        first = pool.submit(client.post, INSIGHTS, json={})
        try:
            assert started.wait(10)
            second = client.post(INSIGHTS, json={})
            other = client.post(PROMPTS, json={})
        finally:
            go_on.set()
        assert first.result().status_code == 200
        assert client.post(INSIGHTS, json={}).status_code == 200  # the place is given back

    assert second.status_code == 429, second.text
    assert second.headers["Retry-After"]
    assert second.json()["detail"] == "a report of this kind is being built; try again"
    assert other.status_code == 200, other.text
