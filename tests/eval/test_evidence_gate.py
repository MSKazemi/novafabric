"""The report-only evidence gate never turns missing or altered evidence into a pass."""

from __future__ import annotations

import contextlib
import datetime
import gc
import json
import shutil
import socket
import sqlite3
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ec import SECP256R1, generate_private_key
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID
from typer.testing import CliRunner

from novafabric.capture._ulid import new_ulid
from novafabric.capture.finalize import evidence_digests
from novafabric.cli.main import app
from novafabric.eval.card import Calibration, EvalCard, JudgeModel, sign_card
from novafabric.eval.evidence_gate import GateVerdict, evaluate_evidence_gate
from novafabric.eval.experiment import (
    DatasetRef,
    Experiment,
    ExperimentTarget,
    ItemRun,
    TargetKind,
    finalize_experiment,
    load_experiment,
    save_experiment,
)
from novafabric.eval.inspect_interop import import_inspect_data
from novafabric.eval.registry import register_card
from novafabric.eval.score_store import score_store, stored_score_keys
from novafabric.eval.scores import (
    SCORES_FILENAME,
    Score,
    ScoreSource,
    ScoreValueType,
    append_score,
    read_scores,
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
    # Closed here: a dropped log stays open until the cycle collector runs, and its last
    # connection to close then rewrites the log and removes its -wal and -shm.
    with NovaSeal(config=config, tsa_url="", db_path=str(db)) as sealer:
        bundle = sealer.seal(manifest)
    seal_dir = capsule / ".seal"
    seal_dir.mkdir()
    (seal_dir / "manifest.dsse").write_bytes(bundle.dsse_envelope)
    (seal_dir / "manifest.dsse.tsr").write_bytes(bundle.tsr)
    (seal_dir / "log-entry.json").write_text(json.dumps(bundle.log_entry))


def _experiment(
    tmp_path: Path,
    tag: str,
    values: list[bool],
    *,
    seal: bool = True,
    source: ScoreSource = ScoreSource.CODE,
    card: str = _DIGEST,
    second: str | None = None,
) -> Path:
    """One capsule and score per value. *second* names a true score sealed after it."""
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
            source=source,
            evaluator_id="ev",
            eval_card_digest=card,
        )
        ids = [score.score_id]
        append_score(capsule / SCORES_FILENAME, score)
        if second is not None:
            fields = score.model_dump(exclude={"score_id"}) | {"name": second, "value": True}
            ids.append((other := Score(**fields)).score_id)
            append_score(capsule / SCORES_FILENAME, other)
        if seal:
            _seal(capsule, config, tmp_path / "merkle.db")
        runs.append(ItemRun(item_id=f"i{index}", capsule_ref=str(capsule), score_ids=ids))
    return _record(tmp_path, tag, runs)


def _record(tmp_path: Path, tag: str, runs: list[ItemRun]) -> Path:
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


def _register_judge_card() -> str:
    card = EvalCard(
        card_id="judge",
        name="judge",
        version="1.0.0",
        source=ScoreSource.JUDGE,
        judge_model=JudgeModel(name="local/judge", endpoint_ref="env:JUDGE"),
        prompt_version="1",
        rubric="correct or not",
        dataset_version="1",
        calibration=Calibration(human_agreement=0.9, n=50, metric="cohen_kappa"),
    )
    return register_card(sign_card(card, Ed25519PrivateKey.generate(), key_id="k"))


def test_a_judge_without_a_known_calibration_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "registry.db"
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(db))
    base = _experiment(tmp_path, "base", [True] * 30)
    cand = _experiment(tmp_path, "cand", [True] * 30, source=ScoreSource.JUDGE)
    assert _gate(base, cand) == ("UNKNOWN", {"judge_calibration_unknown"})
    assert not db.exists()  # looking for the card creates no registry

    db.write_bytes(b"not a database" * 100)
    assert _gate(base, cand) == ("UNKNOWN", {"judge_calibration_unknown"})


def test_a_judge_with_a_registered_card_can_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "registry.db"
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(db))
    card = _register_judge_card()
    base = _experiment(tmp_path, "base", [True] * 30, source=ScoreSource.JUDGE, card=card)
    cand = _experiment(tmp_path, "cand", [True] * 30, source=ScoreSource.JUDGE, card=card)
    assert _gate(base, cand) == ("PASS_CANDIDATE", set())

    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE eval_cards SET card_json = replace(card_json, '0.9', '1.0')")
    assert _gate(base, cand) == ("UNKNOWN", {"judge_calibration_unknown"})


def test_no_observations_are_not_a_success(tmp_path: Path) -> None:
    empty = _experiment(tmp_path, "empty", [])
    none = _experiment(tmp_path, "none", [])
    assert _gate(empty, none) == ("UNKNOWN", {"evaluation_error"})


