"""No score is accepted for a capsule whose seal does not verify.

A valid seal and no seal behave as before; a broken one is refused by every writer that is
given the capsule, naming the capsule directory and the reason code only.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from _sealed_capsule import seal_home, sealed_capsule, tree
from assurance_challenge import corpus
from fastapi.testclient import TestClient
from typer.testing import CliRunner

import novafabric.trust.keyring as kr
from novafabric.cli.main import app
from novafabric.compliance.export import _seal_guard
from novafabric.eval.score_store import ScoreStoreError, append_capsule_score
from novafabric.eval.score_submission import CapsuleSealBrokenError, submit
from novafabric.eval.scores import SCORES_FILENAME, Score, ScoreSource, ScoreValueType
from novafabric.serve import app as serve_app
from novafabric.server import deps
from novafabric.server.app import create_app as create_server_app
from novafabric.server.config import ServerConfig
from novafabric.trust.novaseal import capsule_verify
from novafabric.viewer.view import build_capsule_view

runner = CliRunner()

RUN = str(corpus.manifest()["run_id"])
TOKEN = "broken-seal-token"
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}
_SPAN = "sha256:" + "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
_CARD = "sha256:" + "1" * 64
_BODY: dict[str, Any] = {
    "name": "m",
    "value": 0.5,
    "value_type": "numeric",
    "source": "code",
    "evaluator_id": "ci://x",
    "subject": _SPAN,
    "eval_card_digest": _CARD,
}


@pytest.fixture(autouse=True)
def iso_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(kr, "_KEYRING_DIR", tmp_path / "keyring")
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "dashboard.jsonl"))
    seal_home(tmp_path / "nfhome", monkeypatch)


def _capsule(tmp_path: Path) -> Path:
    trace = json.dumps({"span_id": "s1", "span_digest": _SPAN}) + "\n"
    return sealed_capsule(tmp_path / "runs" / RUN, {"trace.jsonl": trace})


def _edit_output(capsule: Path) -> None:
    (capsule / "outputs" / "stdout.txt").write_text("edited after sealing\n")


def _edit_manifest(capsule: Path) -> None:
    manifest = capsule / "capsule.yaml"
    manifest.write_text(manifest.read_text().replace("success", "failure"))


def _damage_envelope(capsule: Path) -> None:
    (capsule / ".seal" / "manifest.dsse").write_text("[1]")


_TAMPERS = [_edit_output, _edit_manifest, _damage_envelope]


def _broken(tmp_path: Path, tamper: Any = _edit_output) -> Path:
    capsule = _capsule(tmp_path)
    tamper(capsule)
    return capsule


def _stored() -> list[Path]:
    home = Path(os.environ["NOVAFABRIC_HOME"])
    return list((home / "scores").rglob("*.jsonl"))


def _score() -> Score:
    return Score(
        subject=_SPAN,
        name="m",
        value=0.5,
        value_type=ScoreValueType.NUMERIC,
        source=ScoreSource.CODE,
        evaluator_id="ci://x",
        eval_card_digest=_CARD,
    )


def _submit(capsule: Path, **kw: Any) -> Any:
    return submit(
        capsule,
        name="m",
        value=0.5,
        value_type=ScoreValueType.NUMERIC,
        source=ScoreSource.CODE,
        evaluator_id="ci://x",
        subject=_SPAN,
        eval_card_digest=_CARD,
        **kw,
    )


def _serve(tmp_path: Path) -> TestClient:
    application = serve_app.create_app(
        token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "registry.db"
    )
    return TestClient(application, raise_server_exceptions=False)


def _server(tmp_path: Path) -> TestClient:
    application = create_server_app(
        ServerConfig(db_path=str(tmp_path / "server.db"), insecure_no_auth=True)
    )
    application.dependency_overrides[deps.get_capsule_dir] = lambda: tmp_path / "runs"
    return TestClient(application, raise_server_exceptions=False)


def _post(tmp_path: Path, side: str) -> Any:
    if side == "serve":
        return _serve(tmp_path).post(f"/api/runs/{RUN}/scores", headers=HEADERS, json=_BODY)
    return _server(tmp_path).post(f"/v0/capsules/{RUN}/scores", json=_BODY)


@pytest.mark.parametrize("side", ["serve", "server"])
@pytest.mark.parametrize("tamper", _TAMPERS)
def test_the_routes_refuse_a_broken_seal(tmp_path: Path, side: str, tamper: Any) -> None:
    capsule = _broken(tmp_path, tamper)
    before = tree(capsule)
    response = _post(tmp_path, side)
    assert response.status_code == 409, response.text
    assert f"capsule {RUN}: seal verification failed (reason: " in response.text
    assert str(tmp_path) not in response.text
    assert tree(capsule) == before
    assert _stored() == []


@pytest.mark.parametrize("side", ["serve", "server"])
def test_the_routes_still_take_a_valid_seal(tmp_path: Path, side: str) -> None:
    _capsule(tmp_path)
    response = _post(tmp_path, side)
    assert response.status_code == 201, response.text
    assert len(_stored()) == 1


def test_submission_names_the_directory_and_reason_only(tmp_path: Path) -> None:
    capsule = _broken(tmp_path)
    with pytest.raises(CapsuleSealBrokenError) as refused:
        _submit(capsule)
    assert f"capsule {RUN}: seal verification failed (reason: evidence_modified)" in str(
        refused.value
    )
    assert str(tmp_path) not in str(refused.value)
    assert _stored() == []


def test_replaying_a_stored_score_is_refused_once_the_seal_breaks(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    first = _submit(capsule)
    _edit_output(capsule)
    with pytest.raises(CapsuleSealBrokenError):
        _submit(capsule, score_id=first.score.score_id)


def test_score_submit_command_refuses(tmp_path: Path) -> None:
    capsule = _broken(tmp_path)
    result = runner.invoke(
        app,
        ["score", "submit", "--capsule", str(capsule), "--name", "m", "--value", "0.5",
         "--value-type", "numeric", "--evaluator", "ci://x", "--subject", _SPAN,
         "--source", "code", "--eval-card", _CARD],
    )  # fmt: skip
    assert result.exit_code == 2, result.output
    error = json.loads(result.stderr.strip().splitlines()[-1])
    assert error["error"] == "seal_invalid"
    assert "(reason: evidence_modified)" in error["message"]
    assert str(tmp_path) not in error["message"]


@pytest.mark.parametrize("tamper", _TAMPERS)
def test_the_shared_writer_refuses(tmp_path: Path, tamper: Any) -> None:
    capsule = _broken(tmp_path, tamper)
    before = tree(capsule)
    with pytest.raises(ScoreStoreError, match="seal verification failed"):
        append_capsule_score(capsule, _score())
    assert tree(capsule) == before
    assert _stored() == []


def test_eval_offline_emit_score_refuses(tmp_path: Path) -> None:
    capsule = _broken(tmp_path)
    result = runner.invoke(
        app,
        ["eval", "offline", "--capsule", str(capsule), "--check", "coverage",
         "--declared-tools", "a", "--emit-score"],
    )  # fmt: skip
    assert result.exit_code == 2, result.output
    assert _stored() == []
    assert not (capsule / SCORES_FILENAME).exists()


# ── Reads return what exists, and say the seal is broken ────────────────────

_FINDING = f"capsule {RUN}: seal verification failed (reason: "


def _get(tmp_path: Path, side: str) -> Any:
    if side == "serve":
        return _serve(tmp_path).get(f"/api/runs/{RUN}", headers=HEADERS)
    return _server(tmp_path).get(f"/v0/capsules/{RUN}")


@pytest.mark.parametrize("side", ["serve", "server"])
def test_run_detail_reports_a_broken_seal(tmp_path: Path, side: str) -> None:
    capsule = _capsule(tmp_path)
    intact = _get(tmp_path, side)
    assert intact.status_code == 200, intact.text
    assert "findings" not in intact.json()
    _edit_output(capsule)
    response = _get(tmp_path, side)
    assert response.status_code == 200, response.text
    assert response.json()["run_id"] == RUN
    [finding] = response.json()["findings"]
    assert finding["code"] == "seal_invalid"
    assert finding["message"].startswith(_FINDING)
    assert str(tmp_path) not in finding["message"]


@pytest.mark.parametrize("named_by", ["--capsule", "--scores-file"])
def test_score_list_returns_the_scores_and_reports_a_broken_seal(
    tmp_path: Path, named_by: str
) -> None:
    capsule = _capsule(tmp_path)
    append_capsule_score(capsule, _score())
    target = capsule if named_by == "--capsule" else capsule / SCORES_FILENAME
    command = ["eval", "score", "list", named_by, str(target), "--json"]
    intact = runner.invoke(app, command)
    assert intact.exit_code == 0, intact.output
    assert "seal_invalid" not in intact.output
    _edit_output(capsule)
    result = runner.invoke(app, command)
    assert result.exit_code == 0, result.output
    assert len(json.loads(result.stdout)) == 1
    assert f"seal_invalid: {_FINDING}" in result.stderr


def test_the_html_view_reports_a_broken_seal(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    append_capsule_score(capsule, _score())
    assert "seal_invalid" not in build_capsule_view(capsule).view["notes"]
    _edit_output(capsule)
    result = build_capsule_view(capsule)
    assert len(result.view["scores"]) == 1
    assert f"seal_invalid: {_FINDING}" in result.view["notes"]
    assert any(w.startswith("seal_invalid: ") for w in result.warnings)


def test_experiment_run_prints_its_result_and_loses_only_the_store_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(
        _seal_guard,
        "capsule_seal_verdict",
        lambda *a, **k: capsule_verify.SealVerdict("invalid", "signature_invalid"),
    )
    data = tmp_path / "ds.jsonl"
    data.write_text(json.dumps({"item_id": "a", "input": "hi", "expected": "hi"}) + "\n")
    result = runner.invoke(
        app,
        ["experiment", "run", "--dataset", str(data), "--target", "stub-agent@1.0.0",
         "--runs-dir", str(tmp_path / "items"), "--experiments-dir", str(tmp_path / "exps"),
         sys.executable, "-c", "import sys; print(sys.argv[1])", "{input}"],
    )  # fmt: skip
    assert result.exit_code == 2, result.output
    printed = " ".join(result.output.split())
    assert "items: 1/1 ok" in printed
    assert "exact_match: " in printed and "=1.000 n=1" in printed
    assert "score not stored" in printed
    assert "seal verification failed (reason: signature_invalid)" in printed
    assert printed.index("=1.000") < printed.index("score not stored")
    # Said once. A log record would reach stderr too, before the result: nova sets no handler.
    assert "score not stored" not in caplog.text
    assert _stored() == []
    [record] = (tmp_path / "exps").glob("*.json")
    [run] = json.loads(record.read_text())["runs"]
    assert run["status"] == "ok" and len(run["score_ids"]) == 1
