"""Each reader of a capsule's YAML files refuses a document over the loader's limits.

The limit is lowered so that a small document exceeds it.
"""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()
REFUSED = "YAML document refused"

EXTRA = (
    "x0: &x0 [v, v, v, v, v, v, v, v, v, v]\n"
    + "".join(
        f"x{n}: &x{n} [{', '.join([f'*x{n - 1}'] * 10)}]\n" for n in range(1, 4)
    )
)
MANIFEST = (
    "schema_version: 0.1.0\nrun_id: run-a\nstatus: success\n"
    "created_at: '2026-07-01T00:00:00Z'\ncommand: [python]\n"
)
ENV_LOCK = "python:\n  version: '3.12.3'\nhost:\n  os: linux\n  arch: x86_64\n"


@pytest.fixture(autouse=True)
def small_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    try:
        from novafabric import _bounded_yaml
    except ImportError:  # pragma: no cover - lets the readers be tested without it
        return
    monkeypatch.setattr(_bounded_yaml, "MAX_ALIAS_EXPANSION", 500)


def _capsule(
    root: Path, run_id: str = "run-a", *, refused: tuple[str, ...] = ("capsule.yaml",)
) -> Path:
    """A minimal capsule in which the files named by *refused* are over the limit."""
    d = root / run_id
    (d / "outputs").mkdir(parents=True)
    files = {
        "capsule.yaml": MANIFEST.replace("run-a", run_id),
        "env.lock": ENV_LOCK,
        "replay.yaml": "schema_version: 0.1.0\n",
    }
    for name, text in files.items():
        (d / name).write_text(text + (EXTRA if name in refused else ""))
    for name in ("model-calls.jsonl", "tool-calls.jsonl", "trace.jsonl", "assets.jsonl"):
        (d / name).write_text("")
    (d / "redaction-proof.json").write_text(
        '{"proof_id": "p", "chain_hash": "c", "findings_count": {"total": 0},'
        ' "scanner": {"name": "s"}}'
    )
    return d


def _said(call: Callable[[], Any], capsys: pytest.CaptureFixture[str]) -> str:
    """What *call* reported: its exception chain and anything it printed."""
    parts: list[str] = []
    try:
        result = call()
    except BaseException as exc:  # noqa: BLE001 - typer.Exit is one of them
        seen: BaseException | None = exc
        while seen is not None:
            parts.append(f"{type(seen).__name__}: {seen}")
            seen = seen.__cause__ or seen.__context__
    else:
        parts.append(f"accepted: {str(result)[:200]}")
    out = capsys.readouterr()
    return " ".join([*parts, out.out, out.err])


def _build_bundle(capsule: Path) -> Path:
    from novafabric.evidence.bundle import EvidenceBundleBuilder
    from novafabric.evidence.signing import LocalSigner, generate_keypair

    private, _ = generate_keypair(capsule.parent / "keys")
    return EvidenceBundleBuilder(capsule, LocalSigner(private), capsule.parent / "b.zip").build()


# ── functions that read one capsule ──────────────────────────────────────────


