"""Signed attestation of an MLflow registry version against a capsule, with a local fake."""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from novafabric.evidence.intoto import dsse_sign
from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.interop.mlflow_link import MlflowLinkError
from novafabric.interop.mlflow_registry_attest import (
    LIMITATIONS,
    attest_model_version,
    verify_model_version_attestation,
)

CAPSULE_RUN_ID = "01HZY0000000000000000000AA"


class FakeRegistry:
    def __init__(self, *, fail: bool = False, **overrides: Any) -> None:
        self.fail = fail
        self._registry_uri: str | None = "http://127.0.0.1:5000"
        self.fields: dict[str, Any] = {
            "name": "fraud model",
            "version": "3",
            "run_id": "b" * 32,
            "status": "READY",
            "creation_timestamp": 1_700_000_000_123,
            "source": "s3://private-bucket/customer/model",
            "description": "do not export me",
            **overrides,
        }

    def get_model_version(self, name: str, version: str) -> Any:
        if self.fail:
            raise RuntimeError("denied at https://user:secret@host")
        return SimpleNamespace(**self.fields)


def _capsule(root: Path, status: str = "success") -> Path:
    directory = root / "capsule"
    directory.mkdir()
    (directory / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": CAPSULE_RUN_ID, "status": status}), encoding="utf-8"
    )
    return directory


def _signer(root: Path) -> LocalSigner:
    private, _ = generate_keypair(root / "keys")
    return LocalSigner(private)


def test_attestation_binds_version_to_capsule_digest_and_verifies(tmp_path: Path) -> None:
    capsule, signer = _capsule(tmp_path), _signer(tmp_path)
    envelope = attest_model_version(
        capsule, "fraud model", "3", signer=signer, client=FakeRegistry()
    )
    predicate = verify_model_version_attestation(envelope, capsule, signer.public_pem)
    assert predicate["model"] == {"name": "fraud model", "version": "3"}
    assert predicate["registry"] == {
        "sourceRunId": "b" * 32, "status": "READY", "destination": "http://127.0.0.1:5000",
        "versionCreatedAt": "2023-11-14T22:13:20.123+00:00",
    }
    assert predicate["weightsDigestVerified"] is False
    assert predicate["provenanceCompleteness"] == {
        "grade": "source_linked",
        "missing": ["logged_model_id", "weights_digest", "execution_evidence"],
    }
    assert predicate["limitations"] == list(LIMITATIONS)
    assert [p.name for p in capsule.iterdir()] == ["capsule.yaml"]


def test_a_version_without_a_source_is_signed_as_version_only(tmp_path: Path) -> None:
    capsule, signer = _capsule(tmp_path), _signer(tmp_path)
    envelope = attest_model_version(
        capsule, "fraud model", "3", signer=signer, client=FakeRegistry(run_id=None)
    )
    predicate = verify_model_version_attestation(envelope, capsule, signer.public_pem)
    assert predicate["provenanceCompleteness"]["grade"] == "version_only"
    assert "source_run_id" in predicate["provenanceCompleteness"]["missing"]


def _signed_again(capsule: Path, signer: LocalSigner, change: Any) -> dict[str, Any]:
    """A statement that *signer* signed after *change* was made to what attest would sign."""
    envelope = attest_model_version(
        capsule, "fraud model", "3", signer=signer, client=FakeRegistry()
    )
    statement = json.loads(base64.b64decode(envelope["payload"]))
    change(statement["predicate"])
    return dsse_sign(statement, signer)


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"grade": "weights_verified"}, id="made-up-grade"),
        pytest.param({"missing": ["execution_evidence"]}, id="weights-not-missing"),
        pytest.param({"missing": ["weights_digest"]}, id="execution-not-missing"),
        pytest.param({"missing": "weights_digest execution_evidence"}, id="missing-not-a-list"),
        pytest.param({"grade": None}, id="no-grade"),
        pytest.param({"missing": None}, id="no-missing"),
    ],
)
def test_a_completeness_grade_that_attest_would_not_sign_is_refused(
    tmp_path: Path, change: dict[str, Any]
) -> None:
    capsule, signer = _capsule(tmp_path), _signer(tmp_path)
    envelope = _signed_again(capsule, signer, lambda p: p["provenanceCompleteness"].update(change))
    with pytest.raises(MlflowLinkError, match="not valid"):
        verify_model_version_attestation(envelope, capsule, signer.public_pem)


