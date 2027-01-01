"""Readers that tests/test_yaml_readers_bounded.py does not reach refuse a file that expands on load.

Each file is a few hundred bytes of anchors and aliases whose expansion is far
over the (lowered) limit. The loader refuses it from the node graph, so nothing
is expanded; every test also has to finish quickly. A control file without the
aliases shows each reader still reads what it was reading.
"""

from __future__ import annotations

import contextlib
import importlib
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric import _bounded_yaml
from novafabric.cli.main import app

runner = CliRunner()
REFUSED = "YAML document refused"

#: ~400 bytes on disk; as a tree it holds 10**4 scalars once expanded.
EXPANDING = "x0: &x0 [v, v, v, v, v, v, v, v, v, v]\n" + "".join(
    f"x{n}: &x{n} [{', '.join([f'*x{n - 1}'] * 10)}]\n" for n in range(1, 4)
)
MANIFEST = "run_id: run-a\nstatus: success\ncommand: [python]\n"
SECONDS = 5.0


@pytest.fixture(scope="module", autouse=True)
def dashboard_imported() -> None:
    """Import the dashboard once, outside the time each test is allowed."""
    with contextlib.suppress(ImportError):
        importlib.import_module("novafabric.serve.app")


@pytest.fixture(autouse=True)
def small_limit_and_fast(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(_bounded_yaml, "MAX_ALIAS_EXPANSION", 500)
    assert len(EXPANDING) < 600
    start = time.monotonic()
    yield
    assert time.monotonic() - start < SECONDS


def _capsule(root: Path, *, expanding: bool, name: str = "run-a") -> Path:
    capsule = root / name
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(MANIFEST + (EXPANDING if expanding else ""))
    return capsule


def _flat(text: str) -> str:
    return " ".join(text.split())


# ── nova classify ────────────────────────────────────────────────────────────


def test_classify_run_input_exits_two(tmp_path: Path) -> None:
    path = tmp_path / "system.yaml"
    path.write_text("name: s\n" + EXPANDING)
    result = runner.invoke(app, ["classify", "run", "--input", str(path)])
    assert result.exit_code == 2, result.output
    assert "not valid YAML" in _flat(result.output)


def test_classify_from_capsule_exits_two(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, expanding=True)
    result = runner.invoke(app, ["classify", "from-capsule", str(capsule)])
    assert result.exit_code == 2, result.output
    assert "not valid YAML" in _flat(result.output)


def test_classify_vocabulary_listing_shows_no_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.cli import classify

    framework = tmp_path / "vocab" / "fw"
    framework.mkdir(parents=True)
    (framework / "ok.yaml").write_text("version: 1.2.3\nreference: Good\n")
    (framework / "big.yaml").write_text("version: 9.9.9\nreference: Bad\n" + EXPANDING)
    monkeypatch.setattr(classify, "_DEFAULT_VOCAB_DIR", tmp_path / "vocab")
    result = runner.invoke(app, ["classify", "list-vocabularies"])
    assert result.exit_code == 0, result.output
    text = _flat(result.output)
    assert "1.2.3" in text
    assert "9.9.9" not in text


# ── registry suggestions ─────────────────────────────────────────────────────


def test_suggestion_engine_refuses_the_manifest(tmp_path: Path) -> None:
    from novafabric.registry.suggestion_engine import SuggestionEngine

    capsule = _capsule(tmp_path, expanding=True)
    with pytest.raises(_bounded_yaml.YamlLimitError, match=REFUSED):
        SuggestionEngine().analyze(capsule)
    # the control: the same manifest without the aliases is read
    assert SuggestionEngine().analyze(_capsule(tmp_path, expanding=False, name="run-b"))


# ── session view ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("expanding", [True, False])
def test_session_view_reads_no_status_from_an_expanding_manifest(
    tmp_path: Path, expanding: bool
) -> None:
    from novafabric.session.manifest import MemberRun, capsule_manifest_digest
    from novafabric.session.view import _resolve_one

    capsule = _capsule(tmp_path, expanding=expanding)
    member = MemberRun(
        run_id="run-a",
        capsule_ref=f"run-a@{capsule_manifest_digest(capsule)}",
        sequence=0,
        started_at="2026-07-01T00:00:00Z",
    )
    resolved = _resolve_one(member, tmp_path, None)
    assert resolved.status == "ok"
    assert resolved.run_status == (None if expanding else "success")


# ── export-blob packing ──────────────────────────────────────────────────────


def test_export_blob_names_the_capsule_by_directory_not_by_the_manifest(tmp_path: Path) -> None:
    from novafabric.export_blob.packing import capsule_identifier

    assert capsule_identifier(_capsule(tmp_path, expanding=False, name="dir-a")) == "run-a"
    assert capsule_identifier(_capsule(tmp_path, expanding=True, name="dir-b")) == "dir-b"


# ── assure ───────────────────────────────────────────────────────────────────


def test_assure_reader_refuses_with_the_required_file_error(tmp_path: Path) -> None:
    from novafabric._capsule_fs import CapsuleRequiredFileError
    from novafabric.assure.checks import read_yaml_mapping

    path = _capsule(tmp_path, expanding=True) / "capsule.yaml"
    with pytest.raises(CapsuleRequiredFileError, match=REFUSED) as raised:
        read_yaml_mapping(path)
    assert raised.value.rel == "capsule.yaml"
    control = _capsule(tmp_path, expanding=False, name="run-b") / "capsule.yaml"
    assert read_yaml_mapping(control)["run_id"] == "run-a"


# ── nova cost rollup ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("suffix", [".yaml", ".yml"])
def test_cost_rollup_attribution_file_exits_two(tmp_path: Path, suffix: str) -> None:
    delegation = tmp_path / "delegation.json"
    delegation.write_text('{"grants": []}')
    attribution = tmp_path / f"attribution{suffix}"
    attribution.write_text("facets: {}\n" + EXPANDING)
    result = runner.invoke(app, ["cost", "rollup", str(delegation), str(attribution)])
    assert result.exit_code == 2, result.output
    assert REFUSED in _flat(result.output)


def test_cost_rollup_delegation_file_exits_two(tmp_path: Path) -> None:
    delegation = tmp_path / "delegation.yaml"
    delegation.write_text("grants: []\n" + EXPANDING)
    attribution = tmp_path / "attribution.json"
    attribution.write_text("{}")
    result = runner.invoke(app, ["cost", "rollup", str(delegation), str(attribution)])
    assert result.exit_code == 2, result.output
    assert REFUSED in _flat(result.output)


# ── nova verify (alert run id) ───────────────────────────────────────────────


def test_verify_alert_carries_no_run_id_from_an_expanding_manifest(tmp_path: Path) -> None:
    from novafabric.cli.verify import _manifest_run_id

    assert _manifest_run_id(_capsule(tmp_path, expanding=False)) == "run-a"
    assert _manifest_run_id(_capsule(tmp_path, expanding=True, name="run-b")) is None


# ── incomplete-capsule check ─────────────────────────────────────────────────


@pytest.mark.parametrize("expanding", [True, False])
def test_incomplete_marker_is_not_read_from_an_expanding_manifest(
    tmp_path: Path, expanding: bool
) -> None:
    from novafabric._capsule_incomplete import manifest_marks_incomplete

    capsule = _capsule(tmp_path, expanding=False)
    (capsule / "capsule.yaml").write_text(
        MANIFEST + "metadata:\n  capture_incomplete: killed\n" + (EXPANDING if expanding else "")
    )
    assert manifest_marks_incomplete(capsule) is not expanding


# ── capture-time masking and PII, and reading a protected file back ───────────

ENV_LOCK = "host:\n  os: linux\n"


def _env_capsule(root: Path, *, expanding: bool, name: str = "run-a") -> Path:
    capsule = _capsule(root, expanding=False, name=name)
    (capsule / "env.lock").write_text(ENV_LOCK + (EXPANDING if expanding else ""))
    return capsule


def test_masking_refuses_the_environment_file(tmp_path: Path) -> None:
    from novafabric.masking._pipeline import MaskingPipeline

    def mask(capsule: Path) -> None:
        MaskingPipeline([])._mask_yaml(capsule, "env.lock", "environment", "run-a", [], [])

    with pytest.raises(_bounded_yaml.YamlLimitError, match=REFUSED):
        mask(_env_capsule(tmp_path, expanding=True))
    mask(_env_capsule(tmp_path, expanding=False, name="run-b"))


def test_pii_stage_refuses_the_environment_file(tmp_path: Path) -> None:
    from novafabric.pii.capture_stage import SubjectEnvelopeStage

    def protect(capsule: Path) -> None:
        stage = SubjectEnvelopeStage("subject-1", pepper=b"p" * 32)
        stage._file(capsule, "env.lock", "run-a", [], mask_only=False)

    with pytest.raises(_bounded_yaml.YamlLimitError, match=REFUSED):
        protect(_env_capsule(tmp_path, expanding=True))
    protect(_env_capsule(tmp_path, expanding=False, name="run-b"))


def test_pii_file_reader_refuses_the_environment_file(tmp_path: Path) -> None:
    from novafabric.pii.envelope import read_capsule_file

    def read(capsule: Path) -> object:
        return read_capsule_file(capsule, "env.lock", keyring=None, run_id="run-a")

    with pytest.raises(_bounded_yaml.YamlLimitError, match=REFUSED):
        read(_env_capsule(tmp_path, expanding=True))
    assert read(_env_capsule(tmp_path, expanding=False, name="run-b")) == {"host": {"os": "linux"}}


# ── retention sweep, server store, content index ─────────────────────────────


def test_retention_sweep_refuses_the_manifest(tmp_path: Path) -> None:
    from novafabric.retention.sweep import _read_manifest

    with pytest.raises(_bounded_yaml.YamlLimitError, match=REFUSED):
        _read_manifest(_capsule(tmp_path, expanding=True) / "capsule.yaml")
    control = _capsule(tmp_path, expanding=False, name="run-b") / "capsule.yaml"
    assert _read_manifest(control)["run_id"] == "run-a"


def test_server_store_scan_skips_the_expanding_manifest(tmp_path: Path) -> None:
    from novafabric.server.capsule_store import FilesystemCapsuleStore

    _capsule(tmp_path, expanding=True)
    control = _capsule(tmp_path, expanding=False, name="run-b")
    (control / "capsule.yaml").write_text("run_id: run-b\n")
    assert list(FilesystemCapsuleStore(tmp_path).scan_manifests()) == [{"run_id": "run-b"}]


@pytest.mark.parametrize("expanding", [True, False])
def test_content_index_counts_the_expanding_manifest_unusable(
    tmp_path: Path, expanding: bool
) -> None:
    from novafabric.query.content_index import _Left, _manifest_docs

    path = _capsule(tmp_path, expanding=expanding) / "capsule.yaml"
    left = _Left()
    docs = _manifest_docs(path, "run-a", "capsule", left)
    assert left.unusable == int(expanding)
    if expanding:
        assert docs == []


# ── exports, spans, diff grouping, diagnosis ─────────────────────────────────


@pytest.mark.parametrize("expanding", [True, False])
def test_k8s_binding_takes_no_run_id_from_an_expanding_manifest(
    tmp_path: Path, expanding: bool
) -> None:
    from novafabric.evidence.k8s_tool_binding import _run_id

    assert _run_id(_capsule(tmp_path, expanding=expanding)) == (None if expanding else "run-a")


@pytest.mark.parametrize("expanding", [True, False])
def test_genai_spans_take_no_run_id_from_an_expanding_manifest(
    tmp_path: Path, expanding: bool
) -> None:
    from novafabric.otel.genai_emitter import _hex, emit_spans

    spans = emit_spans(_capsule(tmp_path, expanding=expanding, name="dir-a"))
    assert spans[0]["traceId"] == _hex("dir-a" if expanding else "run-a", 32)


@pytest.mark.parametrize("expanding", [True, False])
def test_diff_grouping_reads_no_variant_from_an_expanding_manifest(
    tmp_path: Path, expanding: bool
) -> None:
    from novafabric.cli.diff import _variant_group

    capsule = _capsule(tmp_path, expanding=False)
    (capsule / "capsule.yaml").write_text(
        MANIFEST
        + "variant:\n  experiment_id: exp\n  variant_id: v1\n"
        + (EXPANDING if expanding else "")
    )
    assert _variant_group(capsule) == ("(no variant)" if expanding else "exp/v1")


def test_iso42001_period_listing_refuses_the_manifest(tmp_path: Path) -> None:
    from datetime import datetime, timezone

    from novafabric.compliance.export.examiner import ISO42001Exporter

    def listing(root: Path, *, expanding: bool) -> int:
        capsule = _capsule(root, expanding=False)
        (capsule / "capsule.yaml").write_text(
            MANIFEST
            + "created_at: '2026-07-01T00:00:00Z'\n"
            + (EXPANDING if expanding else "")
        )
        exporter = ISO42001Exporter(
            root,
            datetime(2026, 1, 1, tzinfo=timezone.utc),
            datetime(2026, 12, 31, tzinfo=timezone.utc),
        )
        found, omitted = exporter._scan_period()
        if expanding:
            assert [o["reason"] for o in omitted] == ["capsule.yaml cannot be read as YAML"]
        return len(found)

    # Refused by the reader and named as left out, never expanded.
    assert listing(tmp_path / "big", expanding=True) == 0
    assert listing(tmp_path / "ok", expanding=False) == 1


def test_hypothesis_check_refuses_the_manifest(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from novafabric.diagnose.verify import verify_hypothesis

    # Only these two fields are read before the manifest is.
    attribution: Any = SimpleNamespace(status="failed", responsible=SimpleNamespace())
    with pytest.raises(_bounded_yaml.YamlLimitError, match=REFUSED):
        verify_hypothesis(_capsule(tmp_path, expanding=True), attribution, tmp_path / "replays")


def test_root_cause_search_refuses_the_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from novafabric.diagnose import verify

    # The candidate listing reads the manifest first (covered elsewhere); stand
    # in for it so the search's own read is the one under test.
    causal = SimpleNamespace(
        status="failed", skipped_malformed_lines={}, root_candidates=[object()], run_id="run-a"
    )
    monkeypatch.setattr(verify, "causal_root_candidates", lambda _: causal)
    with pytest.raises(_bounded_yaml.YamlLimitError, match=REFUSED):
        verify.search_root_cause(_capsule(tmp_path, expanding=True), tmp_path / "replays")


# ── dashboard ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("expanding", [True, False])
def test_replay_workspace_lists_no_calls_from_an_expanding_manifest(
    tmp_path: Path, expanding: bool
) -> None:
    pytest.importorskip("fastapi")
    from novafabric.serve.routers.replay_workspace import _calls

    capsule = _capsule(tmp_path, expanding=False)
    (capsule / "capsule.yaml").write_text(
        MANIFEST + "replay_mode: mocked\n" + (EXPANDING if expanding else "")
    )
    _, state, _, error = _calls(capsule)
    assert state == ("invalid" if expanding else "present")
    assert (REFUSED in (error or "")) is expanding


def _dashboard(store: Path, tmp_path: Path, *, topology_enabled: bool = False) -> Any:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    return TestClient(
        create_app(
            capsule_dir=store,
            token="t",
            db_path=tmp_path / "r.db",
            topology_enabled=topology_enabled,
        ),
        base_url="http://127.0.0.1",
        headers={"Authorization": "Bearer t"},
        raise_server_exceptions=False,
    )


def test_dashboard_validate_reports_the_expanding_environment_file(tmp_path: Path) -> None:
    store = tmp_path / "runs"
    _env_capsule(store, expanding=True)
    response = _dashboard(store, tmp_path).post("/api/runs/run-a/validate")
    assert response.status_code == 200, response.text
    assert any(
        error.startswith("env.lock:") and REFUSED in error for error in response.json()["errors"]
    ), response.text


def test_dashboard_classify_refuses_the_manifest(tmp_path: Path) -> None:
    store = tmp_path / "runs"
    _capsule(store, expanding=True)
    response = _dashboard(store, tmp_path).get(
        "/api/governance/classify", params={"run_id": "run-a"}
    )
    assert response.status_code == 422, response.text
    assert REFUSED in response.text


def test_topology_seed_takes_no_status_from_an_expanding_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("fastapi")
    from novafabric.serve.topology.topology_extractor import TopologyExtractor

    seen: dict[str, str] = {}
    add_agent = TopologyExtractor.add_agent

    def record(self: TopologyExtractor, agent_id: str, **kwargs: str) -> None:
        seen[agent_id] = kwargs["status"]
        add_agent(self, agent_id, **kwargs)

    monkeypatch.setattr(TopologyExtractor, "add_agent", record)
    store = tmp_path / "runs"
    for name, expanding in (("run-a", True), ("run-b", False)):
        capsule = _capsule(store, expanding=False, name=name)
        (capsule / "capsule.yaml").write_text(
            MANIFEST + "exit_code: 0\n" + (EXPANDING if expanding else "")
        )
    client = _dashboard(store, tmp_path, topology_enabled=True)
    response = client.post("/api/topology/seed")
    assert response.status_code == 200, response.text
    assert seen == {"run:run-a": "idle", "run:run-b": "success"}