def _readers() -> dict[str, tuple[str, Callable[[Path], Any]]]:
    """name -> (file over the limit, call)."""
    from novafabric import _capsule_manifest, viewer
    from novafabric.capsule_migration._converter import CapsuleMigrator
    from novafabric.cli import (
        capture_ui,
        embodied,
        frontier_safety,
        hitl,
        insurance,
        insurance_insurability,
        migrate_format,
        model,
        preservation,
        provenance,
        redact,
        science,
        settlement,
        trust_path,
        validate,
    )
    from novafabric.compliance import system_card
    from novafabric.compliance.export import (
        aibom,
        annex_iv,
        euaiact_art12,
        examiner,
        gdpr_ropa,
        hipaa_safe_harbor,
        nis2,
        nist_rmf,
        prov_json,
        ro_crate,
    )
    from novafabric.compliance.export import provenance as export_provenance
    from novafabric.compliance.export.finance import adverse_action_collect, cat_collect
    from novafabric.diagnose import attribution
    from novafabric.diff._engine import DiffEngine
    from novafabric.energy import _attribution as energy
    from novafabric.eval import annotation_store
    from novafabric.evidence import (
        c2pa_exporter,
        completeness,
        measured_outcome,
        replay_attestation,
    )
    from novafabric.export_blob import service as export_service
    from novafabric.kg import capsule_ingest
    from novafabric.kg.spkg import provo_mapping
    from novafabric.lineage import _openlineage, _writer
    from novafabric.replay import _engine
    from novafabric.science import fair_rocrate
    from novafabric.serve import capsule_loader
    from novafabric.session import manifest as session_manifest

    m, e, r = "capsule.yaml", "env.lock", "replay.yaml"

    def method(cls: type, name: str) -> Callable[[Path], Any]:
        return lambda d: getattr(cls, name)(object.__new__(cls), d)

    return {
        "read_capsule_manifest": (m, _capsule_manifest.read_capsule_manifest),
        "serve-loader": (m, capsule_loader.load_capsule_manifest),
        "diff-manifest": (m, lambda d: DiffEngine().compare(d, d)),
        "diff-env-lock": (e, lambda d: DiffEngine().compare(d, d)),
        "replay-manifest": (m, _engine._load_capsule),
        "replay-env-lock": (e, _engine._load_env_lock),
        "replay-policy": (r, _engine._load_replay_policy),
        "aibom": (m, method(aibom.AIBOMExporter, "_load_manifest")),
        "annex-iv": (m, method(annex_iv.AnnexIVExporter, "_load_manifest")),
        "art12": (m, lambda d: euaiact_art12.build_art12_report(d, deployment_id="d")),
        "examiner": (m, examiner._load_manifest),
        "examiner-directory": (
            m,
            lambda d: examiner.BagItExporter("another-run", d)._refuse_another_directory(
                (d / "capsule.yaml").read_bytes(), None
            ),
        ),
        "adverse-action": (m, adverse_action_collect._load_manifest),
        "cat": (m, cat_collect._load_manifest),
        "gdpr": (m, method(gdpr_ropa.GDPRRoPAExporter, "_load_manifest")),
        "hipaa": (m, method(hipaa_safe_harbor.HIPAASafeHarborExporter, "_load_manifest")),
        "nis2": (m, method(nis2.NIS2Exporter, "_load_manifest")),
        "nist-rmf": (m, method(nist_rmf.NISTAIRMFReporter, "_load_manifest")),
        "prov-json": (m, lambda d: prov_json._seed_from_manifest({}, d, {}, {})),
        "export-provenance": (
            m,
            lambda d: export_provenance.build_capsule_ref(d, "2026-07-01T00:00:00Z"),
        ),
        "ro-crate": (m, lambda d: ro_crate.export_ro_crate(d, d.parent / "c.zip")),
        "system-card": (m, method(system_card.SystemCardGenerator, "_load_manifest")),
        "c2pa": (m, c2pa_exporter._load_capsule_manifest),
        "completeness": (m, completeness._read_manifest),
        "replay-attestation": (e, replay_attestation.pinned_block_from_capsule),
        "evidence-bundle": (
            m,
            _build_bundle,
        ),
        "measured-outcome": (m, lambda d: measured_outcome._manifest(d, "baseline")),
        "openlineage": (m, _openlineage.build_events_from_capsule),
        "lineage-writer": (m, lambda d: _writer.LineageWriter(d, "run-a").infer()),
        "kg-provo": (m, provo_mapping.capsule_manifest_to_provo),
        "kg-identity": (m, capsule_ingest.capsule_identity),
        "attribution": (m, attribution._load_manifest),
        "energy": (m, energy._read_run_id),
        "fair-rocrate": (m, fair_rocrate._read_manifest),
        "viewer": (m, viewer.view._load_manifest),
        "session-add": (
            m,
            lambda d: session_manifest.add_member(
                session_manifest.new_session(), d
            ),
        ),
        "export-blob-selection": (m, export_service._capsule_created_at),
        "annotation-facts": (m, annotation_store._capsule_facts),
        "cli-capture-ui": (m, capture_ui._capsule_manifest),
        "cli-embodied": (m, lambda d: embodied._load_manifest(str(d))),
        "cli-frontier-safety": (m, lambda d: frontier_safety._load_facet(str(d))),
        "cli-hitl": (m, lambda d: hitl.read_manifest(str(d))),
        "cli-insurance": (m, insurance._read_manifest),
        "cli-insurability": (m, insurance_insurability._read_manifest),
        "cli-migrate-format": (m, lambda d: migrate_format._load_from_capsule(str(d))),
        "cli-model": (m, lambda d: model._load_manifest(str(d))),
        "cli-preservation": (m, lambda d: preservation._load_facet(str(d), None)),
        "cli-provenance": (m, provenance._read_manifest),
        "cli-redact": (m, redact._run_id_for_capsule),
        "cli-science": (m, science._read_manifest),
        "cli-settlement": (m, lambda d: settlement._load_block(str(d), None)),
        "cli-trust-path": (m, lambda d: trust_path._read_manifest(str(d))),
        "cli-validate": (m, validate._validate_capsule),
        "capsule-migration": (m, lambda d: CapsuleMigrator().migrate(d, d.parent / "out")),
    }


