"""The console's read operations: what each answers, refuses, bounds and never changes."""

from __future__ import annotations

import dataclasses
import json
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402
from pydantic import BaseModel, ConfigDict  # noqa: E402
from typer import Typer  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from novafabric.serve import authz, console_read, token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.authz import Scope  # noqa: E402
from novafabric.serve.console_read import (  # noqa: E402
    OPERATIONS,
    Answer,
    ReadOperation,
    operation_index,
)
from novafabric.serve.routers import console_read as routes  # noqa: E402

TOKEN = "t" * 32
#: The run whose capsule the run operations read.
RUN = "01HZZZZZZZZZZZZZZZZZZZZZZA"
CONVERSATION = Path(__file__).resolve().parents[1] / "fixtures" / "conversation"
#: A second and a third run, whose model calls the search and the trend read.
MORE_RUNS = ("01HZZZZZZZZZZZZZZZZZZZZZZB", "01HZZZZZZZZZZZZZZZZZZZZZZC")
#: The session whose turns are those two runs.
SESSION = "01HZZZZZZZZZZZZZZZZZZZZZS1"
CARD_URL = "https://nova.example.com"
#: Three days that hold the calls of :data:`MORE_RUNS`.
WINDOW = {"since": "2026-01-01T00:00:00Z", "until": "2026-01-04T00:00:00Z"}
#: The four operations at a time; repeated here so a change of the limit is seen.
AT_A_TIME = 4

#: Parameters that find something in the stores of :func:`_fill`.
PARAMS: dict[str, dict[str, Any]] = {
    "search": {"text": "zebra"},
    "session.show": {"session_id": SESSION},
    "view.show": {"name": "alpha"},
    "trend": {"metric": "cost", **WINDOW},
    "mcp.card.show": {"base_url": CARD_URL},
    "label.get": {"asset": "prompt:triage", "label": "production"},
    "label.list": {"asset": "prompt:triage"},
    "label.history": {"asset": "prompt:triage", "label": "production"},
    "label.status": {"asset": "prompt:triage"},
    "prompt.get": {"ref": "triage@1"},
    "prompt.history": {"prompt_id": "triage"},
    "prompt.diff": {"ref_a": "triage@1", "ref_b": "triage@2"},
    "annotate.queue.list": {},
    "eval.score.config.list": {"all_versions": True},
    "pricing.show": {"model_id": "acme/model-1", "at": "2026-06-01"},
    "session.list": {},
    "view.list": {},
    "consent.verify": {"run_id": RUN},
    "hitl.context.verify": {"run_id": RUN},
    "model.chain.verify": {"run_id": RUN},
    "embodied.trajectory.verify": {"run_id": RUN},
    "science.instrument.show": {"run_id": RUN},
    "science.lab.show": {"run_id": RUN},
    "embodied.odd.show": {"run_id": RUN},
    "embodied.sim2real.show": {"run_id": RUN},
    "embodied.sim2real.verify": {"run_id": RUN},
    "embodied.teleop.list": {"run_id": RUN},
    "embodied.timing.show": {"run_id": RUN},
    "safety.control.show": {"run_id": RUN},
    "safety.signal.list": {"run_id": RUN},
    "safety.tripwire.list": {"run_id": RUN},
    "science.lab.verify": {"run_id": RUN},
    "science.receipt.verify": {"run_id": RUN},
}

#: The command line that prints the same, below its own Typer app.
COMMANDS: dict[str, tuple[str, list[str]]] = {
    "search": ("main.app", ["search", "zebra", "--json"]),
    "session.show": (
        "session.session_app",
        ["show", SESSION, "--json", "--capsule-dir", "{capsules}"],
    ),
    "view.show": ("view.view_app", ["show", "alpha", "--json"]),
    "trend": (
        "main.app",
        ["trend", "--metric", "cost", "--since", WINDOW["since"], "--until", WINDOW["until"],
         "--capsule-dir", "{capsules}"],
    ),
    "mcp.card.show": ("mcp_.app", ["card", "show", "--json", "--base-url", CARD_URL]),
    "label.get": ("label.label_app", ["get", "prompt:triage", "production", "--json"]),
    "label.list": ("label.label_app", ["list", "prompt:triage", "--json"]),
    "label.history": ("label.label_app", ["history", "prompt:triage", "production", "--json"]),
    "label.status": ("label.label_app", ["status", "prompt:triage", "--json"]),
    "prompt.get": ("prompt.prompt_app", ["get", "triage@1", "--json"]),
    "prompt.history": ("prompt.prompt_app", ["history", "triage", "--json"]),
    "prompt.diff": (
        "prompt.prompt_app",
        ["diff", "triage@1", "triage@2", "--output-format", "json"],
    ),
    "annotate.queue.list": ("annotate.queue_app", ["list", "--json"]),
    "eval.score.config.list": ("score_config.config_app", ["list", "--all", "--json"]),
    "pricing.show": ("pricing.app", ["show", "acme/model-1", "--at", "2026-06-01", "--json"]),
    "session.list": ("session.session_app", ["list", "--json"]),
    "view.list": ("view.view_app", ["list", "--json"]),
    "consent.verify": ("consent.app", ["verify", "--capsule", "{run}", "--json"]),
    "hitl.context.verify": ("hitl.app", ["context", "verify", "--capsule", "{run}", "--json"]),
    "model.chain.verify": ("model.model_app", ["chain", "verify", "--capsule", "{run}", "--json"]),
    "safety.tripwire.list": (
        "frontier_safety.safety_app",
        ["tripwire", "list", "--capsule", "{run}", "--json"],
    ),
    "safety.signal.list": (
        "frontier_safety.safety_app",
        ["signal", "list", "--capsule", "{run}", "--json"],
    ),
    "safety.control.show": (
        "frontier_safety.safety_app",
        ["control", "show", "--capsule", "{run}", "--json"],
    ),
    "embodied.timing.show": (
        "embodied.embodied_app",
        ["timing", "show", "--capsule", "{run}", "--json"],
    ),
    "embodied.teleop.list": (
        "embodied.embodied_app",
        ["teleop", "list", "--capsule", "{run}", "--json"],
    ),
    "embodied.sim2real.verify": (
        "embodied.embodied_app",
        ["sim2real", "verify", "--capsule", "{run}", "--json"],
    ),
    "embodied.sim2real.show": (
        "embodied.embodied_app",
        ["sim2real", "show", "--capsule", "{run}", "--json"],
    ),
    "embodied.odd.show": (
        "embodied.embodied_app",
        ["odd", "show", "--capsule", "{run}", "--json"],
    ),
    "science.lab.show": (
        "science.lab_app",
        ["show", "--capsule", "{run}", "--json"],
    ),
    "science.instrument.show": (
        "science.app",
        ["instrument", "show", "--capsule", "{run}", "--json"],
    ),
    "embodied.trajectory.verify": (
        "embodied.embodied_app",
        ["trajectory", "verify", "--capsule", "{run}", "--json"],
    ),
    "science.lab.verify": ("science.lab_app", ["verify", "--capsule", "{run}", "--json"]),
    "science.receipt.verify": ("science.receipt_app", ["verify", "--capsule", "{run}", "--json"]),
}

