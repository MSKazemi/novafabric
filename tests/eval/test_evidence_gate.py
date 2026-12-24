"""The report-only evidence gate never turns missing or altered evidence into a pass."""

from __future__ import annotations

import datetime
import json
from pathlib import Path

import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ec import SECP256R1, generate_private_key
from cryptography.x509.oid import NameOID
from typer.testing import CliRunner

from novafabric.capture.finalize import evidence_digests
from novafabric.cli.main import app
from novafabric.eval.evidence_gate import GateVerdict, evaluate_evidence_gate
from novafabric.eval.experiment import (
    DatasetRef,
    Experiment,
    ExperimentTarget,
    ItemRun,
    TargetKind,
    finalize_experiment,
    save_experiment,
)
from novafabric.eval.scores import (
    SCORES_FILENAME,
    Score,
    ScoreSource,
    ScoreValueType,
    append_score,
)
from novafabric.trust.novaseal import KeyConfig, NovaSeal

_DIGEST = "sha256:" + "7" * 64
_DATASET = DatasetRef(
    name="ds", version="1", dataset_hash="sha256:" + "a" * 64, split_hash="sha256:" + "b" * 64
)


def _key(tmp_path: Path) -> KeyConfig:
    key = generate_private_key(SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "gate-test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    key_path, cert_path = tmp_path / "k.pem", tmp_path / "c.pem"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return KeyConfig(profile="local", key_path=str(key_path), cert_path=str(cert_path))


def _seal(capsule: Path, config: KeyConfig, db: Path) -> None:
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    manifest["evidence_digests"] = evidence_digests(capsule)
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    bundle = NovaSeal(config=config, tsa_url="", db_path=str(db)).seal(manifest)
    seal_dir = capsule / ".seal"
    seal_dir.mkdir()
    (seal_dir / "manifest.dsse").write_bytes(bundle.dsse_envelope)
    (seal_dir / "manifest.dsse.tsr").write_bytes(bundle.tsr)
    (seal_dir / "log-entry.json").write_text(json.dumps(bundle.log_entry))


def _experiment(tmp_path: Path, tag: str, values: list[bool], *, seal: bool = True) -> Path:
    config = _key(tmp_path)
    runs = []
    for index, value in enumerate(values):
        capsule = tmp_path / tag / f"i{index}"
        capsule.mkdir(parents=True)
        (capsule / "capsule.yaml").write_text(f"run_id: {tag}-{index}\nstatus: success\n")
        score = Score(
            subject=_DIGEST,
            name="exact_match",
            value=value,
            value_type=ScoreValueType.BOOLEAN,
            source=ScoreSource.CODE,
            evaluator_id="ev",
            eval_card_digest=_DIGEST,
        )
        append_score(capsule / SCORES_FILENAME, score)
        if seal:
            _seal(capsule, config, tmp_path / "merkle.db")
        runs.append(
            ItemRun(item_id=f"i{index}", capsule_ref=str(capsule), score_ids=[score.score_id])
        )
    experiment = finalize_experiment(
        Experiment(
            dataset_ref=_DATASET,
            target=ExperimentTarget(kind=TargetKind.AGENT, ref=f"agent@{tag}"),
            runs=runs,
            aggregate=[],
            status="running",
        )
    )
    return save_experiment(experiment, tmp_path / "experiments")


def _gate(baseline: Path | str, candidate: Path | str, **kwargs: object) -> tuple[str, set[str]]:
    report = evaluate_evidence_gate(
        str(baseline),
        str(candidate),
        metric="exact_match",
        direction=str(kwargs.pop("direction", "higher-better")),
        **kwargs,  # type: ignore[arg-type]
    )
    assert report.mode == "report-only" and report.enforced is False
    return report.verdict.value, {f.code for f in report.findings}


def test_sealed_unchanged_runs_are_a_pass_candidate(tmp_path: Path) -> None:
    base = _experiment(tmp_path, "base", [True] * 30)
    cand = _experiment(tmp_path, "cand", [True] * 30)
    assert _gate(base, cand) == (GateVerdict.PASS_CANDIDATE.value, set())


def test_a_tampered_capsule_fails(tmp_path: Path) -> None:
    base = _experiment(tmp_path, "base", [True] * 30)
    cand = _experiment(tmp_path, "cand", [True] * 30)
    log = tmp_path / "cand" / "i0" / SCORES_FILENAME
    log.write_text(log.read_text().replace('"ev"', '"xx"'))
    verdict, codes = _gate(base, cand)
    assert verdict == "FAIL"
    assert "capsule_tampered" in codes


def test_a_significant_regression_fails(tmp_path: Path) -> None:
    base = _experiment(tmp_path, "base", [True] * 30)
    cand = _experiment(tmp_path, "cand", [False] * 30)
    assert _gate(base, cand) == ("FAIL", {"regression"})


def test_missing_or_unchecked_evidence_is_unknown(tmp_path: Path) -> None:
    base = _experiment(tmp_path, "base", [True] * 30)
    cand = _experiment(tmp_path, "cand", [True] * 30)
    few = _experiment(tmp_path, "few", [True] * 3)
    bare = _experiment(tmp_path, "bare", [True] * 30, seal=False)
    assert _gate(tmp_path / "nope.json", cand)[0] == "UNKNOWN"
    assert _gate(base, base) == ("UNKNOWN", {"no_baseline"})
    assert _gate(few, _experiment(tmp_path, "few2", [True] * 3)) == ("UNKNOWN", {"inconclusive"})
    assert _gate(base, bare) == ("UNKNOWN", {"seal_missing"})
    assert _gate(base, cand, direction="lower-better") == ("UNKNOWN", {"direction_unsupported"})


def test_late_failures_are_weighed(tmp_path: Path) -> None:
    base = _experiment(tmp_path, "base", [True] * 40)
    cand = _experiment(tmp_path, "cand", [True] * 30 + [False] * 10)
    assert _gate(base, cand) == ("FAIL", {"regression"})


def test_accept_h0_below_p0_is_not_a_pass(tmp_path: Path) -> None:
    base = _experiment(tmp_path, "base", [True] * 100)
    cand = _experiment(tmp_path, "cand", [True] * 86 + [False] * 14)
    assert _gate(base, cand) == ("UNKNOWN", {"below_threshold"})


def test_cli_says_report_only_and_exits_zero_on_fail(tmp_path: Path) -> None:
    base = _experiment(tmp_path, "base", [True] * 30)
    cand = _experiment(tmp_path, "cand", [False] * 30)
    args = ["eval", "evidence-gate", str(base), str(cand), "--metric", "exact_match"]
    result = CliRunner().invoke(app, [*args, "--direction", "higher-better"])
    assert result.exit_code == 0, result.output
    assert "REPORT ONLY (nothing is blocked): FAIL" in result.output


def test_items_scored_on_both_sides_raise_no_unpaired_finding(tmp_path: Path) -> None:
    base = _experiment(tmp_path, "base", [True] * 30)
    cand = _experiment(tmp_path, "cand", [True] * 30)
    assert "item_unpaired" not in _gate(base, cand)[1]


def test_an_item_only_one_side_scored_is_not_a_pass(tmp_path: Path) -> None:
    # The candidate fails ten items the baseline never ran.
    base = _experiment(tmp_path, "base", [True] * 30)
    cand = _experiment(tmp_path, "cand", [True] * 30 + [False] * 10)
    assert _gate(base, cand) == ("UNKNOWN", {"items_differ", "item_unpaired"})
