"""An Evidence Bundle's JSON is measured before it is parsed.

The archive limit alone lets a few kilobytes of ZIP become gigabytes of objects.
The limits are lowered here, so no test needs a large bundle.
"""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

import pytest

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.evidence import bundle_verify as bv
from novafabric.evidence.bundle import EvidenceBundleBuilder
from novafabric.evidence.signing import LocalSigner, generate_keypair


@pytest.fixture
def bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    capsule = (
        CaptureOrchestrator(base_dir=tmp_path / "runs")
        .run(command=[sys.executable, "-c", "print('hi')"])
        .capsule_dir
    )
    private, _public = generate_keypair(tmp_path / "keys")
    return EvidenceBundleBuilder(capsule, LocalSigner(private), tmp_path / "b.zip").build()


def _problems(path: Path) -> list[str]:
    with zipfile.ZipFile(path) as zf:
        return bv.verify_bundle_archive(zf).problems()


def test_a_built_bundle_is_within_the_limits(bundle: Path) -> None:
    assert _problems(bundle) == []


@pytest.mark.parametrize(
    ("limit", "value", "message"),
    [
        ("MAX_DOCUMENT_BYTES", 100, "larger than 100 bytes"),
        ("MAX_DOCUMENT_VALUES", 5, "more than 5 JSON values"),
        ("MAX_TOTAL_ENVELOPE_BYTES", 100, "envelopes hold more than 100 bytes"),
        ("MAX_TOTAL_ENVELOPE_VALUES", 5, "envelopes hold more than 5 JSON values"),
    ],
)
def test_an_envelope_over_a_limit_is_refused(
    bundle: Path, monkeypatch: pytest.MonkeyPatch, limit: str, value: int, message: str
) -> None:
    monkeypatch.setattr(bv, limit, value)
    problems = _problems(bundle)
    assert any(message in p for p in problems), problems


def test_a_manifest_over_the_value_limit_is_refused(
    bundle: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bv, "MAX_MANIFEST_VALUES", 5)
    with pytest.raises(bv.BundleArchiveError, match="more than 5 JSON values"):
        _problems(bundle)


@pytest.mark.parametrize("encoding", ["utf-16", "utf-32-le"])
def test_json_in_another_encoding_is_not_measured_as_utf8(encoding: str) -> None:
    with pytest.raises(ValueError, match="not UTF-8"):
        bv.check_json_size('{"a": 1}'.encode(encoding))


@pytest.mark.parametrize("text", [b'""' * 100, b'"a" ' * 100])
def test_tokens_that_count_nothing_still_end_the_scan(text: bytes) -> None:
    with pytest.raises(ValueError, match="more than 5 JSON values"):
        bv.check_json_size(text, 5)
    assert bv.check_json_size(b'{"a": ["b", "c"]}', 10) == 6


@pytest.mark.parametrize(
    ("limit", "value"), [("MAX_TOTAL_RECORD_BYTES", 10), ("MAX_TOTAL_RECORD_VALUES", 1)]
)
def test_capsule_records_count_toward_a_total(
    bundle: Path, monkeypatch: pytest.MonkeyPatch, limit: str, value: int
) -> None:
    monkeypatch.setattr(bv, limit, value)
    problems = _problems(bundle)
    assert any("capsule records hold more than" in p for p in problems), problems


def test_certificates_read_again_give_the_same_verdict(
    bundle: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bv, "MAX_KEPT_KEY_BYTES", -1)
    assert _problems(bundle) == []


@pytest.mark.parametrize("text", [b"]", b"{}]", b'{"a": 1}}'])
def test_a_bracket_that_was_never_opened_is_refused(text: bytes) -> None:
    with pytest.raises(ValueError, match="unbalanced"):
        bv.check_json_size(text)


def test_tokens_that_hold_no_value_are_charged_to_a_total() -> None:
    assert bv.check_json_size(b'""' * 100) == 50
    assert bv.check_json_size(b'{"a": ["b", "c"]}') == 6  # valid JSON costs its values