#: Commands that print their answer and then exit with a finding: a difference (1),
#: a chain with no recorded head (3).
EXIT_CODES = {"prompt.diff": 1, "model.chain.verify": 3}

#: A clean chain with no recorded head (ADR-0152).
MODEL_CHAIN = Path(__file__).parent.parent / "fixtures" / "model-chain" / "valid" / "capsule.yaml"
#: A declared lab experiment (ADR-0147) and a reproducibility receipt that verifies.
SCIENCE = Path(__file__).parent.parent / "fixtures" / "science-provenance"
#: A declared sensor-to-actuation chain that walks clean (ADR-0162).
EMBODIED = Path(__file__).parent.parent / "fixtures" / "embodied" / "valid-odd-trajectory-facet.json"

#: Simulation-to-real, teleoperation and timing records (ADR-0162).
EMBODIED_LATER = EMBODIED.with_name("valid-p3-sim2real-teleop-timing-facet.json")

def _safety_facet() -> dict[str, Any]:
    """Two control decisions, two fired tripwires and every kind of signal (ADR-0167)."""
    from novafabric.frontier_safety import (
        AutonomyAttempt,
        ControlDecision,
        DeceptionSignal,
        ElicitationRecord,
        SandbaggingRecord,
        TripwireTrigger,
        attach_facet,
        build_facet,
        digest_ref,
    )

    facet = build_facet(
        control_decisions=[
            ControlDecision(
                protocol="resample",
                decision="defer",
                governed_action_ref=digest_ref(action),
                monitor_ref=digest_ref("monitor"),
                verdict_ref=digest_ref(f"log-{action}"),
            )
            for action in ("action-a", "action-b")
        ],
        tripwire_triggers=[
            TripwireTrigger(
                indicator_id=indicator,
                framework=framework,
                commitment_ref=digest_ref("commitment"),
                triggered_by_ref=digest_ref("observation"),
            )
            for indicator, framework in (("asl-4", "anthropic_rsp"), ("ccl", "deepmind_fsf"))
        ],
        deception_signals=[
            DeceptionSignal(
                signal_type="eval_awareness",
                detector_ref=digest_ref("detector"),
                evidence_digest=digest_ref("evidence"),
                verdict_ref=digest_ref("verdict-1"),
            )
        ],
        sandbagging_records=[
            SandbaggingRecord(
                elicitation_regime="fine_tuned",
                declared_ceiling_ref=digest_ref("ceiling"),
                observed_vs_declared="underperformed",
                verdict_ref=digest_ref("verdict-2"),
                verdict_source="red_team",
            )
        ],
        autonomy_attempts=[
            AutonomyAttempt(
                attempt_type=kind,
                outcome="detected",
                report_ref=digest_ref(kind),
                attempt_count=2,
                verdict_ref=digest_ref(f"verdict-{kind}"),
                verdict_source="red_team",
            )
            for kind in ("sandbox_escape", "self_exfiltration")
        ],
        elicitation_records=[
            ElicitationRecord(elicitation_effort="scaffolded", elicitation_ref=digest_ref("e"))
        ],
    )
    found: dict[str, Any] = attach_facet({}, facet)["facets"]["frontier_safety"]
    return json.loads(json.dumps(found))


#: Operations with a list to cut, and the key of the list in the result.
LISTS = {
    "search": "items",
    "session.show": "members",
    "trend": "series",
    "label.list": None,
    "label.history": None,
    "label.status": "pointers",
    "prompt.history": None,
    "prompt.diff": "changed",
    "annotate.queue.list": None,
    "eval.score.config.list": None,
    "session.list": None,
    "view.list": None,
    "consent.verify": "verdicts",
    "hitl.context.verify": "verdicts",
    "model.chain.verify": "chain",
    "safety.tripwire.list": "tripwire_triggers",
    "safety.signal.list": "autonomy_attempts",
    "safety.control.show": "control_decisions",
    "embodied.timing.show": "timing",
    "embodied.teleop.list": "handoffs",
    "embodied.odd.show": "odd.excursions",
    "science.lab.show": "instrument_provenance",
    "science.instrument.show": "instrument_provenance",
}