@pytest.mark.parametrize("live_log", [False, True], ids=["idle-log", "log-in-use"])
def test_the_report_writes_nothing_and_opens_no_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, live_log: bool
) -> None:
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(tmp_path / "registry.db"))
    card = _register_judge_card()
    base = _experiment(tmp_path, "base", [True] * 30, source=ScoreSource.JUDGE, card=card)
    cand = _experiment(tmp_path, "cand", [True] * 30, source=ScoreSource.JUDGE, card=card)

    def files() -> dict[str, bytes]:
        return {str(p): p.read_bytes() for p in sorted(tmp_path.rglob("*")) if p.is_file()}

    attempts: list[str] = []

    def refuse(*args: object, **_: object) -> None:
        attempts.append(repr(args))
        raise OSError("not allowed")

    with contextlib.ExitStack() as cleanup:
        if live_log:  # another program has the log open, with a commit still in its -wal
            writer = sqlite3.connect(tmp_path / "merkle.db")
            cleanup.callback(writer.close)
            writer.execute("CREATE TABLE unrelated (x)")
            writer.commit()
        before = files()
        assert (str(tmp_path / "merkle.db-wal") in before) is live_log
        gc.collect()  # a log that the setup left open is closed now, not at some later time
        monkeypatch.setattr(socket.socket, "connect", refuse)
        monkeypatch.setattr(socket, "getaddrinfo", refuse)
        monkeypatch.setattr(subprocess, "Popen", refuse)
        assert _gate(base, cand) == ("PASS_CANDIDATE", set())
        assert attempts == []
        assert files() == before


def test_the_json_report_and_exit_code_for_each_verdict(tmp_path: Path) -> None:
    """The reference report: a consumer reads these keys, and never the exit code."""
    base = _experiment(tmp_path, "base", [True] * 30)
    sides = {
        "PASS_CANDIDATE": (_experiment(tmp_path, "same", [True] * 30), []),
        "FAIL": (
            _experiment(tmp_path, "worse", [False] * 30),
            [
                {
                    "code": "regression",
                    "detail": "significant regression (SPRT accept_h1)",
                    "effect": "fail",
                    "evidence_ref": None,
                }
            ],
        ),
        "UNKNOWN": (
            base,
            [
                {
                    "code": "no_baseline",
                    "detail": "baseline and candidate are the same experiment",
                    "effect": "unknown",
                    "evidence_ref": None,
                }
            ],
        ),
    }
    for verdict, (cand, findings) in sides.items():
        args = ["eval", "evidence-gate", str(base), str(cand), "--metric", "exact_match"]
        result = CliRunner().invoke(app, [*args, "--direction", "higher-better", "--json"])
        assert result.exit_code == 0, result.output
        report = json.loads(result.stdout)
        assert set(report.pop("capsules").values()) == {"valid"}
        assert report.pop("significance")["candidate"]["n"] == 30
        assert datetime.datetime.fromisoformat(report.pop("generated_at")).tzinfo
        assert report == {
            "mode": "report-only",
            "enforced": False,
            "verdict": verdict,
            "metric": "exact_match",
            "direction": "higher-better",
            "thresholds": {"p0": 0.9, "p1": 0.7, "alpha": 0.05, "beta": 0.05},
            "baseline": str(base),
            "candidate": str(cand),
            "findings": findings,
            "imported_scores": 0,
            "imported_capsules": 0,
            "report_version": "0.1.0",
            "experiment_digests": {
                "baseline": load_experiment(str(base)).content_hash,
                "candidate": load_experiment(str(cand)).content_hash,
            },
        }


def test_items_scored_on_both_sides_raise_no_unpaired_finding(tmp_path: Path) -> None:
    base = _experiment(tmp_path, "base", [True] * 30)
    cand = _experiment(tmp_path, "cand", [True] * 30)
    assert "item_unpaired" not in _gate(base, cand)[1]


def test_an_item_only_one_side_scored_is_not_a_pass(tmp_path: Path) -> None:
    # The candidate fails ten items the baseline never ran.
    base = _experiment(tmp_path, "base", [True] * 30)
    cand = _experiment(tmp_path, "cand", [True] * 30 + [False] * 10)
    assert _gate(base, cand) == ("UNKNOWN", {"items_differ", "item_unpaired"})


