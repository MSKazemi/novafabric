"""An unrecognised NOVA_CAPTURE_LEVEL refuses outbound calls; unset stays standard."""

from __future__ import annotations

import pytest

from novafabric.policies.capture_level import CaptureLevel, CaptureLevelPolicy
from novafabric.promote.rekor_client import publish_refusal
from novafabric.trust.novaseal import sigstore_signer


@pytest.mark.parametrize("value", ["Air-Gapped", "AIR_GAPPED", " air_gapped", "offline"])
def test_unrecognised_level_refuses_outbound_calls(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", value)
    monkeypatch.setenv("NOVA_REKOR_URL", "http://rekor.internal.example:3000")
    assert sigstore_signer.air_gapped()
    for reason in (sigstore_signer.air_gapped_reason(), publish_refusal()):
        assert reason is not None
        assert "minimal, standard, forensic, air_gapped" in reason
    with pytest.raises(sigstore_signer.TrustRootUnavailableError, match="forensic"):
        sigstore_signer.fetch_trust_root()
    # Capture itself is not widened or blocked.
    assert CaptureLevelPolicy.from_env().level is CaptureLevel.STANDARD


@pytest.mark.parametrize("value", [None, "", "standard", "forensic", "minimal"])
def test_unset_or_known_level_does_not_refuse(
    value: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    if value is None:
        monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    else:
        monkeypatch.setenv("NOVA_CAPTURE_LEVEL", value)
    monkeypatch.setenv("NOVA_REKOR_URL", "https://rekor.sigstore.dev")
    assert not sigstore_signer.air_gapped()
    assert publish_refusal() is None