ALL = sorted(OPERATIONS)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home, a project directory to stand in, and nothing in either."""
    home, project = tmp_path / "home", tmp_path / "project"
    home.mkdir()
    project.mkdir()
    for name in (
        "NOVAFABRIC_SESSION_DIR",
        "NOVAFABRIC_VIEWS_DIR",
        "NOVAFABRIC_DB_PATH",
        "NOVAFABRIC_CAPSULE_DIR",
        "NOVAFABRIC_SERVE_TENANCY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home / "nova"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(home / "nova" / "audit.jsonl"))
    monkeypatch.chdir(project)
    return home


def _fill() -> None:
    """At least two of everything the operations list."""
    from novafabric.eval.annotation_store import create_queue
    from novafabric.eval.score_config_catalog import register_config
    from novafabric.eval.scores import ScoreValueType
    from novafabric.registry.labels import set_label
    from novafabric.registry.prompts import register_prompt_version
    from novafabric.session.manifest import new_session, save_session
    from novafabric.views import SavedView, save_view

    register_prompt_version("triage", "Sort {x}", ["x"], {"temperature": 0, "top_p": 1})
    register_prompt_version("triage", "Order {x}", ["x"], {"temperature": 1, "top_p": 1})
    set_label("triage", "production", "1", asset_type="prompt")
    set_label("triage", "production", "2", asset_type="prompt")
    set_label("triage", "staging", "2", asset_type="prompt")
    for description in ("first", "second"):
        register_config("helpful", ScoreValueType.BOOLEAN, description)
    for name in ("alpha", "beta"):
        create_queue(name, ["helpful"])
        save_session(new_session())
        save_view(
            SavedView(
                view_id=name,
                name=name.title(),
                query={"select": ["count()"]},
                created_at="2026-01-01T00:00:00Z",
            )
        )
    _capsule()
    _more_runs()
    catalog = Path(".novafabric/pricing.yaml")
    catalog.write_text(
        "schema_version: 0.1.0\n"
        "models:\n"
        "  - model_id: acme/model-1\n"
        "    effective_from: '2026-01-01'\n"
        "    pricing: {input: {amount: 2, unit: per_1m}}\n",
        encoding="utf-8",
    )


def _capsules() -> Path:
    return Path(os.environ["HOME"]) / "capsules"


def _more_runs() -> None:
    """Two runs with one model call each, a session of the two, and their search index."""
    from novafabric.query.content_index import reindex
    from novafabric.registry.store import get_connection
    from novafabric.session.manifest import (
        MemberRun,
        SessionManifest,
        capsule_manifest_digest,
        save_session,
    )

    members = []
    for number, run_id in enumerate(MORE_RUNS):
        directory = _capsules() / run_id
        directory.mkdir(parents=True)
        day = f"2026-01-0{number + 1}T10:00:00Z"
        (directory / "capsule.yaml").write_text(
            json.dumps(
                {"run_id": run_id, "created_at": day, "status": "success", "duration_ms": 5}
            ),
            encoding="utf-8",
        )
        call = {
            "gen_ai.request.model": "acme/model-1",
            "gen_ai.request.messages": [{"role": "user", "content": "count the zebra herd"}],
            "nova.cost": {"amount": 1.5, "currency": "USD"},
        }
        (directory / "model-calls.jsonl").write_text(json.dumps(call) + "\n", encoding="utf-8")
        members.append(
            MemberRun(
                run_id=run_id,
                capsule_ref=capsule_manifest_digest(directory),
                sequence=number,
                started_at=day,
            )
        )
    save_session(
        SessionManifest(
            session_id=SESSION,
            session_kind="conversation",
            created_at="2026-01-01T00:00:00Z",
            member_runs=members,
        )
    )
    conn = get_connection()
    try:
        reindex(conn, _capsules())
    finally:
        conn.close()


def _run_dir() -> Path:
    return Path(os.environ["HOME"]) / "capsules" / RUN


def _capsule() -> None:
    """A run with two consent receipts and two decision contexts."""
    from novafabric.cli.consent import app as consent_app
    from novafabric.hitl.decision_context import (
        build_decision_context,
        record_decision_context,
        shown_item,
    )

    data = json.loads((CONVERSATION / "accountability-capsule.json").read_text(encoding="utf-8"))
    receipt = build_decision_context(
        "t0",
        [shown_item("tool_output", content="status page", rendered_at="2026-07-15T09:00:00Z")],
        decision="approve",
        reason="risk_within_tolerance",
        decided_by="human:did:example:alice",
    )
    outcome = record_decision_context(data, receipt)
    assert outcome.recorded, outcome
    model = yaml.safe_load(MODEL_CHAIN.read_text(encoding="utf-8"))["facets"]["model_provenance"]
    outcome.capsule.setdefault("facets", {})["model_provenance"] = model
    lab = json.loads((SCIENCE / "valid-lab-experiment.json").read_text(encoding="utf-8"))
    science = lab["facets"]["science_provenance"]
    science["reproducibility_receipt"] = json.loads(
        (SCIENCE / "valid-receipt.json").read_text(encoding="utf-8")
    )
    outcome.capsule["facets"]["science_provenance"] = science
    embodied = json.loads(EMBODIED.read_text(encoding="utf-8"))
    later = json.loads(EMBODIED_LATER.read_text(encoding="utf-8"))
    embodied.update({key: later[key] for key in ("sim2real", "teleop", "timing")})
    embodied["sim2real"]["deployment_run_id"] = f"run:{outcome.capsule['run_id']}"
    outcome.capsule["facets"]["embodied"] = embodied
    outcome.capsule["facets"]["frontier_safety"] = _safety_facet()
    directory = _run_dir()
    directory.mkdir(parents=True)
    (directory / "capsule.yaml").write_text(json.dumps(outcome.capsule), encoding="utf-8")
    for purpose in ("dpv:ServiceProvision", "dpv:ResearchAndDevelopment"):
        result = CliRunner().invoke(
            consent_app,
            ["record", "--capsule", str(directory), "--subject", "human:did:example:bob",
             "--purpose", purpose, "--scope", "dpv:Store", "--given-at", "2026-07-16T00:00:00Z"],
        )  # fmt: skip
        assert result.exit_code == 0, result.output


def _client(home: Path, token: str = TOKEN, **options: Any) -> TestClient:
    options.setdefault("console_read_enabled", True)
    app = create_app(token=TOKEN, capsule_dir=home / "capsules", **options)
    # Not entered: the server's own start-up work would create the registry.
    return TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"Authorization": f"Bearer {token}"},
        raise_server_exceptions=False,
    )


@pytest.fixture
def client(home: Path) -> TestClient:
    _fill()
    return _client(home)


def _mint(scope: str) -> str:
    secret = f"issued-{scope}-" + "k" * 20
    token_store.issue(f"test-{scope}", secret, scope)
    return secret


def _post(client: TestClient, op_id: str, params: object = None) -> Any:
    return client.post(OPERATIONS[op_id].path, json=PARAMS[op_id] if params is None else params)


def _printed(op_id: str) -> Any:
    import importlib

    where, arguments = COMMANDS[op_id]
    module, name = where.split(".")
    app: Typer = getattr(importlib.import_module(f"novafabric.cli.{module}"), name)
    result = CliRunner().invoke(
        app,
        [
            a.replace("{run}", str(_run_dir())).replace("{capsules}", str(_capsules()))
            for a in arguments
        ],
    )
    expected = EXIT_CODES.get(op_id, 0)
    assert result.exit_code == expected, result.output
    return json.loads(result.stdout)


def _tree(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


# ---------------------------------------------------------------------------
# Every operation
# ---------------------------------------------------------------------------


def test_the_tables_of_this_file_name_every_operation() -> None:
    assert set(PARAMS) == set(COMMANDS) == set(OPERATIONS)
    assert len(OPERATIONS) == 33


@pytest.mark.parametrize("op_id", ALL)
def test_an_operation_answers_what_its_command_prints(client: TestClient, op_id: str) -> None:
    response = _post(client, op_id)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["result"], "the stores hold nothing for this operation"
    printed = _printed(op_id)
    if op_id == "trend":  # each says when it was made
        assert body["result"].pop("generated_at") and printed.pop("generated_at")
    assert body == {
        "operation": op_id,
        "result": printed,
        "truncated": False,
        "warnings": [],
    }


@pytest.mark.parametrize("op_id", ALL)
def test_no_byte_of_a_store_changes(client: TestClient, tmp_path: Path, op_id: str) -> None:
    before = _tree(tmp_path)
    assert "home/nova/registry.db" in before
    assert "home/nova/registry.db-wal" not in before

    assert _post(client, op_id).status_code == 200

    assert _tree(tmp_path) == before


@pytest.mark.parametrize("op_id", ALL)
def test_a_store_that_does_not_exist_is_not_created(
    home: Path, tmp_path: Path, op_id: str
) -> None:
    response = _post(_client(home), op_id)

    assert _tree(tmp_path) == {}
    assert not (home / "nova").exists()
    missing = (
        "label.get", "prompt.get", "prompt.history", "prompt.diff", "pricing.show",
        "session.show", "view.show", "trend",
    )  # fmt: skip
    if op_id in (*missing, "consent.verify", "hitl.context.verify", "model.chain.verify") or (
        op_id.startswith(("science.", "embodied.", "safety."))
    ):
        assert response.status_code == 404, response.text
    else:
        assert response.status_code == 200, response.text
        found = response.json()["result"]
        if op_id == "mcp.card.show":  # it describes the server: no store is needed
            return
        if op_id == "search":
            assert found["items"] == []
            return
        assert found == [] or not any(v for k, v in found.items() if k != "asset_name")


@pytest.mark.parametrize("op_id", ALL)
def test_a_token_without_the_scope_is_refused(
    client: TestClient, home: Path, monkeypatch: pytest.MonkeyPatch, op_id: str
) -> None:
    path = OPERATIONS[op_id].path
    read = _client(home, _mint("read"))
    assert _post(read, op_id).status_code == 200
    assert client.post(path, json=PARAMS[op_id], headers={"Authorization": ""}).status_code == 401

    monkeypatch.setitem(authz.ROUTE_SCOPES, ("POST", path), Scope.admin)
    assert _post(read, op_id).status_code == 403
    assert _post(client, op_id).status_code == 200

    monkeypatch.delitem(authz.ROUTE_SCOPES, ("POST", path))
    assert _post(client, op_id).status_code == 403, "an undeclared scope admits somebody"


@pytest.mark.parametrize("op_id", ALL)
def test_an_unknown_parameter_is_refused(client: TestClient, op_id: str) -> None:
    for name in ("db_path", "views_dir", "session_dir", "pricing_catalog"):
        response = _post(client, op_id, {**PARAMS[op_id], name: "x"})
        assert response.status_code == 422, response.text
        assert [e["type"] for e in response.json()["detail"]] == ["extra_forbidden"]


@pytest.mark.parametrize("op_id", [i for i in ALL if PARAMS[i] and i != "eval.score.config.list"])
def test_a_value_that_looks_like_a_path_is_refused(client: TestClient, op_id: str) -> None:
    texts = [name for name, value in PARAMS[op_id].items() if isinstance(value, str)]
    for name in texts:
        for value in ("../x", "a/../b", "/etc/passwd", "~/x", "a\\..\\b", "x:/etc", "x\0", "."):
            response = _post(client, op_id, {**PARAMS[op_id], name: value})
            assert response.status_code == 422, f"{name}={value!r}: {response.text}"


def test_the_parameters_have_no_path() -> None:
    names = {name for op in OPERATIONS.values() for name in op.params.model_fields}
    assert names == {
        "asset", "label", "ref", "prompt_id", "ref_a", "ref_b", "all_versions", "model_id", "at",
        "run_id", "direction", "action", "framework", "type",
        "text", "limit", "since", "until", "status", "stream", "session_id", "name",
        "metric", "group_by", "stat", "view", "base_url",
    }  # fmt: skip


@pytest.mark.parametrize(
    ("op_id", "asked", "key", "count"),
    [
        ("safety.tripwire.list", {"framework": "deepmind_fsf"}, "tripwire_triggers", 1),
        ("safety.signal.list", {"type": "autonomy"}, "autonomy_attempts", 2),
        ("safety.control.show", {"action": "sha256:" + "0" * 64}, "control_decisions", 0),
    ],
)
def test_safety_records_are_narrowed_as_the_commands_narrow_them(
    client: TestClient, op_id: str, asked: dict[str, str], key: str, count: int
) -> None:
    result = _post(client, op_id, {"run_id": RUN, **asked}).json()["result"]

    assert len(result[key]) == count
    name = next(iter(asked))
    refused = _post(client, op_id, {"run_id": RUN, name: "../x"})
    assert refused.status_code == 422, refused.text


@pytest.mark.parametrize("op_id", [i for i in ALL if i.startswith("safety.")])
def test_a_safety_record_below_admin_gets_no_whole_path(
    client: TestClient, home: Path, op_id: str
) -> None:
    response = _post(_client(home, _mint("read")), op_id)

    assert response.status_code == 200, response.text
    assert response.json()["result"]["capsule"]
    assert str(home) not in response.text


@pytest.mark.parametrize("op_id", [i for i in ALL if i.startswith("safety.")])
def test_a_damaged_safety_record_is_refused_without_its_value(
    client: TestClient, op_id: str
) -> None:
    path = _run_dir() / "capsule.yaml"
    capsule = yaml.safe_load(path.read_text(encoding="utf-8"))
    capsule["facets"]["frontier_safety"] = "a-recorded-value"
    path.write_text(yaml.safe_dump(capsule), encoding="utf-8")

    response = _post(client, op_id)

    assert response.status_code == 422, response.text
    assert "a-recorded-value" not in response.text


def _with_embodied(change: Callable[[dict[str, Any]], None]) -> None:
    path = _run_dir() / "capsule.yaml"
    capsule = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(capsule["facets"]["embodied"])
    path.write_text(yaml.safe_dump(capsule), encoding="utf-8")


def test_handoffs_are_narrowed_to_one_direction_as_the_command_does(client: TestClient) -> None:
    asked = {"run_id": RUN, "direction": "human_to_autonomy"}
    result = _post(client, "embodied.teleop.list", asked).json()["result"]

    assert (result["handoff_count"], result["shown"]) == (2, 1)
    assert [h["direction"] for h in result["handoffs"]] == ["human_to_autonomy"]
    refused = _post(client, "embodied.teleop.list", {"run_id": RUN, "direction": "../sideways"})
    assert refused.status_code == 422, refused.text


@pytest.mark.parametrize(
    ("op_id", "name"),
    [
        ("embodied.odd.show", "odd"),
        ("embodied.sim2real.show", "sim2real"),
        ("embodied.sim2real.verify", "sim2real"),
        ("embodied.teleop.list", "teleop"),
        ("embodied.timing.show", "timing"),
    ],
)
def test_a_damaged_embodied_record_is_refused_without_its_value(
    client: TestClient, op_id: str, name: str
) -> None:
    _with_embodied(lambda embodied: embodied.update({name: "a-recorded-value"}))

    response = _post(client, op_id)

    assert response.status_code == 422, response.text
    assert "a-recorded-value" not in response.text


def test_an_embodied_extra_value_is_answered(client: TestClient) -> None:
    # An unquoted YAML date is read as a date, which JSON has no type for.
    _with_embodied(lambda embodied: embodied["timing"][0].update(recorded_on=date(2024, 5, 1)))

    result = _post(client, "embodied.timing.show").json()["result"]

    assert result["timing"][0]["recorded_on"] == "2024-05-01"


def _limit_rows(monkeypatch: pytest.MonkeyPatch, op_id: str, most: int) -> None:
    monkeypatch.setitem(
        OPERATIONS, op_id, dataclasses.replace(OPERATIONS[op_id], max_rows=most)
    )


@pytest.mark.parametrize("op_id", sorted(LISTS))
def test_a_list_is_cut_at_the_row_limit(
    client: TestClient, home: Path, monkeypatch: pytest.MonkeyPatch, op_id: str
) -> None:
    def rows(body: dict[str, Any]) -> Any:
        found = body["result"]
        for key in (LISTS[op_id] or "").split("."):
            found = found[key] if key else found
        return found

    whole = rows(_post(client, op_id).json())
    assert len(whole) >= 2, "one row cannot show a cut"

    _limit_rows(monkeypatch, op_id, 1)
    cut = _post(_client(home), op_id).json()
    assert cut["truncated"] is True
    assert list(rows(cut)) == list(whole)[:1]

    if op_id == "label.status":  # its other lists are longer or empty: checked above
        return
    _limit_rows(monkeypatch, op_id, len(whole))
    exact = _post(_client(home), op_id).json()
    assert exact["truncated"] is False
    assert rows(exact) == whole


@pytest.mark.parametrize("op_id", ALL)
def test_an_answer_is_bounded_in_bytes(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, op_id: str
) -> None:
    whole = len(_post(client, op_id).content)
    monkeypatch.setattr(console_read, "_ENVELOPE_BYTES", 0)
    monkeypatch.setattr(console_read, "MAX_RESPONSE_BYTES", 40)
    monkeypatch.setattr(routes, "MAX_RESPONSE_BYTES", whole - 1)

    response = _post(client, op_id)

    if op_id in LISTS:
        assert response.status_code == 200, response.text
        assert response.json()["truncated"] is True
        assert len(response.content) < whole
    else:
        assert response.status_code == 413, response.text
        assert OPERATIONS[op_id].command in response.json()["detail"]


# ---------------------------------------------------------------------------
# The flag
# ---------------------------------------------------------------------------


def _capabilities(client: TestClient) -> set[str]:
    return {
        name
        for name in client.get("/api/version").json()["capabilities"]
        if name.startswith("console_read")
    }


def test_without_the_flag_nothing_is_mounted(home: Path) -> None:
    client = _client(home, console_read_enabled=False)
    for op_id in OPERATIONS:
        assert _post(client, op_id).status_code == 404
    assert _capabilities(client) == set()


def test_without_the_flag_a_server_with_pages_answers_as_for_any_unknown_path(
    home: Path, tmp_path: Path
) -> None:
    pages = tmp_path / "pages"
    pages.mkdir()
    client = _client(home, console_read_enabled=False, static_dir=pages)
    unknown = client.post("/api/console/no-such-route", json={})
    assert unknown.status_code in (404, 405)
    for op_id in OPERATIONS:
        response = _post(client, op_id)
        assert (response.status_code, response.text) == (unknown.status_code, unknown.text)


def test_the_flag_is_off_by_default(home: Path) -> None:
    app = create_app(token=TOKEN, capsule_dir=home / "capsules")
    client = TestClient(app, base_url="http://127.0.0.1")
    client.headers["Authorization"] = f"Bearer {TOKEN}"
    assert _post(client, "view.list").status_code == 404


def test_with_the_flag_each_operation_is_a_capability(home: Path) -> None:
    client = _client(home)
    assert _capabilities(client) == {op.capability for op in OPERATIONS.values()}
    flags = client.get("/api/version").json()["flag_dependent"]
    assert _capabilities(client) <= set(flags)


def test_no_route_takes_the_operation_from_the_request(home: Path) -> None:
    client = _client(home)
    for path in ("/api/console/read/label.get", "/api/console/read/", "/api/console/read/x"):
        assert client.post(path, json={}).status_code == 404
    assert client.get(OPERATIONS["view.list"].path).status_code == 405


# ---------------------------------------------------------------------------
# Limits that all operations share
# ---------------------------------------------------------------------------


def _run_instead(
    monkeypatch: pytest.MonkeyPatch, op_id: str, run: Callable[..., Answer], **changes: Any
) -> None:
    monkeypatch.setitem(
        OPERATIONS, op_id, dataclasses.replace(OPERATIONS[op_id], run=run, **changes)
    )


def test_a_body_over_64_kib_is_refused(client: TestClient) -> None:
    path = OPERATIONS["label.list"].path
    for body in (b'{"asset": "' + b"x" * (64 * 1024) + b'"}', b" " * (64 * 1024 + 1)):
        assert client.post(path, content=body).status_code == 413
        assert client.post(path, content=iter([body])).status_code == 413  # no Content-Length


def test_a_busy_server_answers_429_until_the_threads_have_ended(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    go_on, started = threading.Event(), threading.Semaphore(0)

    def waits(*_: Any) -> Answer:
        started.release()
        go_on.wait(30)
        return Answer([])

    _run_instead(monkeypatch, "view.list", waits, timeout_seconds=0.05)
    client = _client(home)
    with client:  # one event loop for all requests, as in a server
        try:
            for _ in range(AT_A_TIME):
                late = _post(client, "view.list")
                assert late.status_code == 504, late.text
                assert started.acquire(timeout=10)
            # All four were answered, and all four threads still run.
            for op_id in ("view.list", "session.list"):
                busy = _post(client, op_id)
                assert busy.status_code == 429, busy.text
                assert busy.headers["Retry-After"] == "1"
        finally:
            go_on.set()
        deadline = time.monotonic() + 10
        while _post(client, "session.list").status_code == 429:
            assert time.monotonic() < deadline, "the places were not given back"
            time.sleep(0.01)


def test_a_failed_operation_gives_its_place_back(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(*_: Any) -> Answer:
        raise OSError("no")

    _run_instead(monkeypatch, "view.list", fails)
    client = _client(home)
    assert {_post(client, "view.list").status_code for _ in range(AT_A_TIME * 2)} == {500}
    assert _post(client, "session.list").status_code == 200


# ---------------------------------------------------------------------------
# Errors and warnings name no server path
# ---------------------------------------------------------------------------


def _assert_no_path(text: str, tmp_path: Path) -> None:
    for secret in (str(tmp_path), tmp_path.name, "registry.db", "Traceback"):
        assert secret not in text


def test_an_error_has_no_path(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fails(*_: Any) -> Answer:
        raise PermissionError(13, "Permission denied", str(tmp_path / "registry.db"))

    _run_instead(monkeypatch, "view.list", fails)
    response = _post(_client(home), "view.list")
    assert response.status_code == 500
    assert "the read operation view.list failed" in response.json()["detail"]
    _assert_no_path(response.text, tmp_path)


@pytest.mark.parametrize("op_id", [i for i in ALL if i.split(".")[0] in ("label", "prompt")])
def test_a_damaged_registry_has_no_path(
    home: Path, tmp_path: Path, op_id: str
) -> None:
    (home / "nova").mkdir()
    (home / "nova" / "registry.db").write_bytes(b"not a database " * 500)
    response = _post(_client(home), op_id)
    assert response.status_code == 503, response.text
    _assert_no_path(response.text, tmp_path)


def _damage(sql: str, *values: str) -> None:
    with sqlite3.connect(Path(os.environ["NOVAFABRIC_HOME"]) / "registry.db") as conn:
        assert conn.execute(sql, values).rowcount
    conn.close()


@pytest.mark.parametrize(
    ("op_id", "sql", "value"),
    [
        ("prompt.get", "UPDATE assets SET spec_json = ?", "{broken"),
        ("prompt.get", "UPDATE assets SET spec_json = ?", "[" * 100_000),
        ("prompt.get", "UPDATE assets SET spec_json = CAST(? AS INTEGER)", "7"),
        ("prompt.get", "UPDATE assets SET spec_json = ?", '["/srv/x"]'),
        ("prompt.history", "UPDATE assets SET spec_json = ?", "7"),
        (
            "prompt.get",
            "UPDATE assets SET spec_json = json_set(spec_json, '$.template', ?)",
            "/srv/changed",
        ),
        ("annotate.queue.list", "UPDATE annotation_queues SET queue_json = ?", '{"a": "/srv/x"}'),
        ("eval.score.config.list", "UPDATE score_configs SET config_json = ?", '{"a": "/srv/x"}'),
    ],
)
def test_a_stored_record_that_cannot_be_used_is_not_repeated(
    client: TestClient, tmp_path: Path, op_id: str, sql: str, value: str
) -> None:
    _damage(sql, value)
    response = _post(client, op_id)
    assert response.status_code == 422, response.text
    assert "a stored record cannot be used" in response.json()["detail"]
    assert "/srv" not in response.text
    _assert_no_path(response.text, tmp_path)


def test_files_that_cannot_be_read_are_counted_without_their_names(
    client: TestClient, home: Path, tmp_path: Path
) -> None:
    Path(".novafabric/views/broken.yaml").write_text("{", encoding="utf-8")
    (home / "config" / "novafabric").mkdir(parents=True)
    (home / "config" / "novafabric" / "pricing.yaml").write_text("{", encoding="utf-8")
    broken = home / "nova" / "sessions" / ("0" * 26)
    broken.mkdir()
    (broken / "session.json").write_text("{", encoding="utf-8")

    for op_id, warning in (
        ("view.list", "1 view file cannot be read and is not listed"),
        ("session.list", "1 session cannot be read and is not listed"),
        ("pricing.show", "1 price catalog cannot be read and is not used"),
    ):
        response = _post(client, op_id)
        assert response.status_code == 200, response.text
        assert response.json()["warnings"] == [warning]
        assert response.json()["truncated"] is False
        _assert_no_path(response.text, tmp_path)


def test_a_link_in_a_store_is_not_followed(client: TestClient, home: Path, tmp_path: Path) -> None:
    views = Path(".novafabric/views")
    outside = tmp_path / "outside.yaml"
    outside.write_bytes((views / "alpha.yaml").read_bytes())
    (views / "linked.yaml").symlink_to(outside)
    sessions = home / "nova" / "sessions"
    manifest = next(sessions.glob("*/session.json"))
    linked = sessions / ("7" + "Z" * 25)
    linked.mkdir()
    (linked / "session.json").symlink_to(manifest)

    for op_id, listed in (("view.list", 2), ("session.list", 3)):
        body = _post(client, op_id).json()
        assert len(body["result"]) == listed
        assert body["warnings"] == []


_NOT_PATHS = "<b>x</b> /start C:\\x //opt/x /srv/data/in.txt"


@pytest.mark.parametrize("scope", ["read", "admin"])
def test_a_prompt_comes_back_as_it_is_stored(client: TestClient, home: Path, scope: str) -> None:
    from novafabric.registry.prompts import compute_content_hash, register_prompt_version

    chat = [{"role": "system", "content": _NOT_PATHS}]
    register_prompt_version("texts", _NOT_PATHS, ["/start"], {"stop": ["</b>", "/srv/x"]})
    register_prompt_version("texts", chat, ["/start"], {"stop": ["</b>", "/srv/y"]})
    caller = client if scope == "admin" else _client(home, _mint(scope))

    history = _post(caller, "prompt.history", {"prompt_id": "texts"}).json()
    one = _post(caller, "prompt.get", {"ref": "texts@1"}).json()
    diff = _post(caller, "prompt.diff", {"ref_a": "texts@1", "ref_b": "texts@2"}).json()

    first, second = history["result"]
    assert one["result"] == first
    assert first["template"] == _NOT_PATHS
    assert second["template"] == chat
    for record in (first, second):
        assert record["content_hash"] == compute_content_hash(
            record["template"], record["variables"], record["config"]
        )
    assert "/srv/x" in json.dumps(diff["result"])
    assert "/srv/y" in json.dumps(diff["result"])
    for body in (history, one, diff):
        assert body["warnings"] == []


@pytest.mark.parametrize(
    ("op_id", "stored", "shown"),
    [
        ("label.status", "/srv/data/evidence.zip", "evidence.zip"),
        ("session.list", f"/srv/data/run-1@sha256:{'0' * 64}", f"run-1@sha256:{'0' * 64}"),
        (
            "session.list",
            f"../../../srv/data/other area/run-1@sha256:{'0' * 64}",
            f"run-1@sha256:{'0' * 64}",
        ),
        ("pricing.show", "file:///srv/data/prices.csv", "file://prices.csv"),
        ("pricing.show", "file://localhost/srv/data/prices.csv", "file://prices.csv"),
    ],
)
def test_only_admin_sees_a_whole_server_path(
    client: TestClient, home: Path, op_id: str, stored: str, shown: str
) -> None:
    if op_id == "label.status":
        from novafabric.registry.protected_labels import protect_label

        protect_label("triage", "production", created_by="alice", policy_ref=stored)
    elif op_id == "session.list":
        manifest = next((home / "nova" / "sessions").glob("*/session.json"))
        record = json.loads(manifest.read_text(encoding="utf-8"))
        record["member_runs"] = [
            {
                "run_id": "01HZZZZZZZZZZZZZZZZZZZZZZZ",
                "capsule_ref": stored,
                "sequence": 0,
                "started_at": "2026-01-01T00:00:00Z",
            }
        ]
        manifest.write_text(json.dumps(record), encoding="utf-8")
    else:
        catalog = Path(".novafabric/pricing.yaml")
        catalog.write_text(
            catalog.read_text(encoding="utf-8") + f"    source: {stored}\n", encoding="utf-8"
        )

    whole = _post(client, op_id).json()
    assert f'"{stored}"' in json.dumps(whole["result"])
    assert whole["warnings"] == []

    others = _post(_client(home, _mint("read")), op_id).json()
    assert f'"{shown}"' in json.dumps(others["result"])
    assert "srv/data" not in json.dumps(others)
    assert len(others["warnings"]) == 1
    assert "shortened" in others["warnings"][0]


def _loads_seen(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The size of each stored prompt record that is parsed from now on."""
    from novafabric.registry import prompts

    seen: list[int] = []
    real = prompts._record_from_row

    def record(row: sqlite3.Row) -> dict[str, Any]:
        seen.append(len(row["spec_json"]))
        return real(row)

    monkeypatch.setattr(prompts, "_record_from_row", record)
    return seen