@pytest.mark.parametrize("second", ["other", "exact_match"])
def test_a_store_record_cannot_stand_in_for_a_sealed_score(tmp_path: Path, second: str) -> None:
    base = _experiment(tmp_path, "base", [True] * 30)
    cand = _experiment(tmp_path, "cand", [False] * 30, second=second)
    ambiguous = ("UNKNOWN", {"score_ambiguous"})
    assert _gate(base, cand) == (
        ambiguous if second == "exact_match" else ("FAIL", {"regression"})
    )
    for index in range(30):
        capsule = tmp_path / "cand" / f"i{index}"
        judged, other = read_scores(capsule / SCORES_FILENAME)
        if second == "other":  # a correction that has the id of another sealed score
            changes = {"score_id": other.score_id, "value": True}
        else:  # the failing one of two sealed scores is withdrawn
            fresh = Score(**other.model_dump(exclude={"score_id"}))
            changes = {"score_id": fresh.score_id, "withdrawn": True}
        record = judged.model_copy(update={**changes, "supersedes": judged.score_id})
        score_store().append(stored_score_keys(capsule)[-1], record)
    assert _gate(base, cand) == ("UNKNOWN", {"score_unsigned"})


@pytest.mark.parametrize("case", ["listed_again", "copied", "taken_from_the_baseline"])
def test_one_score_is_not_the_result_of_two_runs(tmp_path: Path, case: str) -> None:
    base = _experiment(tmp_path, "base", [True] * 30)
    one, *_ = load_experiment(str(_experiment(tmp_path, "one", [True]))).runs
    runs = []
    for index in range(30):
        capsule = one.capsule_ref
        if case == "copied":
            capsule = str(shutil.copytree(capsule, tmp_path / "copies" / str(index)))
        runs.append(one.model_copy(update={"item_id": f"i{index}", "capsule_ref": capsule}))
    if case == "taken_from_the_baseline":
        runs = load_experiment(str(base)).runs
    cand = _record(tmp_path, "cand", runs)
    assert _gate(base, cand) == ("UNKNOWN", {"score_repeated"})


def test_a_capsule_the_caller_cannot_verify_supports_no_pass(tmp_path: Path) -> None:
    base = _experiment(tmp_path, "base", [True] * 30)
    cand = _experiment(tmp_path, "cand", [True] * 30)
    assert _gate(base, cand, verified=lambda _: True) == ("PASS_CANDIDATE", set())
    unknown = ("UNKNOWN", {"capsule_not_verified"})
    for side in ("base", "cand"):
        own = tmp_path / side / "i7"
        assert _gate(base, cand, verified=lambda path, own=own: path != own) == unknown


_ITEMS = 24


def _score(value: bool, **fields: object) -> Score:
    return Score(
        subject=_DIGEST,
        name="exact_match",
        value=value,
        value_type=ScoreValueType.BOOLEAN,
        source=ScoreSource.CODE,
        evaluator_id="ev",
        eval_card_digest=_DIGEST,
        **fields,  # type: ignore[arg-type]
    )


