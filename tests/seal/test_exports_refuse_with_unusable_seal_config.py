"""Every export refuses a capsule without a seal while the NovaSeal config does not load.

The check sat in one gate, so the exports that word their own refusal still took a capsule
whose seal had been removed for one that was never sealed. A list or a page that shows a
capsule is no export: there a capsule that was never sealed must not read as a broken seal.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

from novafabric.compliance.export._seal_guard import (
    CapsuleSealInvalidError,
    broken_seal,
    seal_for_log_claims,
    seal_verdict,
    seal_verdict_for_reading,
)

from .test_unusable_seal_config import (  # noqa: F401 — host is a fixture
    MARK,
    Host,
    _misspell,
    _never_sealed,
    _nova,
    host,
)


@pytest.fixture(params=["unknown-key", "missing-key-file", "named-missing", "yaml-error"])
def broken(
    host: Host,  # noqa: F811
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[[], None]:
    """Makes the configuration of ``host`` unusable, once a test has used it."""

    def spoil() -> None:
        if request.param == "unknown-key":
            _misspell(host)
        elif request.param == "missing-key-file":
            Path(yaml.safe_load(host.config.read_text())["key_path"]).unlink()
        elif request.param == "named-missing":
            monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(host.home / "nowhere.yaml"))
        else:
            host.config.write_text(f"merkle_db: [{MARK}\n")

    return spoil


def _iso42001(capsule: Path, tmp_path: Path) -> tuple[int, str, bool]:
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps([{"control_id": "A.6.2.4"}]))
    out = tmp_path / "iso.json"
    out.unlink(missing_ok=True)
    done = _nova(
        "export-compliance", "iso42001", "--catalog", str(catalog),
        "--capsule", str(capsule), "--out", str(out),
    )
    return done.exit_code, " ".join(done.output.replace("│", " ").split()), out.exists()


def test_iso42001_refuses(
    host: Host, broken: Callable[[], None], tmp_path: Path  # noqa: F811
) -> None:
    never = _never_sealed(host)
    assert _iso42001(never, tmp_path)[0] == 0
    code, said, _ = _iso42001(host.stripped, tmp_path)
    assert code == 2 and "seal_removed" in said
    broken()
    for capsule in (never, host.signed):
        code, said, written = _iso42001(capsule, tmp_path)
        assert code == 2 and not written
        assert "seal_config_unusable" in said and "configuration" in said
    # Its reason is seal_removed where the log is still known.
    assert _iso42001(host.stripped, tmp_path)[::2] == (2, False)


def test_the_otlp_export_refuses_before_it_sends(
    host: Host, broken: Callable[[], None]  # noqa: F811
) -> None:
    from novafabric.interop.otlp_export import OtlpExportError, _capsule_identity, export_capsule

    never = _never_sealed(host)
    assert _capsule_identity(never)[1] == "absent"
    broken()
    for capsule in (never, host.signed):
        with pytest.raises(OtlpExportError, match="NovaSeal configuration") as caught:
            export_capsule(capsule, "http://127.0.0.1:9/v1/traces")
        assert MARK not in str(caught.value)
    with pytest.raises(OtlpExportError, match="seal"):
        export_capsule(host.stripped, "http://127.0.0.1:9/v1/traces")


def test_an_mlflow_link_refuses(
    host: Host, broken: Callable[[], None]  # noqa: F811
) -> None:
    from novafabric.interop.mlflow_link import MlflowLinkError, check_link, link_run

    never = _never_sealed(host)
    receipt = link_run(never, "0123456789abcdef")
    assert receipt.seal_status == "absent"
    broken()
    for capsule in (never, host.signed):
        with pytest.raises(MlflowLinkError, match="NovaSeal configuration") as caught:
            link_run(capsule, "0123456789abcdef")
        assert MARK not in str(caught.value)
    with pytest.raises(MlflowLinkError, match="seal"):
        link_run(host.stripped, "0123456789abcdef")
    with pytest.raises(MlflowLinkError, match="NovaSeal configuration"):
        check_link(receipt, never)


def test_the_log_claims_of_a_report_refuse(
    host: Host, broken: Callable[[], None]  # noqa: F811
) -> None:
    never = _never_sealed(host)
    assert seal_for_log_claims(never) == "absent"
    broken()
    for capsule in (never, host.signed):
        with pytest.raises(CapsuleSealInvalidError) as caught:
            seal_for_log_claims(capsule)
        assert caught.value.reason == "seal_config_unusable"
    with pytest.raises(CapsuleSealInvalidError):
        seal_for_log_claims(host.stripped)


def test_what_decides_on_evidence_does_not_take_it_as_unsealed(
    host: Host, broken: Callable[[], None]  # noqa: F811
) -> None:
    from novafabric.eval.regression_bridge import _source
    from novafabric.evidence.ray_attempts import _seal_of

    never = _never_sealed(host)
    assert (_source(never)[1], _seal_of(never).coverage) == ([], "absent")
    broken()
    assert _source(never)[1] == ["seal_invalid"]
    assert (_seal_of(never).coverage, _seal_of(never).reason) == (
        "invalid", "seal_config_unusable",
    )


def test_the_eval_gate_does_not_pass_it(
    host: Host, broken: Callable[[], None]  # noqa: F811
) -> None:
    from novafabric.evals._seal import broken_seal_finding

    never = _never_sealed(host)
    assert broken_seal_finding(never) is None
    broken()
    for capsule in (never, host.signed):
        finding = broken_seal_finding(capsule)
        assert finding is not None and finding.reason == "seal_config_unusable"
        assert "could not be checked" in finding.message and MARK not in finding.message
    assert broken_seal_finding(host.stripped) is not None


def test_a_removed_seal_that_is_found_keeps_its_reason(host: Host) -> None:  # noqa: F811
    host.config.write_text(host.config.read_text() + "crl_strct: true\n")
    assert seal_verdict(host.stripped).reason == "seal_removed"


def test_a_page_that_shows_a_run_does_not_call_a_missing_seal_broken(
    host: Host, broken: Callable[[], None]  # noqa: F811
) -> None:
    from novafabric.capsule.tree_assembler import CapsuleTreeAssembler
    from novafabric.compliance.audit.engine import seal_verdict_of_evidence
    from novafabric.eval.score_store import broken_seal_message
    from novafabric.replay._capsule_seal import read_capsule_seal
    from novafabric.serve.seal_listing import SealListing
    from novafabric.trust.trust_flags import capsule_trust_flags

    never = _never_sealed(host)
    broken()
    assert seal_verdict(never).coverage == "invalid"
    assert seal_verdict_for_reading(never).coverage == "absent"
    [row] = SealListing().flag([{"capsule_path": str(never)}])
    assert "seal_invalid" not in row
    assert broken_seal_message(never) is None
    assert broken_seal(never).status is None
    assert capsule_trust_flags(never).seal_check == "absent"
    assert read_capsule_seal(never).state == "unsealed"
    assert seal_verdict_of_evidence(never).coverage == "absent"
    assert CapsuleTreeAssembler(never.parent).is_sealed("never-sealed") is False