def test_a_history_loads_only_the_versions_it_can_answer(
    client: TestClient, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.registry.prompts import register_prompt_version

    for n in range(6):
        register_prompt_version("large", f"{n}" + "x" * 400)
    monkeypatch.setattr(console_read, "MAX_RESPONSE_BYTES", console_read._ENVELOPE_BYTES + 2500)
    seen = _loads_seen(monkeypatch)

    body = _post(client, "prompt.history", {"prompt_id": "large"}).json()

    assert body["truncated"] is True
    assert [r["version"] for r in body["result"]] == list(range(1, len(body["result"]) + 1))
    assert 0 < len(body["result"]) < 6
    assert sum(seen) <= 2500

    seen.clear()
    _limit_rows(monkeypatch, "prompt.history", 1)
    body = _post(_client(home), "prompt.history", {"prompt_id": "large"}).json()
    assert (len(body["result"]), body["truncated"], len(seen)) == (1, True, 1)


@pytest.mark.parametrize(
    ("op_id", "params"),
    [
        ("prompt.get", {"ref": "large"}),
        ("prompt.diff", {"ref_a": "large@1", "ref_b": "triage@1"}),
    ],
)
def test_a_prompt_over_the_size_limit_is_refused_before_it_is_read(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, op_id: str, params: dict[str, str]
) -> None:
    from novafabric.registry.prompts import register_prompt_version

    # Three bytes a character: the limit is on bytes.
    register_prompt_version("large", "\u20ac" * 1000)
    monkeypatch.setattr(console_read, "_MAX_PROMPT_BYTES", 2500)
    seen = _loads_seen(monkeypatch)

    response = _post(client, op_id, params)

    assert response.status_code == 413, response.text
    assert "nova prompt" in response.json()["detail"]
    assert seen == []


def test_a_locked_registry_is_a_timeout(client: TestClient, home: Path, tmp_path: Path) -> None:
    db = home / "nova" / "registry.db"
    writer = sqlite3.connect(db, isolation_level=None)
    try:
        assert writer.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
        writer.execute("BEGIN EXCLUSIVE")
        started = time.monotonic()
        response = _post(client, "label.list")
        waited = time.monotonic() - started
    finally:
        writer.close()
    assert response.status_code == 504, response.text
    assert "locked" in response.json()["detail"]
    assert 1.5 < waited < 4.5
    _assert_no_path(response.text, tmp_path)
    assert _post(client, "label.list").status_code == 200


def test_a_registry_too_large_to_copy_is_refused(
    client: TestClient, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.registry import read_only

    # A WAL that a killed server left, without its index: only a copy can read it.
    (home / "nova" / "registry.db-wal").write_bytes(b"x" * 100)
    monkeypatch.setattr(read_only, "_MOST_COPIED_BYTES", 1000)
    response = _post(client, "label.list")
    assert response.status_code == 503, response.text
    assert "too large" in response.json()["detail"]
    _assert_no_path(response.text, tmp_path)


def test_a_copy_stops_at_the_time_limit_and_gives_its_place_back(
    client: TestClient, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric import _sqlite_snapshot

    (home / "nova" / "registry.db-wal").write_bytes(b"x" * 100)
    real, copies = _sqlite_snapshot._copy_once, []

    def slow(*args: Any) -> bool:
        copies.append(args)
        time.sleep(0.05)
        real(*args)
        return False  # as when a writer moved the files meanwhile

    monkeypatch.setattr(_sqlite_snapshot, "_copy_once", slow)
    op = dataclasses.replace(OPERATIONS["label.list"], timeout_seconds=0.5)
    monkeypatch.setitem(OPERATIONS, "label.list", op)
    timed = _client(home)
    started = time.monotonic()
    response = _post(timed, "label.list")
    # The test client returns when the thread has ended too, which is what counts here.
    assert time.monotonic() - started < 5
    assert response.status_code == 504, response.text
    _assert_no_path(response.text, tmp_path)
    assert copies


def test_a_read_that_waits_for_a_copy_gives_its_place_back_at_the_time_limit(
    client: TestClient, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric import _sqlite_snapshot

    op = dataclasses.replace(OPERATIONS["label.list"], timeout_seconds=0.5)
    monkeypatch.setitem(OPERATIONS, "label.list", op)
    timed = _client(home)
    _sqlite_snapshot._LOCK.acquire()  # as another thread's copy does
    copy_ends = threading.Timer(5, _sqlite_snapshot._LOCK.release)
    copy_ends.start()
    try:
        response = _post(timed, "label.list")
        # The test client returns when the thread has ended: still during the copy.
        assert copy_ends.is_alive()
    finally:
        copy_ends.join()
    assert response.status_code == 504, response.text
    _assert_no_path(response.text, tmp_path)


@pytest.mark.parametrize(
    ("op_id", "table", "column"),
    [
        ("label.list", "asset_label_history", "reason"),
        ("label.history", "asset_label_history", "reason"),
        ("label.status", "asset_label_protection", "note"),
        ("label.status", "asset_label_pending_moves", "reason"),
        ("label.status", "asset_label_move_approvals", "note"),
        ("annotate.queue.list", "annotation_queues", "queue_json"),
        ("eval.score.config.list", "score_configs", "config_json"),
    ],
)
def test_a_row_over_the_size_limit_is_left_out_before_it_is_read(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, op_id: str, table: str, column: str
) -> None:
    from novafabric.registry import read_only

    if op_id == "label.status":
        from novafabric.registry.protected_labels import protect_label

        protect_label("triage", "production", created_by="alice", note="short")
    if table in ("asset_label_pending_moves", "asset_label_move_approvals"):
        _damage(_A_MOVE)
        _damage(_AN_APPROVAL)
    whole = _post(client, op_id).json()
    assert whole["truncated"] is False
    size = 5 * 1024 * 1024
    with sqlite3.connect(Path(os.environ["NOVAFABRIC_HOME"]) / "registry.db") as conn:
        for (trigger,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = ?", (table,)
        ).fetchall():
            conn.execute(f"DROP TRIGGER {trigger}")
        assert conn.execute(
            f"UPDATE {table} SET {column} = ?", (f'{{"/srv/x": "{"x" * size}"}}',)
        ).rowcount
    conn.close()

    read: list[int] = []
    real = read_only.stored_rows

    def seen(*args: Any, **options: Any) -> Iterator[sqlite3.Row]:
        for row in real(*args, **options):
            read.extend(len(value) for value in tuple(row) if isinstance(value, str))
            yield row

    for module in _READERS_OF_ROWS:
        monkeypatch.setattr(f"novafabric.{module}.stored_rows", seen)
    response = _post(client, op_id)
    assert response.status_code == 200, response.text
    assert response.json()["truncated"] is True
    assert "/srv/x" not in response.text
    assert max(read, default=0) < size


_READERS_OF_ROWS = (
    "registry.labels",
    "registry.protected_labels",
    "eval.annotation_store",
    "eval.score_config_catalog",
)
_A_MOVE = """
    INSERT INTO asset_label_pending_moves
        (move_id, schema_version, asset_name, label, proposed_version, proposed_by,
         proposer_key_fp, proposer_sig, proposed_at, required_approvals, state)
    VALUES ('01HZZZZZZZZZZZZZZZZZZZZZZZ', '0.1.0', 'triage', 'production', '1', 'alice',
            'fp', 'sig', '2026-01-01T00:00:00Z', 1, 'pending')
"""
_AN_APPROVAL = """
    INSERT INTO asset_label_move_approvals
        (approval_id, move_id, approver, approved_at, decision, approver_key_fp, approver_sig)
    VALUES ('01HZZZZZZZZZZZZZZZZZZZZZZY', '01HZZZZZZZZZZZZZZZZZZZZZZZ', 'bob',
            '2026-01-01T00:00:00Z', 'approve', 'fp', 'sig')
"""


def test_a_request_cannot_move_a_store_after_the_start(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The locations are the server's, taken once."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(elsewhere))
    assert len(_post(client, "view.list").json()["result"]) == 2
    assert len(_post(client, "session.list").json()["result"]) == 3


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


class _Open(BaseModel):
    pass


class _Ignoring(BaseModel):
    model_config = ConfigDict(extra="ignore")


def _operation(**changes: Any) -> ReadOperation:
    return dataclasses.replace(OPERATIONS["view.list"], **changes)


@pytest.mark.parametrize(
    ("changes", "says"),
    [
        ({"scope": None}, "declares no scope"),
        ({"scope": "read"}, "declares no scope"),
        ({"scope": Scope.public}, "declares no scope"),
        ({"params": _Open}, "not closed"),
        ({"params": _Ignoring}, "not closed"),
        ({"max_rows": 0}, "no row or time limit"),
        ({"timeout_seconds": 0}, "no row or time limit"),
        ({"stores": ()}, "STORE_TENANCY"),
        ({"stores": ("saved_views", "somewhere")}, "STORE_TENANCY"),
        ({"slug": "a/{b}"}, "slug"),
    ],
)
def test_an_operation_without_its_limits_is_not_registered(
    changes: dict[str, Any], says: str
) -> None:
    with pytest.raises(ValueError, match=says):
        operation_index([_operation(**changes)])


def test_an_operation_is_registered_once() -> None:
    with pytest.raises(ValueError, match="twice"):
        operation_index([_operation(), _operation(slug="other")])
    with pytest.raises(ValueError, match="twice"):
        operation_index([_operation(), _operation(id="other")])


def test_the_scope_is_required_by_default() -> None:
    fields = {f.name: f for f in dataclasses.fields(ReadOperation)}
    assert fields["scope"].default is None


def test_a_scope_the_route_table_does_not_enforce_stops_the_server(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(OPERATIONS, "view.list", _operation(scope=Scope.admin))
    with pytest.raises(RuntimeError, match="view.list"):
        _client(home)


@pytest.fixture(autouse=True)
def _no_live_state(home: Path) -> Iterator[None]:
    yield