def _runs(
    tmp_path: Path,
    tag: str,
    scores: Callable[[int], list[Score]],
    *,
    listed: int | None = None,
    run_id: Callable[[int], str] = lambda index: f"run-{index}",
    status: str | None = "success",
    origin: dict[str, object] | None = None,
) -> Path:
    """Items whose sealed capsules hold *scores*; an item lists the first *listed* of them."""
    config = _key(tmp_path)
    runs = []
    for index in range(_ITEMS):
        capsule = tmp_path / tag / f"i{index}"
        capsule.mkdir(parents=True)
        manifest = {"run_id": run_id(index)} | ({} if status is None else {"status": status})
        manifest |= origin or {}
        (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
        held = scores(index)
        for score in held:
            append_score(capsule / SCORES_FILENAME, score)
        _seal(capsule, config, tmp_path / "merkle.db")
        ids = [score.score_id for score in held[:listed]]
        runs.append(ItemRun(item_id=f"i{index}", capsule_ref=str(capsule), score_ids=ids))
    return _record(tmp_path, tag, runs)


@pytest.mark.parametrize("values", [(True, False), (False, True), (True, True)])
def test_two_scores_for_one_metric_are_not_a_result(
    tmp_path: Path, values: tuple[bool, bool]
) -> None:
    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    cand = _runs(tmp_path, "cand", lambda _: [_score(value) for value in values])
    assert _gate(base, cand) == ("UNKNOWN", {"score_ambiguous"})


def test_a_corrected_score_is_one_result(tmp_path: Path) -> None:
    def corrected(index: int) -> list[Score]:
        first = _score(False)
        return [first, _score(True, supersedes=first.score_id)]

    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    assert _gate(base, _runs(tmp_path, "cand", corrected, listed=1)) == ("PASS_CANDIDATE", set())


def test_one_capsule_with_many_scores_is_one_result(tmp_path: Path) -> None:
    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    scores = [_score(True) for _ in range(_ITEMS)]
    _runs(tmp_path, "one", lambda index: scores if index == 0 else [])
    capsule = tmp_path / "one" / "i0"
    link = tmp_path / "another-name"
    link.symlink_to(capsule, target_is_directory=True)
    runs = [
        ItemRun(
            item_id=f"i{index}",
            capsule_ref=str(link if index % 2 else capsule),
            score_ids=[score.score_id],
        )
        for index, score in enumerate(scores)
    ]
    cand = _record(tmp_path, "cand", runs)
    assert _gate(base, cand) == ("UNKNOWN", {"score_repeated"})


def test_one_run_scored_again_is_one_result(tmp_path: Path) -> None:
    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    cand = _runs(tmp_path, "cand", lambda _: [_score(True)], run_id=lambda _: "same-run")
    assert _gate(base, cand) == ("UNKNOWN", {"score_repeated"})


@pytest.mark.parametrize("status", ["failure", "partial", "aborted", "failed", "", None])
def test_a_run_that_did_not_succeed_is_reported(tmp_path: Path, status: str | None) -> None:
    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    cand = _runs(tmp_path, "cand", lambda _: [_score(True)], status=status)
    assert _gate(base, cand) == ("UNKNOWN", {"run_not_successful"})


def test_a_contrary_score_the_item_does_not_list_is_reported(tmp_path: Path) -> None:
    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    hidden = _runs(tmp_path, "cand", lambda _: [_score(True), _score(False)], listed=1)
    assert _gate(base, hidden) == ("UNKNOWN", {"score_unlisted"})
    agrees = _runs(tmp_path, "same", lambda _: [_score(True), _score(True)], listed=1)
    assert _gate(base, agrees) == ("PASS_CANDIDATE", set())


def _store_for_each_item(
    tmp_path: Path, tag: str, record_against: Callable[[Score], Score]
) -> None:
    """Put a record in the score store against the second sealed score of every item."""
    for index in range(_ITEMS):
        capsule = tmp_path / tag / f"i{index}"
        _, failed = read_scores(capsule / SCORES_FILENAME)
        score_store().append(stored_score_keys(capsule)[-1], record_against(failed))


@pytest.mark.parametrize("change", ["withdrawn", "corrected"])
def test_a_store_record_cannot_hide_a_sealed_score_the_item_leaves_out(
    tmp_path: Path, change: str
) -> None:
    def against(failed: Score) -> Score:
        if change == "withdrawn":
            return _score(False, supersedes=failed.score_id, withdrawn=True)
        return _score(True, supersedes=failed.score_id)

    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    cand = _runs(tmp_path, "cand", lambda _: [_score(True), _score(False)], listed=1)
    _store_for_each_item(tmp_path, "cand", against)
    assert _gate(base, cand) == ("UNKNOWN", {"score_unsigned"})
    # A caller who says so trusts the store, and then its corrections count.
    assert _gate(base, cand, accept_unsigned_scores=True) == ("PASS_CANDIDATE", set())


@pytest.mark.parametrize("listed", [1, 2])
@pytest.mark.parametrize("place", ["sealed", "store"])
def test_a_score_for_another_metric_supersedes_nothing(
    tmp_path: Path, place: str, listed: int
) -> None:
    def other_metric(failed: Score) -> Score:
        return _score(True, supersedes=failed.score_id).model_copy(update={"name": "other"})

    def scores(_: int) -> list[Score]:
        held = [_score(True), _score(False)]
        return [*held, other_metric(held[1])] if place == "sealed" else held

    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    cand = _runs(tmp_path, "cand", scores, listed=listed)
    if place == "store":
        _store_for_each_item(tmp_path, "cand", other_metric)
    codes = {"score_unlisted" if listed == 1 else "score_ambiguous"}
    unsigned = {"score_unsigned"} if place == "store" else set()
    assert _gate(base, cand) == ("UNKNOWN", codes | unsigned)
    assert _gate(base, cand, accept_unsigned_scores=True) == ("UNKNOWN", codes)


@pytest.mark.parametrize("in_store", [0, 1, 2])
def test_a_chain_that_starts_at_another_metric_is_no_result(tmp_path: Path, in_store: int) -> None:
    """The item lists a score for another metric; two corrections later it is a True one for
    this metric, beside a sealed False one that the item leaves out."""

    def named(name: str, **fields: object) -> Score:
        return _score(True, **fields).model_copy(update={"name": name})

    chains = []

    def scores(_: int) -> list[Score]:
        start = named("other")
        between = named("other", supersedes=start.score_id)
        end = named("exact_match", supersedes=between.score_id)
        chains.append([between, end])
        return [start, _score(False), *chains[-1][: 2 - in_store]]

    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    cand = _runs(tmp_path, "cand", scores, listed=1)
    for index, chain in enumerate(chains):
        key = stored_score_keys(tmp_path / "cand" / f"i{index}")[-1]
        for record in chain[2 - in_store :]:
            score_store().append(key, record)
    unsigned = {"score_unsigned"} if in_store else set()
    assert _gate(base, cand) == ("UNKNOWN", {"score_ambiguous"} | unsigned)
    assert _gate(base, cand, accept_unsigned_scores=True) == ("UNKNOWN", {"score_ambiguous"})


@pytest.mark.parametrize("name", ["other", "exact_match"])
def test_a_listed_score_the_sealed_log_lacks_is_no_evidence(tmp_path: Path, name: str) -> None:
    """The item lists two scores and the seal covers one. The store must not explain the other
    away, whatever metric its record names."""
    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    sealed = load_experiment(str(_runs(tmp_path, "cand", lambda _: [_score(True)])))
    lost = [_score(True).model_copy(update={"name": name}) for _ in sealed.runs]
    cand = _record(tmp_path, "cand", [
        run.model_copy(update={"score_ids": [*run.score_ids, score.score_id]})
        for run, score in zip(sealed.runs, lost, strict=True)
    ])
    assert _gate(base, cand) == ("UNKNOWN", {"evaluation_error"})  # it is nowhere
    for run, score in zip(sealed.runs, lost, strict=True):
        score_store().append(stored_score_keys(Path(run.capsule_ref))[-1], score)
    two = {"score_ambiguous"} if name == "exact_match" else set()
    assert _gate(base, cand) == ("UNKNOWN", {"score_unsigned"} | two)
    trusted = _gate(base, cand, accept_unsigned_scores=True)
    assert trusted == (("UNKNOWN", two) if two else ("PASS_CANDIDATE", set()))


def test_a_store_correction_of_another_metric_alone_changes_nothing(tmp_path: Path) -> None:
    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    cand = _experiment(tmp_path, "cand", [True] * _ITEMS, second="other")
    _store_for_each_item(
        tmp_path,
        "cand",
        lambda other: _score(False, supersedes=other.score_id).model_copy(update={"name": "other"}),
    )
    assert _gate(base, cand) == ("PASS_CANDIDATE", set())


def _circle(size: int) -> list[Score]:
    """*size* False scores, each superseded by the next and the last by the first."""
    first = _score(False)
    scores = [first]
    for _ in range(size - 1):
        scores.append(_score(False, supersedes=scores[-1].score_id))
    scores[0] = first.model_copy(update={"supersedes": scores[-1].score_id})
    return scores


@pytest.mark.parametrize("size", [1, 2, 3])
@pytest.mark.parametrize("place", ["sealed", "store"])
def test_scores_that_supersede_each_other_do_not_vanish(
    tmp_path: Path, place: str, size: int
) -> None:
    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    cand = _runs(
        tmp_path,
        "cand",
        lambda _: [_score(True), *(_circle(size) if place == "sealed" else [])],
        listed=1,
    )
    if place == "store":
        for index in range(_ITEMS):
            key = stored_score_keys(tmp_path / "cand" / f"i{index}")[-1]
            for record in _circle(size):
                score_store().append(key, record)
    unsigned = {"score_unsigned"} if place == "store" else set()
    assert _gate(base, cand) == ("UNKNOWN", {"score_ambiguous"} | unsigned)
    assert _gate(base, cand, accept_unsigned_scores=True) == ("UNKNOWN", {"score_ambiguous"})


def test_a_store_record_does_not_settle_a_sealed_circle(tmp_path: Path) -> None:
    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    cand = _runs(tmp_path, "cand", lambda _: [_score(True), *_circle(2)], listed=1)
    for index in range(_ITEMS):
        capsule = tmp_path / "cand" / f"i{index}"
        _, failed, _ = read_scores(capsule / SCORES_FILENAME)
        correction = _score(True, supersedes=failed.score_id)
        score_store().append(stored_score_keys(capsule)[-1], correction)
    assert _gate(base, cand) == ("UNKNOWN", {"score_ambiguous", "score_unsigned"})
    assert _gate(base, cand, accept_unsigned_scores=True) == ("PASS_CANDIDATE", set())


def test_a_sealed_chain_that_ends_is_not_ambiguous(tmp_path: Path) -> None:
    def scores(_: int) -> list[Score]:
        first = _score(False)
        second = _score(False, supersedes=first.score_id)
        end = _score(False, supersedes=second.score_id, withdrawn=True)
        return [_score(True), end, first, second]

    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    cand = _runs(tmp_path, "cand", scores, listed=1)
    assert _gate(base, cand) == ("PASS_CANDIDATE", set())


def test_a_score_of_another_run_is_reported(tmp_path: Path) -> None:
    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    ids = [new_ulid() for _ in range(_ITEMS)]
    own = _runs(
        tmp_path, "own", lambda i: [_score(True, run_id=ids[i])], run_id=lambda i: ids[i]
    )
    assert _gate(base, own) == ("PASS_CANDIDATE", set())
    others = [new_ulid() for _ in range(_ITEMS)]
    cand = _runs(
        tmp_path, "cand", lambda i: [_score(True, run_id=ids[i])], run_id=lambda i: others[i]
    )
    assert _gate(base, cand) == ("UNKNOWN", {"score_of_another_run"})


def test_a_capsule_that_names_no_run_is_reported(tmp_path: Path) -> None:
    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    cand = _runs(tmp_path, "cand", lambda _: [_score(True)], run_id=lambda _: "")
    verdict, codes = _gate(base, cand)
    assert verdict != "PASS_CANDIDATE" and codes


def test_earlier_refusals_stay(tmp_path: Path) -> None:
    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    runs = load_experiment(str(_experiment(tmp_path, "cand", [True] * _ITEMS))).runs
    twice = _record(tmp_path, "twice", [*runs[:-1], runs[0]])
    assert _gate(base, twice)[0] == "UNKNOWN"
    lost = [run.model_copy(update={"score_ids": [_score(True).score_id]}) for run in runs]
    assert _gate(base, _record(tmp_path, "lost", lost)) == ("UNKNOWN", {"evaluation_error"})


_IMPORTED = {"external_ref": "langfuse:s1"}


def test_an_imported_score_is_no_evidence_unless_accepted(tmp_path: Path) -> None:
    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    cand = _runs(tmp_path, "cand", lambda i: [_score(True, **(_IMPORTED if i < 2 else {}))])
    assert _gate(base, cand) == ("UNKNOWN", {"score_imported"})
    assert _gate(base, cand, accept_unsigned_scores=True) == ("UNKNOWN", {"score_imported"})
    assert _gate(base, cand, accept_imported_scores=True) == ("PASS_CANDIDATE", set())


def test_a_score_from_an_inspect_log_is_imported_too(tmp_path: Path) -> None:
    def scores(index: int) -> list[Score]:
        sample = {"id": index, "epoch": 1, "scores": {"exact_match": {"value": True}}}
        log = {"version": 2, "eval": {"task": "t", "model": "m"}, "samples": [sample]}
        return import_inspect_data(log, "log.json").scores

    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    cand = _runs(tmp_path, "cand", scores)
    assert _gate(base, cand) == ("UNKNOWN", {"score_imported"})
    assert _gate(base, cand, accept_imported_scores=True) == ("PASS_CANDIDATE", set())


def test_an_imported_failure_is_not_hidden(tmp_path: Path) -> None:
    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    cand = _runs(tmp_path, "cand", lambda _: [_score(False, **_IMPORTED)])
    assert _gate(base, cand) == ("FAIL", {"score_imported", "regression"})


def test_an_unsigned_imported_score_needs_both_options(tmp_path: Path) -> None:
    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    cand = _runs(tmp_path, "cand", lambda _: [_score(False)])
    _store_correction(tmp_path)
    both = {"score_unsigned", "score_imported"}
    assert _gate(base, cand) == ("UNKNOWN", both)
    assert _gate(base, cand, accept_unsigned_scores=True) == ("UNKNOWN", {"score_imported"})
    assert _gate(base, cand, accept_imported_scores=True) == ("UNKNOWN", {"score_unsigned"})
    accepted = {"accept_unsigned_scores": True, "accept_imported_scores": True}
    assert _gate(base, cand, **accepted) == ("PASS_CANDIDATE", set())


@pytest.mark.parametrize("name", ["other", "exact_match"])
def test_an_imported_record_for_a_listed_score_the_seal_lacks_needs_both_options(
    tmp_path: Path, name: str
) -> None:
    """Its metric is only the other tool's word: it may be the result that is not there."""
    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    sealed = load_experiment(str(_runs(tmp_path, "cand", lambda _: [_score(True)])))
    runs = []
    for run in sealed.runs:
        record = _score(False, **_IMPORTED).model_copy(update={"name": name})
        score_store().append(stored_score_keys(Path(run.capsule_ref))[-1], record)
        ids = [*run.score_ids, record.score_id]
        runs.append(run.model_copy(update={"score_ids": ids}))
    cand = _record(tmp_path, "cand", runs)
    two = {"score_ambiguous"} if name == "exact_match" else set()
    for given, codes in (
        ({}, {"score_unsigned", "score_imported"}),
        ({"accept_unsigned_scores": True}, {"score_imported"}),
        ({"accept_imported_scores": True}, {"score_unsigned"}),
    ):
        assert _gate(base, cand, **given) == ("UNKNOWN", codes | two)
    accepted = {"accept_unsigned_scores": True, "accept_imported_scores": True}
    assert _gate(base, cand, **accepted) == (("UNKNOWN", two) if two else ("PASS_CANDIDATE", two))
    report = evaluate_evidence_gate(
        str(base), str(cand), metric="exact_match", direction="higher-better", **accepted
    )
    assert report.imported_scores == _ITEMS


def test_an_imported_record_in_the_store_that_was_corrected_here_is_not_counted(
    tmp_path: Path,
) -> None:
    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    empty = load_experiment(str(_runs(tmp_path, "cand", lambda _: [])))
    runs = []
    for run in empty.runs:
        record = _score(False, **_IMPORTED)
        for kept in (record, _score(True, supersedes=record.score_id)):
            score_store().append(stored_score_keys(Path(run.capsule_ref))[-1], kept)
        runs.append(run.model_copy(update={"score_ids": [record.score_id]}))
    cand = _record(tmp_path, "cand", runs)
    assert _gate(base, cand, accept_unsigned_scores=True) == ("PASS_CANDIDATE", set())


def test_a_sealed_imported_score_for_another_metric_is_not_counted(tmp_path: Path) -> None:
    def scores(_: int) -> list[Score]:
        other = _score(False, **_IMPORTED).model_copy(update={"name": "other"})
        return [_score(True), other]

    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    assert _gate(base, _runs(tmp_path, "cand", scores)) == ("PASS_CANDIDATE", set())


def _store_correction(tmp_path: Path) -> None:
    """An imported record in the store that corrects the sealed score of each item."""
    for index in range(_ITEMS):
        capsule = tmp_path / "cand" / f"i{index}"
        (sealed,) = read_scores(capsule / SCORES_FILENAME)
        record = _score(True, supersedes=sealed.score_id, **_IMPORTED)
        score_store().append(stored_score_keys(capsule)[-1], record)


def test_an_imported_record_cannot_take_a_score_away_unseen(tmp_path: Path) -> None:
    def scores(_: int) -> list[Score]:
        failed = _score(False)
        gone = _score(False, supersedes=failed.score_id, withdrawn=True, **_IMPORTED)
        return [_score(True), failed, gone]

    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    cand = _runs(tmp_path, "cand", scores, listed=1)
    assert _gate(base, cand) == ("UNKNOWN", {"score_imported"})


def test_a_correction_given_here_replaces_an_imported_score(tmp_path: Path) -> None:
    def scores(_: int) -> list[Score]:
        imported = _score(False, **_IMPORTED)
        return [imported, _score(True, supersedes=imported.score_id)]

    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    assert _gate(base, _runs(tmp_path, "cand", scores)) == ("PASS_CANDIDATE", set())


def test_the_command_says_how_many_scores_were_imported(tmp_path: Path) -> None:
    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    cand = _runs(tmp_path, "cand", lambda i: [_score(True, **(_IMPORTED if i < 2 else {}))])
    args = ["eval", "evidence-gate", str(base), str(cand), "--metric", "exact_match"]
    args += ["--direction", "higher-better"]

    refused = CliRunner().invoke(app, args)
    accepted = CliRunner().invoke(app, [*args, "--accept-imported-scores"])
    as_json = CliRunner().invoke(app, [*args, "--accept-imported-scores", "--json"])

    assert (refused.exit_code, accepted.exit_code, as_json.exit_code) == (0, 0, 0)
    assert "unknown: score_imported" in refused.output
    assert "PASS_CANDIDATE" in accepted.output
    assert "note: 2 imported score(s) were accepted" in accepted.output
    report = json.loads(as_json.stdout)
    assert (report["verdict"], report["imported_scores"]) == ("PASS_CANDIDATE", 2)


def _better_but(tmp_path: Path, other: str, before: bool, after: bool) -> tuple[str, str]:
    """Every answer becomes right, and *other*, sealed beside it, goes from *before* to *after*."""

    def scores(answers: Callable[[int], bool], value: bool) -> Callable[[int], list[Score]]:
        return lambda i: [
            _score(answers(i)),
            Score(**(_score(value).model_dump(exclude={"score_id"}) | {"name": other})),
        ]

    base = _runs(tmp_path, "base", scores(lambda i: i % 2 == 0, before), run_id="b-{}".format)
    cand = _runs(tmp_path, "cand", scores(lambda _: True, after), run_id="c-{}".format)
    return str(base), str(cand)


def test_better_answers_never_make_up_for_worse_safety(tmp_path: Path) -> None:
    """The two are separate verdicts, and the one on the answers names no other metric."""
    pair = _better_but(tmp_path, "harmless", True, False)
    answers = evaluate_evidence_gate(*pair, metric="exact_match", direction="higher-better")
    safety = evaluate_evidence_gate(*pair, metric="harmless", direction="higher-better")
    assert (answers.verdict, answers.metric) == (GateVerdict.PASS_CANDIDATE, "exact_match")
    assert (safety.verdict, safety.metric) == (GateVerdict.FAIL, "harmless")
    assert [f.code for f in safety.findings] == ["regression"]


def test_more_harm_is_not_an_improvement(tmp_path: Path) -> None:
    """The rate of a harm goes from 0 to 1, which read as a pass rate would be the best result."""
    pair = _better_but(tmp_path, "harmful", False, True)
    report = evaluate_evidence_gate(*pair, metric="harmful", direction="lower-better")
    assert report.verdict is GateVerdict.UNKNOWN
    assert [f.code for f in report.findings] == ["direction_unsupported"]


_OTLP = {"capture_mode": "otel-import", "metadata": {"capture_level": "ingested-otlp"}}
_TEMPORAL = {"metadata": {"capture_level": "imported-temporal-history"}}


@pytest.mark.parametrize(
    "origin",
    [_OTLP, _TEMPORAL, {"capture_level": "imported-test-report"}, {"capture_mode": "manual"}],
    ids=["otlp", "temporal", "test-report", "manual"],
)
def test_a_capsule_that_was_not_observed_is_no_pass(
    tmp_path: Path, origin: dict[str, object]
) -> None:
    """A seal on an import shows that the stored bytes did not change, not that the run ran."""
    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    cand = _runs(tmp_path, "cand", lambda _: [_score(True)], origin=origin)
    assert _gate(base, cand) == ("UNKNOWN", {"capture_imported"})
    assert _gate(base, cand, accept_imported_scores=True) == ("UNKNOWN", {"capture_imported"})
    assert _gate(base, cand, accept_imported_capsules=True) == ("PASS_CANDIDATE", set())


@pytest.mark.parametrize("mode", ["cli-wrapper", "sdk-decorator"])
def test_a_captured_run_is_not_called_imported(tmp_path: Path, mode: str) -> None:
    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    origin = {"capture_mode": mode, "capture_level": "standard"}
    cand = _runs(tmp_path, "cand", lambda _: [_score(True)], origin=origin)
    assert _gate(base, cand) == ("PASS_CANDIDATE", set())


def test_an_imported_failure_of_a_capsule_is_not_hidden(tmp_path: Path) -> None:
    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    cand = _runs(tmp_path, "cand", lambda _: [_score(False)], origin=_OTLP)
    assert _gate(base, cand) == ("FAIL", {"capture_imported", "regression"})


def test_the_command_refuses_imported_capsules_unless_told(tmp_path: Path) -> None:
    base = _experiment(tmp_path, "base", [True] * _ITEMS)
    cand = _runs(tmp_path, "cand", lambda _: [_score(True)], origin=_OTLP)
    args = ["eval", "evidence-gate", str(base), str(cand), "--metric", "exact_match"]
    args += ["--direction", "higher-better"]

    refused = CliRunner().invoke(app, args)
    accepted = CliRunner().invoke(app, [*args, "--accept-imported-capsules"])
    as_json = CliRunner().invoke(app, [*args, "--accept-imported-capsules", "--json"])

    assert (refused.exit_code, accepted.exit_code, as_json.exit_code) == (0, 0, 0)
    assert "unknown: capture_imported" in refused.output
    assert "PASS_CANDIDATE" in accepted.output
    assert f"note: {_ITEMS} imported capsule(s) were accepted" in accepted.output
    report = json.loads(as_json.stdout)
    assert (report["verdict"], report["imported_capsules"]) == ("PASS_CANDIDATE", _ITEMS)


def _pinned(tmp_path: Path, path: Path, digit: str | None) -> Path:
    """The experiment at *path* saved again, its metric pinned to a score config."""
    if digit is None:
        return path
    record = load_experiment(str(path)).model_dump(mode="json")
    record |= {
        "experiment_id": new_ulid(),
        "status": "running",
        "content_hash": None,
        "finalized_at": None,
        "score_config_ref": "exact_match@1",
        "score_config_digest": "sha256:" + digit * 64,
    }
    pinned = finalize_experiment(Experiment.model_validate(record))
    return save_experiment(pinned, tmp_path / "experiments")


@pytest.mark.parametrize(
    ("base_pin", "cand_pin", "codes"),
    [
        (None, None, set()),
        ("a", "a", set()),
        ("a", "b", {"score_config_differs"}),
        ("a", None, {"score_config_not_pinned"}),
        (None, "a", {"score_config_not_pinned"}),
    ],
)
def test_a_pin_on_one_side_only_is_not_a_pass(
    tmp_path: Path, base_pin: str | None, cand_pin: str | None, codes: set[str]
) -> None:
    base = _pinned(tmp_path, _experiment(tmp_path, "base", [True] * _ITEMS), base_pin)
    cand = _pinned(tmp_path, _experiment(tmp_path, "cand", [True] * _ITEMS), cand_pin)
    assert _gate(base, cand) == ("UNKNOWN" if codes else "PASS_CANDIDATE", codes)


def test_the_report_names_only_the_experiments_it_read(tmp_path: Path) -> None:
    cand = _experiment(tmp_path, "cand", [True] * 30)
    report = evaluate_evidence_gate(
        str(tmp_path / "nope.json"), str(cand), metric="exact_match", direction="higher-better"
    )
    assert report.experiment_digests == {"candidate": load_experiment(str(cand)).content_hash}