@pytest.mark.parametrize("value", [None, "source_linked", [], {}])
def test_a_completeness_field_of_another_shape_is_refused(tmp_path: Path, value: Any) -> None:
    capsule, signer = _capsule(tmp_path), _signer(tmp_path)
    envelope = _signed_again(capsule, signer, lambda p: p.update(provenanceCompleteness=value))
    with pytest.raises(MlflowLinkError, match="not valid"):
        verify_model_version_attestation(envelope, capsule, signer.public_pem)


def test_a_statement_signed_before_the_completeness_grade_still_verifies(tmp_path: Path) -> None:
    capsule, signer = _capsule(tmp_path), _signer(tmp_path)
    envelope = _signed_again(capsule, signer, lambda p: p.pop("provenanceCompleteness"))
    predicate = verify_model_version_attestation(envelope, capsule, signer.public_pem)
    assert "provenanceCompleteness" not in predicate


def test_source_uri_and_description_are_not_exported(tmp_path: Path) -> None:
    capsule, signer = _capsule(tmp_path), _signer(tmp_path)
    envelope = attest_model_version(
        capsule, "fraud model", "3", signer=signer, client=FakeRegistry()
    )
    predicate = verify_model_version_attestation(envelope, capsule, signer.public_pem)
    assert "private-bucket" not in json.dumps(predicate)
    assert "do not export me" not in json.dumps(predicate)


@pytest.mark.parametrize("version", ["Production", "latest", "@champion", "", "0x3"])
def test_alias_or_stage_is_not_a_version(tmp_path: Path, version: str) -> None:
    with pytest.raises(MlflowLinkError, match="numeric"):
        attest_model_version(
            _capsule(tmp_path), "m", version, signer=_signer(tmp_path), client=FakeRegistry()
        )


@pytest.mark.parametrize("client", [FakeRegistry(fail=True), FakeRegistry(version="4")])
def test_nothing_is_signed_without_the_requested_version(
    tmp_path: Path, client: FakeRegistry
) -> None:
    with pytest.raises(MlflowLinkError) as caught:
        attest_model_version(
            _capsule(tmp_path), "fraud model", "3", signer=_signer(tmp_path), client=client
        )
    assert "secret" not in str(caught.value)


def test_the_environment_does_not_choose_the_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[dict[str, str]] = []

    def client(**kwargs: str) -> FakeRegistry:
        made.append(kwargs)
        return FakeRegistry()

    monkeypatch.setenv("MLFLOW_REGISTRY_URI", "http://127.0.0.1:9")
    monkeypatch.setitem(sys.modules, "mlflow", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "mlflow.tracking", SimpleNamespace(MlflowClient=client))
    capsule, signer, uri = _capsule(tmp_path), _signer(tmp_path), "http://127.0.0.1:5000"
    envelope = attest_model_version(capsule, "fraud model", "3", signer=signer, registry_uri=uri)
    assert made == [{"tracking_uri": uri, "registry_uri": uri}]
    predicate = verify_model_version_attestation(envelope, capsule, signer.public_pem)
    assert predicate["registry"]["destination"] == uri


def test_unfinished_capsule_is_refused(tmp_path: Path) -> None:
    with pytest.raises(MlflowLinkError, match="not finished"):
        attest_model_version(
            _capsule(tmp_path, status="RUNNING"),
            "fraud model",
            "3",
            signer=_signer(tmp_path),
            client=FakeRegistry(),
        )


