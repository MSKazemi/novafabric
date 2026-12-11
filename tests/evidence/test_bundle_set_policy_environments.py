"""The export policy sees every deployment environment in a capsule set."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.evidence import bundle as bundle_module
from novafabric.evidence.bundle import CapsuleSetBundleBuilder
from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.policy import PolicyDecision, PolicyDeniedError, PolicyInput


class _RefuseProduction:
    def evaluate(self, input_: PolicyInput) -> PolicyDecision:
        production = input_.resource.deployment_environment == "production"
        return PolicyDecision(allow=not production, reason="env", decision_id="d")


def _capsule(tmp_path: Path, name: str, environment: str) -> Path:
    cap = (
        CaptureOrchestrator(base_dir=tmp_path / f"runs-{name}")
        .run(command=[sys.executable, "-c", "pass"])
        .capsule_dir
    )
    manifest = yaml.safe_load((cap / "capsule.yaml").read_text())
    manifest["deployment_environment"] = environment
    (cap / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    return cap


@pytest.mark.parametrize("order", [("dev", "production"), ("production", "dev")])
def test_a_refused_member_refuses_the_set_in_any_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, order: tuple[str, str]
) -> None:
    monkeypatch.setattr(bundle_module, "get_policy_engine", _RefuseProduction)
    capsules = [_capsule(tmp_path, env, env) for env in order]
    key, _ = generate_keypair(tmp_path / "keys")
    out = tmp_path / "set.zip"
    builder = CapsuleSetBundleBuilder(
        capsules, LocalSigner(key), out, allow_unsafe_skips=True
    )
    with pytest.raises(PolicyDeniedError):
        builder.build()
    assert not out.exists()