@pytest.mark.parametrize("name", sorted(_readers()))
def test_reader_refuses(name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    target, call = _readers()[name]
    capsule = _capsule(tmp_path, refused=(target,))
    assert REFUSED in _said(lambda: call(capsule), capsys)


# ── readers that report the refusal in their own result ──────────────────────


def test_art12_log_lists_the_run_with_a_manifest_error(tmp_path: Path) -> None:
    from novafabric.compliance.euaiact import EuAiActExporter

    _capsule(tmp_path)
    (record,) = EuAiActExporter(tmp_path).export()
    assert record["run_id"] == "run-a"
    assert "manifest_error" in record


def test_policy_environment_reads_as_unrecorded(tmp_path: Path) -> None:
    from novafabric.policy import deployment_environment_from_capsule

    capsule = _capsule(tmp_path)
    with (capsule / "capsule.yaml").open("a") as manifest:
        manifest.write("deployment_environment: production\n")
    assert deployment_environment_from_capsule(capsule) is None


def test_smoke_eval_does_not_pass(tmp_path: Path) -> None:
    from novafabric.evals.suites.smoke import SmokeAdapter

    result = SmokeAdapter().run(_capsule(tmp_path), {})
    assert not result.passed


def test_verify_does_not_accept_a_sealed_capsule(tmp_path: Path) -> None:
    from _seal_capsule import seal_in_place

    capsule = _capsule(tmp_path, refused=())
    seal_in_place(capsule, tmp_path / "keys")
    sealed = runner.invoke(app, ["verify", str(capsule), "--json"])
    assert json.loads(sealed.stdout)["valid"] is True, sealed.output

    with (capsule / "capsule.yaml").open("a") as manifest:
        manifest.write(EXTRA)
    result = runner.invoke(app, ["verify", str(capsule), "--json"])
    assert result.exit_code != 0
    assert json.loads(result.stdout)["valid"] is False
    assert REFUSED in result.stdout


# ── command line ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("command", "target"),
    [
        (["diff", "{c}", "{c}"], "capsule.yaml"),
        (["diff", "{c}", "{c}"], "env.lock"),
        (["replay", "{c}"], "capsule.yaml"),
        (["replay", "{c}", "--mode", "mocked"], "env.lock"),
        (["replay", "{c}"], "replay.yaml"),
        (["validate", "{c}"], "capsule.yaml"),
        (["export-evidence", "{c}", "--output", "{c}.zip"], "capsule.yaml"),
        (["lineage", "emit-openlineage", "{c}"], "capsule.yaml"),
    ],
    ids=lambda v: " ".join(v[:2]) if isinstance(v, list) else v,
)
def test_command_fails_without_a_traceback(
    command: list[str], target: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    capsule = _capsule(tmp_path, refused=(target,))
    args = [part.replace("{c}", str(capsule)) for part in command]
    if command[0] == "export-evidence":
        from novafabric.evidence.signing import generate_keypair

        args += ["--key", str(generate_keypair(tmp_path / "keys")[0])]
    result = runner.invoke(app, args)
    assert result.exit_code != 0, result.output
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    assert REFUSED in " ".join(result.output.split())


# ── ingest and HTTP ──────────────────────────────────────────────────────────


def test_server_upload_is_rejected(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.server import deps
    from novafabric.server.app import create_app
    from novafabric.server.config import ServerConfig

    store = tmp_path / "runs"
    store.mkdir()
    config = ServerConfig.model_validate(
        {"db_path": str(tmp_path / "s.db"), "insecure_no_auth": True}
    )
    server = create_app(config)
    server.dependency_overrides[deps.get_capsule_dir] = lambda: store
    client = TestClient(server, raise_server_exceptions=False)
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("capsule.yaml", MANIFEST + EXTRA)

    response = client.post(
        "/v0/capsules",
        files={"capsule": ("c.zip", archive.getvalue(), "application/zip")},
    )
    assert response.status_code == 400, response.text
    assert REFUSED in response.text
    assert not (store / "run-a").exists()

    # one already in the store is answered with an error, and the list still loads
    _capsule(store)
    _capsule(store, "run-b", refused=())
    detail = client.get("/v0/capsules/run-a")
    assert detail.status_code == 422, detail.text
    assert REFUSED in detail.text
    listing = client.get("/v0/capsules")
    assert listing.status_code == 200
    assert "run-b" in listing.text


def test_dashboard_routes(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    store = tmp_path / "runs"
    _capsule(store)
    _capsule(store, "run-b", refused=())
    client = TestClient(
        create_app(capsule_dir=store, token="t", db_path=tmp_path / "r.db"),
        base_url="http://127.0.0.1",
        raise_server_exceptions=False,
    )
    auth = {"Authorization": "Bearer t"}

    detail = client.get("/api/runs/run-a", headers=auth)
    assert detail.status_code == 422, detail.text
    assert REFUSED in detail.text
    listing = client.get("/api/runs", headers=auth)
    assert listing.status_code == 200, listing.text
    assert "run-b" in listing.text


def test_batch_import_records_the_refusal_in_its_receipt(tmp_path: Path) -> None:
    from import_blob.helpers import export_capsules, make_capsule

    from novafabric.evidence.signing import LocalSigner, generate_keypair
    from novafabric.import_blob.service import EXIT_OK, import_batch

    source = tmp_path / "source"
    source.mkdir()
    private, public = generate_keypair(tmp_path / "keys")
    bad = make_capsule(source, "run-a", content="A")
    good = make_capsule(source, "run-b", content="B")
    with (bad / "capsule.yaml").open("a") as manifest:
        manifest.write(EXTRA)
    export = export_capsules([bad, good], tmp_path / "export", LocalSigner(private))
    store = tmp_path / "store"

    outcome = import_batch(
        export,
        capsule_root=store,
        public_key_pem=public.read_bytes(),
        receipts_dir=tmp_path / "receipts",
        audit_log_path=tmp_path / "audit.log",
        db_path=tmp_path / "r.db",
    )

    # The member's bytes match the export manifest, so it is imported as it is.
    assert outcome.exit_code == EXIT_OK
    details = {r.capsule_id: r.detail for r in outcome.receipt.members}
    assert REFUSED in (details["run-a"] or "")
    assert details["run-b"] is None


@pytest.mark.parametrize("digests", ["", "evidence_digests:\n  trace.jsonl: {}\n"])
def test_unsealing_refuses_a_manifest_over_the_limit(tmp_path: Path, digests: str) -> None:
    from novafabric.capsule._unseal import UnsealError, _cut_digests

    capsule = _capsule(tmp_path)
    with (capsule / "capsule.yaml").open("a") as handle:
        handle.write(digests)
    before = (capsule / "capsule.yaml").read_bytes()

    with pytest.raises(UnsealError, match="YAML document refused"):
        _cut_digests(capsule)

    assert (capsule / "capsule.yaml").read_bytes() == before


@pytest.mark.parametrize("name", ["capsule.yaml", "env.lock"])
def test_a_diff_with_read_limits_keeps_both_refusals(tmp_path: Path, name: str) -> None:
    from novafabric.diff._engine import (
        CapsuleFileError,
        ComparisonTooLargeError,
        DiffEngine,
        ReadLimits,
    )

    capsule = _capsule(tmp_path, refused=(name,))

    with pytest.raises(CapsuleFileError, match="YAML document refused"):
        DiffEngine().compare(capsule, capsule, limits=ReadLimits(max_values=1_000_000))
    with pytest.raises(ComparisonTooLargeError) as too_large:
        DiffEngine().compare(capsule, capsule, limits=ReadLimits(max_manifest_bytes=10))
    assert too_large.value.measure == "manifest_bytes"