def test_changed_capsule_or_other_key_fails_verification(tmp_path: Path) -> None:
    capsule, signer = _capsule(tmp_path), _signer(tmp_path)
    envelope = attest_model_version(
        capsule, "fraud model", "3", signer=signer, client=FakeRegistry()
    )
    _, other = generate_keypair(tmp_path / "other")
    with pytest.raises(MlflowLinkError, match="signature"):
        verify_model_version_attestation(envelope, capsule, other.read_bytes())
    (capsule / "extra.txt").write_text("changed", encoding="utf-8")
    with pytest.raises(MlflowLinkError, match="digest"):
        verify_model_version_attestation(envelope, capsule, signer.public_pem)


def test_nothing_is_signed_for_an_unnamed_registry_or_an_unready_version(tmp_path: Path) -> None:
    capsule, signer = _capsule(tmp_path), _signer(tmp_path)
    unnamed = FakeRegistry()
    unnamed._registry_uri = None
    with pytest.raises(MlflowLinkError, match="which registry"):
        attest_model_version(capsule, "fraud model", "3", signer=signer, client=unnamed)
    for status in ("FAILED_REGISTRATION", "PENDING_REGISTRATION", None):
        with pytest.raises(MlflowLinkError, match="READY"):
            attest_model_version(
                capsule, "fraud model", "3", signer=signer, client=FakeRegistry(status=status)
            )


def test_the_workspace_is_signed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    capsule, signer = _capsule(tmp_path), _signer(tmp_path)
    monkeypatch.setenv("MLFLOW_WORKSPACE", "team-a")
    with pytest.raises(MlflowLinkError, match="MLFLOW_WORKSPACE"):
        attest_model_version(capsule, "fraud model", "3", signer=signer, client=FakeRegistry())
    client = FakeRegistry(workspace="team-a")
    envelope = attest_model_version(capsule, "fraud model", "3", signer=signer, client=client)
    predicate = verify_model_version_attestation(envelope, capsule, signer.public_pem)
    assert predicate["registry"]["workspace"] == "team-a"


def test_an_envelope_without_a_signature_is_refused(tmp_path: Path) -> None:
    capsule, signer = _capsule(tmp_path), _signer(tmp_path)
    envelope = attest_model_version(
        capsule, "fraud model", "3", signer=signer, client=FakeRegistry()
    )
    with pytest.raises(MlflowLinkError, match="not valid"):
        verify_model_version_attestation(
            {**envelope, "signatures": []}, capsule, signer.public_pem
        )


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda p: p.update(weightsDigestVerified=True), id="weights-verified"),
        pytest.param(lambda p: p.pop("weightsDigestVerified"), id="weights-unsaid"),
        pytest.param(lambda p: p["registry"].pop("destination"), id="no-destination"),
        pytest.param(lambda p: p["registry"].update(destination=""), id="empty-destination"),
        pytest.param(lambda p: p["registry"].update(status="PENDING_REGISTRATION"), id="unready"),
        pytest.param(lambda p: p.update(registry="http://h"), id="registry-not-a-mapping"),
        pytest.param(lambda p: p["model"].update(version="champion"), id="alias-as-version"),
        pytest.param(lambda p: p["model"].pop("name"), id="no-name"),
        pytest.param(lambda p: p.update(capsuleRunId="other"), id="another-run"),
    ],
)
def test_a_signed_statement_that_attest_would_not_make_is_refused(
    tmp_path: Path, change: Any
) -> None:
    capsule, signer = _capsule(tmp_path), _signer(tmp_path)
    envelope = attest_model_version(
        capsule, "fraud model", "3", signer=signer, client=FakeRegistry()
    )
    statement = json.loads(base64.b64decode(envelope["payload"]))
    change(statement["predicate"])
    with pytest.raises(MlflowLinkError, match="not valid"):
        verify_model_version_attestation(
            dsse_sign(statement, signer), capsule, signer.public_pem
        )
