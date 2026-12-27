"""A denied ``replay_mutating`` gate is a message and an exit code, not a traceback.

Regression: ``nova replay --allow-mutating`` with ``opa`` installed (or with
``NOVAFABRIC_POLICY_BUNDLE_PATH`` set and no ``opa``) ended in a
``PolicyDeniedError`` traceback, and for the built-in policy the reason was empty.
The gate itself stays: ``nova replay`` sends no roles, so the built-in policy,
which allows only ``admin``, refuses.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.policy import PolicyDecision

runner = CliRunner()

WRITE_CLI_FLAGS = [
    "--allow-mutating",
    "--allow-external-side-effects",
    "--allow-unknown-mutation",
]

_DEFAULTS = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "novafabric"
    / "policies"
    / "novafabric"
    / "defaults"
)


@pytest.fixture(autouse=True)
def _private_audit_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))


def _decide(monkeypatch: pytest.MonkeyPatch, *, allow: bool, reason: str) -> MagicMock:
    engine = MagicMock()
    engine.evaluate.return_value = PolicyDecision(
        allow=allow, reason=reason, decision_id="decision-7"
    )
    monkeypatch.setattr("novafabric.replay._engine.get_policy_engine", lambda: engine)
    return engine


def _replay(tmp_path: Path, *flags: str) -> tuple[int, str, BaseException | None, Path]:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    manifest = {"run_id": "run-denial-1", "command": ["true"]}
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    out = tmp_path / "out"
    result = runner.invoke(
        app, ["replay", str(capsule), "--dry-run", *flags, "-o", str(out)]
    )
    return result.exit_code, result.output, result.exception, out


# ── success ─────────────────────────────────────────────────────────────────


def test_an_allowed_write_replay_prints_no_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _decide(monkeypatch, allow=True, reason="subject has the admin role")
    code, output, _, _ = _replay(tmp_path, "--allow-mutating")
    assert code == 0, output
    assert "replay refused" not in output


# ── failure ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("flag", WRITE_CLI_FLAGS)
def test_a_denial_says_why_and_what_would_permit_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    _decide(monkeypatch, allow=False, reason="only admins may do this")
    code, output, exception, out = _replay(tmp_path, flag)
    assert code == 1, output
    assert isinstance(exception, SystemExit), exception
    assert "Traceback" not in output
    assert "replay refused" in output
    assert "only admins may do this" in output
    assert "decision_id=decision-7" in output
    assert 'subject.user "cli" with no roles' in output
    assert "NOVAFABRIC_POLICY_BUNDLE_PATH" in output
    assert not out.exists()


def test_a_configured_bundle_without_opa_is_a_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real engine selection: no ``opa`` on PATH, a bundle configured."""
    empty = tmp_path / "empty-path"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.setenv("NOVAFABRIC_POLICY_BUNDLE_PATH", str(tmp_path / "bundle"))
    with pytest.warns(UserWarning, match="opa binary was not found"):
        code, output, exception, out = _replay(tmp_path, "--allow-mutating")
    assert code == 1, output
    assert isinstance(exception, SystemExit), exception
    assert "replay refused" in output
    assert "Install OPA or unset the variable" in output
    assert not out.exists()


# ── edge ────────────────────────────────────────────────────────────────────


def test_an_empty_reason_is_stated_as_such(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An operator's policy need not define ``reason``."""
    _decide(monkeypatch, allow=False, reason="")
    code, output, _, _ = _replay(tmp_path, "--allow-mutating")
    assert code == 1, output
    assert "the policy gave no reason" in output


def test_a_reason_cannot_write_to_the_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _decide(monkeypatch, allow=False, reason="no\x1b[2Jway")
    code, output, _, _ = _replay(tmp_path, "--allow-mutating")
    assert code == 1, output
    assert "\x1b[2J" not in output


def test_the_built_in_policy_states_its_reason() -> None:
    """Without it the built-in denial has an empty reason in the message and audit log."""
    rego = (_DEFAULTS / "replay_mutating.rego").read_text(encoding="utf-8")
    assert "default allow := false" in rego
    assert '"admin" in input.subject.roles' in rego
    assert "default reason :=" in rego
