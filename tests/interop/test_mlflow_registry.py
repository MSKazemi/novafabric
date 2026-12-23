"""Signed attestation of an MLflow registry version against a capsule, with a local fake."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.interop.mlflow_link import MlflowLinkError
from novafabric.interop.mlflow_registry import (
    LIMITATIONS,
    attest_model_version,
    verify_model_version_attestation,
)

CAPSULE_RUN_ID = "01HZY0000000000000000000AA"


class FakeRegistry:
    def __init__(self, *, fail: bool = False, **overrides: Any) -> None:
        self.fail = fail
        self.fields: dict[str, Any] = {
            "name": "fraud model",
            "version": "3",
            "run_id": "b" * 32,
            "status": "READY",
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
    assert predicate["registry"]["sourceRunId"] == "b" * 32
    assert predicate["weightsDigestVerified"] is False
    assert predicate["limitations"] == list(LIMITATIONS)
    assert [p.name for p in capsule.iterdir()] == ["capsule.yaml"]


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
