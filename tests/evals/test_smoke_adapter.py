from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from novafabric.evals.suites.smoke import SmokeAdapter


@pytest.fixture
def smoke() -> SmokeAdapter:
    return SmokeAdapter()


def _make_capsule(tmp_path: Path, *, with_capsule_yaml: bool = True,
                  with_run_id: bool = True, with_replay_policy: bool = True) -> Path:
    """Create a minimal capsule directory for testing."""
    capsule_dir = tmp_path / "capsule"
    capsule_dir.mkdir()

    if with_capsule_yaml:
        data: dict[str, object] = {"schema_version": "0.1.0"}
        if with_run_id:
            data["run_id"] = "01TEST1234567890ABCDEFGHIJ"
        (capsule_dir / "capsule.yaml").write_text(yaml.dump(data))

    if with_replay_policy:
        (capsule_dir / "replay.yaml").write_text("allow_readonly: true\n")

    return capsule_dir


def test_smoke_adapter_suite_id(smoke: SmokeAdapter) -> None:
    assert smoke.suite_id() == "novafabric-smoke-v1"


def test_smoke_adapter_oci_digest_is_empty(smoke: SmokeAdapter) -> None:
    assert smoke.oci_digest() == ""


def test_run_on_valid_capsule_returns_passed_true(tmp_path: Path, smoke: SmokeAdapter) -> None:
    capsule_dir = _make_capsule(tmp_path)
    result = smoke.run(capsule_dir, {})
    assert result.passed is True
    assert result.capsule_id == "01TEST1234567890ABCDEFGHIJ"
    assert all(m.passed for m in result.metrics)


def test_run_on_capsule_missing_capsule_yaml_returns_passed_false(
    tmp_path: Path, smoke: SmokeAdapter
) -> None:
    capsule_dir = _make_capsule(tmp_path, with_capsule_yaml=False)
    result = smoke.run(capsule_dir, {})
    assert result.passed is False
    schema_metric = next(m for m in result.metrics if m.name == "capsule_schema")
    assert schema_metric.passed is False
    assert result.capsule_id == "unknown"


def test_run_on_capsule_yaml_without_run_id_fails_capsule_schema(
    tmp_path: Path, smoke: SmokeAdapter
) -> None:
    capsule_dir = _make_capsule(tmp_path, with_run_id=False)
    result = smoke.run(capsule_dir, {})
    schema_metric = next(m for m in result.metrics if m.name == "capsule_schema")
    assert schema_metric.passed is False
    assert result.capsule_id == "unknown"
    # Overall must be False because capsule_schema failed
    assert result.passed is False


def test_run_on_capsule_without_replay_policy_fails_replay_metric(
    tmp_path: Path, smoke: SmokeAdapter
) -> None:
    capsule_dir = _make_capsule(tmp_path, with_replay_policy=False)
    result = smoke.run(capsule_dir, {})
    replay_metric = next(m for m in result.metrics if m.name == "replay_policy_present")
    assert replay_metric.passed is False
    assert result.passed is False


def test_run_returns_eval_result_with_two_metrics(tmp_path: Path, smoke: SmokeAdapter) -> None:
    capsule_dir = _make_capsule(tmp_path)
    result = smoke.run(capsule_dir, {})
    metric_names = {m.name for m in result.metrics}
    assert "capsule_schema" in metric_names
    assert "replay_policy_present" in metric_names


def test_run_capsule_id_from_run_id_field(tmp_path: Path, smoke: SmokeAdapter) -> None:
    capsule_dir = tmp_path / "cap"
    capsule_dir.mkdir()
    import yaml as _yaml
    (capsule_dir / "capsule.yaml").write_text(
        _yaml.dump({"run_id": "MY_CUSTOM_RUN_ID", "schema_version": "0.1.0"})
    )
    (capsule_dir / "replay-policy.yaml").write_text("allow_readonly: true\n")
    result = smoke.run(capsule_dir, {})
    assert result.capsule_id == "MY_CUSTOM_RUN_ID"


# ── review eval-adapters-query-07: the policy file every capture writes ───────


def test_a_capsule_from_a_real_capture_passes(tmp_path: Path, smoke: SmokeAdapter) -> None:
    """The suite looked for replay-policy.yaml; every capture writes replay.yaml."""
    import sys

    from novafabric.capture.orchestrator import CaptureOrchestrator

    capsule_dir = CaptureOrchestrator(base_dir=tmp_path / "runs").run(
        command=[sys.executable, "-c", "pass"]
    ).capsule_dir
    result = smoke.run(capsule_dir, {})
    assert {m.name: m.passed for m in result.metrics} == {
        "capsule_schema": True,
        "replay_policy_present": True,
    }
    assert result.passed is True


def test_the_manifest_names_the_policy_file(tmp_path: Path, smoke: SmokeAdapter) -> None:
    capsule_dir = _make_capsule(tmp_path, with_replay_policy=False)
    manifest = yaml.safe_load((capsule_dir / "capsule.yaml").read_text())
    manifest["replay_policy_ref"] = "policy-v2.yaml"
    (capsule_dir / "capsule.yaml").write_text(yaml.dump(manifest))
    (capsule_dir / "replay.yaml").write_text("allow_readonly: true\n")  # not the named one
    assert smoke.run(capsule_dir, {}).passed is False
    (capsule_dir / "policy-v2.yaml").write_text("allow_readonly: true\n")
    assert smoke.run(capsule_dir, {}).passed is True


