"""A complete Ray report is ``candidate-complete`` until the expected set is trusted and every
capsule it rests on is sealed under a trust anchor the caller pinned; only then is it
``verified``. Ray itself is not needed."""
from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from _seal_capsule import seal_in_place
from _sealed_capsule import pin_signer_ca
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from seal._x509_pki import make_pki

from novafabric.adapters._capsule import begin_capture
from novafabric.adapters.ray_core import EXTENSION_KEY, capture_task, new_invocation
from novafabric.evidence.ray_attempts import RayAttemptReport, aggregate_ray_attempts


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG", raising=False)
    monkeypatch.delenv("NOVAFABRIC_SEAL_DB_PATH", raising=False)


def _call(store: Path, parent_run_id: str | None = None) -> tuple[str, Path]:
    """One captured Ray call: its logical id and its capsule."""
    before = set(store.glob("*/capsule.yaml"))

    @capture_task("task", data_dir=store)
    def task() -> None: ...

    context = new_invocation(parent_run_id=parent_run_id)
    task(nova_context=context)
    (made,) = set(store.glob("*/capsule.yaml")) - before
    return context.logical_id, made.parent


def _public_pem(certificate: Path, out: Path) -> Path:
    key = x509.load_pem_x509_certificate(certificate.read_bytes()).public_key()
    out.write_bytes(
        key.public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    return out


def _sign_captures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Captures from now on are sealed by one signer; the two ways a caller can pin it."""
    pki = make_pki("ours")
    pin_signer_ca(tmp_path, monkeypatch, signer=pki.leaf, trusted=pki)
    work = tmp_path / "pki"
    return {
        "signer_ca_bundle": work / "ca.pem",
        "signer_public_key": _public_pem(work / "seal.crt", work / "signer.pub"),
    }


def _report(
    monkeypatch: pytest.MonkeyPatch, capsules: list[Path], expected: list[str], **how: Any
) -> RayAttemptReport:
    """Aggregate on a host that pins nothing itself: only what the caller passes counts."""
    monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG", raising=False)
    how.setdefault("expected_set_trusted", True)
    return aggregate_ray_attempts(capsules, expected_logical_ids=expected, **how)


def _words(report: RayAttemptReport) -> tuple[str, str | None]:
    return report.completeness, report.completeness_assurance


_VERIFIED = ("complete", "verified")
_CANDIDATE = ("complete", "candidate-complete")
_PINS = ["signer_ca_bundle", "signer_public_key"]


@pytest.mark.parametrize("pin", _PINS)
def test_a_trusted_set_sealed_under_the_pinned_anchor_is_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pin: str
) -> None:
    pins = _sign_captures(tmp_path, monkeypatch)
    logical_id, capsule = _call(tmp_path / "store")

    report = _report(monkeypatch, [capsule], [logical_id], **{pin: pins[pin]})

    assert _words(report) == _VERIFIED


def test_without_a_pin_a_sealed_set_is_only_a_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sign_captures(tmp_path, monkeypatch)
    logical_id, capsule = _call(tmp_path / "store")

    assert _words(_report(monkeypatch, [capsule], [logical_id])) == _CANDIDATE


@pytest.mark.parametrize("pin", [None, *_PINS])
def test_a_claim_resealed_with_another_key_is_never_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pin: str | None
) -> None:
    """A call that never ran, made by rewriting a capsule and sealing it again."""
    pins = _sign_captures(tmp_path, monkeypatch)
    _, capsule = _call(tmp_path / "store")
    never_ran = new_invocation().logical_id
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    manifest["extensions"][EXTENSION_KEY]["logical_id"] = never_ran
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    shutil.rmtree(capsule / ".seal")
    seal_in_place(capsule, tmp_path / "other-key")

    report = _report(
        monkeypatch, [capsule], [never_ran], **({} if pin is None else {pin: pins[pin]})
    )

    assert report.operations[0].attempts[0].seal == "valid"
    assert _words(report) == _CANDIDATE


def test_every_pin_that_is_given_has_to_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pins = _sign_captures(tmp_path, monkeypatch)
    logical_id, capsule = _call(tmp_path / "store")
    other = tmp_path / "other-ca.pem"
    theirs = make_pki("theirs")
    other.write_bytes(theirs.intermediate.cert_pem + theirs.root.cert_pem)

    report = _report(
        monkeypatch, [capsule], [logical_id],
        signer_ca_bundle=other, signer_public_key=pins["signer_public_key"],
    )

    assert _words(report) == _CANDIDATE


@pytest.mark.parametrize("pin", _PINS)
def test_a_pin_file_that_holds_no_anchor_is_an_error(tmp_path: Path, pin: str) -> None:
    empty = tmp_path / "empty.pem"
    empty.write_text("")

    with pytest.raises(ValueError):
        aggregate_ray_attempts([], **{pin: empty})


@pytest.mark.parametrize("trusted", [None, False, "false", 1])
def test_a_set_not_declared_trusted_is_only_a_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trusted: object
) -> None:
    pins = _sign_captures(tmp_path, monkeypatch)
    logical_id, capsule = _call(tmp_path / "store")
    monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG")
    declared = {} if trusted is None else {"expected_set_trusted": trusted}

    report = aggregate_ray_attempts(
        [capsule], expected_logical_ids=[logical_id], **pins, **declared  # type: ignore[arg-type]
    )

    assert _words(report) == _CANDIDATE


def test_an_unsealed_capsule_is_never_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    logical_id, capsule = _call(tmp_path / "store")
    pins = _sign_captures(tmp_path, monkeypatch)

    report = _report(monkeypatch, [capsule], [logical_id], **pins)

    assert report.operations[0].attempts[0].seal == "absent"
    assert _words(report) == _CANDIDATE


def test_a_seal_over_the_manifest_only_is_never_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    logical_id, capsule = _call(tmp_path / "store")
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    del manifest["evidence_digests"]
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    seal_in_place(capsule, tmp_path / "work", bind_evidence=False)
    pin = _public_pem(tmp_path / "work" / "seal.crt", tmp_path / "signer.pub")

    report = _report(monkeypatch, [capsule], [logical_id], signer_public_key=pin)

    # The attempt reads ``valid``: the signature holds, over a manifest that names no file.
    assert report.operations[0].attempts[0].seal == "valid"
    assert _words(report) == _CANDIDATE


def test_an_operation_outside_the_trusted_set_is_never_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pins = _sign_captures(tmp_path, monkeypatch)
    logical_id, capsule = _call(tmp_path / "store")
    extra_id, extra = _call(tmp_path / "store")

    report = _report(monkeypatch, [capsule, extra], [logical_id], **pins)

    assert report.unexpected_logical_ids == [extra_id]
    assert _words(report) == _CANDIDATE


@pytest.mark.parametrize("parent_seal", ["pinned", "none", "another key"])
def test_a_linked_parent_of_another_kind_counts_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parent_seal: str
) -> None:
    store = tmp_path / "store"
    pins = _sign_captures(tmp_path, monkeypatch) if parent_seal != "none" else {}
    driver = begin_capture(framework="driver", run_name="driver", data_dir=store)
    driver.finish()
    pins = pins or _sign_captures(tmp_path, monkeypatch)
    logical_id, call = _call(store, driver.run_id)
    if parent_seal == "another key":
        shutil.rmtree(driver.cap_dir / ".seal")
        seal_in_place(driver.cap_dir, tmp_path / "other-key")

    report = _report(monkeypatch, [driver.cap_dir, call], [logical_id], **pins)

    assert _words(report) == (_VERIFIED if parent_seal == "pinned" else _CANDIDATE)


@pytest.mark.parametrize(
    "expected", [lambda known: None, lambda known: [known, new_invocation().logical_id]],
    ids=["unknown", "partial"],
)
def test_a_report_that_is_not_complete_has_no_assurance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    expected: Callable[[str], list[str] | None],
) -> None:
    pins = _sign_captures(tmp_path, monkeypatch)
    logical_id, capsule = _call(tmp_path / "store")

    report = _report(monkeypatch, [capsule], expected(logical_id), **pins)  # type: ignore[arg-type]

    assert report.completeness != "complete"
    assert report.completeness_assurance is None


def test_a_report_without_the_field_does_not_read_verified(tmp_path: Path) -> None:
    logical_id, capsule = _call(tmp_path / "store")
    data = json.loads(
        aggregate_ray_attempts([capsule], expected_logical_ids=[logical_id]).model_dump_json()
    )
    del data["completeness_assurance"]

    assert RayAttemptReport.model_validate(data).completeness_assurance is None


@pytest.mark.parametrize(
    "outcomes",
    [("fail", "ok"), ("ok", "ok"), ("fail",)],
    ids=["failed-then-succeeded", "twice", "failed"],
)
def test_attempts_that_failed_or_ran_twice_are_never_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcomes: tuple[str, ...]
) -> None:
    pins = _sign_captures(tmp_path, monkeypatch)
    store = tmp_path / "store"
    context = new_invocation()

    @capture_task("task", data_dir=store)
    def task(outcome: str) -> None:
        if outcome == "fail":
            raise RuntimeError("boom")

    for outcome in outcomes:
        if outcome == "fail":
            with pytest.raises(RuntimeError):
                task(outcome, nova_context=context)
        else:
            task(outcome, nova_context=context)
    capsules = [p.parent for p in store.glob("*/capsule.yaml")]

    report = _report(monkeypatch, capsules, [context.logical_id], **pins)

    assert _words(report) == _CANDIDATE