@pytest.mark.parametrize("ref", ["../outside.yaml", "/etc/hostname", "sub/replay.yaml", ""])
def test_a_policy_ref_outside_the_capsule_root_fails(
    tmp_path: Path, smoke: SmokeAdapter, ref: str
) -> None:
    capsule_dir = _make_capsule(tmp_path)
    (tmp_path / "outside.yaml").write_text("x: 1\n")
    (capsule_dir / "sub").mkdir()
    (capsule_dir / "sub" / "replay.yaml").write_text("x: 1\n")
    manifest = yaml.safe_load((capsule_dir / "capsule.yaml").read_text())
    manifest["replay_policy_ref"] = ref
    (capsule_dir / "capsule.yaml").write_text(yaml.dump(manifest))
    metrics = {m.name: m.passed for m in smoke.run(capsule_dir, {}).metrics}
    assert metrics["replay_policy_present"] is False


def test_a_symlinked_policy_file_does_not_count(tmp_path: Path, smoke: SmokeAdapter) -> None:
    capsule_dir = _make_capsule(tmp_path, with_replay_policy=False)
    (tmp_path / "elsewhere.yaml").write_text("x: 1\n")
    (capsule_dir / "replay.yaml").symlink_to(tmp_path / "elsewhere.yaml")
    metrics = {m.name: m.passed for m in smoke.run(capsule_dir, {}).metrics}
    assert metrics["replay_policy_present"] is False


# ── a run_id key with no run id in it, and an unbounded manifest read ─────────


def _write_manifest(capsule_dir: Path, text: str) -> None:
    (capsule_dir / "capsule.yaml").write_text(text)


@pytest.mark.parametrize(
    "run_id_line",
    ["run_id: null", "run_id: ''", "run_id: '   '", "run_id: 12345", "run_id: [a, b]", "run_id:"],
)
def test_a_run_id_key_without_a_run_id_fails_capsule_schema(
    tmp_path: Path, smoke: SmokeAdapter, run_id_line: str
) -> None:
    """``"run_id" in data`` passed a null or empty run id and reported capsule_id 'None'."""
    capsule_dir = _make_capsule(tmp_path)
    _write_manifest(capsule_dir, f"schema_version: '0.1.0'\n{run_id_line}\n")
    result = smoke.run(capsule_dir, {})
    metrics = {m.name: m.passed for m in result.metrics}
    assert metrics["capsule_schema"] is False
    assert result.capsule_id == "unknown"
    assert result.passed is False


def test_a_string_run_id_still_passes(tmp_path: Path, smoke: SmokeAdapter) -> None:
    capsule_dir = _make_capsule(tmp_path)
    _write_manifest(capsule_dir, "run_id: 01ARZ3NDEKTSV4RRFFQ69G5FAV\n")
    result = smoke.run(capsule_dir, {})
    assert result.passed is True
    assert result.capsule_id == "01ARZ3NDEKTSV4RRFFQ69G5FAV"


def test_an_oversized_manifest_is_refused_not_read(
    tmp_path: Path, smoke: SmokeAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """capsule.yaml was read whole, whatever its size; now it is bounded."""
    import novafabric.evals.suites.smoke as smoke_mod

    capsule_dir = _make_capsule(tmp_path)
    manifest = (capsule_dir / "capsule.yaml").read_text()
    monkeypatch.setattr(smoke_mod, "_MAX_CAPSULE_YAML_BYTES", len(manifest.encode()) - 1)
    result = smoke.run(capsule_dir, {})
    metrics = {m.name: m.passed for m in result.metrics}
    assert metrics["capsule_schema"] is False
    assert result.capsule_id == "unknown"
    assert result.passed is False


def test_a_manifest_exactly_at_the_bound_is_read(
    tmp_path: Path, smoke: SmokeAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    import novafabric.evals.suites.smoke as smoke_mod

    capsule_dir = _make_capsule(tmp_path)
    manifest = (capsule_dir / "capsule.yaml").read_text()
    monkeypatch.setattr(smoke_mod, "_MAX_CAPSULE_YAML_BYTES", len(manifest.encode()))
    assert smoke.run(capsule_dir, {}).passed is True


def test_the_default_bound_is_the_manifest_bound_of_other_readers() -> None:
    import novafabric.evals.suites.smoke as smoke_mod
    from novafabric._capsule_manifest import _MAX_MANIFEST_BYTES

    assert smoke_mod._MAX_CAPSULE_YAML_BYTES == _MAX_MANIFEST_BYTES


def test_a_deeply_nested_manifest_fails_the_check_not_the_run(
    tmp_path: Path, smoke: SmokeAdapter
) -> None:
    capsule_dir = _make_capsule(tmp_path)
    _write_manifest(capsule_dir, "[" * 20000 + "]" * 20000 + "\n")
    result = smoke.run(capsule_dir, {})
    metrics = {m.name: m.passed for m in result.metrics}
    assert metrics["capsule_schema"] is False
    assert result.passed is False


def test_eval_run_cli_exits_1_on_a_null_run_id(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from novafabric.cli.main import app

    capsule_dir = _make_capsule(tmp_path)
    _write_manifest(capsule_dir, "run_id: null\n")
    result = CliRunner().invoke(
        app, ["eval", "run", str(capsule_dir), "--suite", "novafabric-smoke-v1"]
    )
    assert isinstance(result.exception, SystemExit), result.output
    assert result.exit_code == 1, result.output
