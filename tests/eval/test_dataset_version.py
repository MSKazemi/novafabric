"""Dataset-version chain integrity (ADR-0154 D4 / NF-226)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from novafabric.eval.integrity.dataset_version import (
    HONESTY_LINE,
    MAX_ENTRIES,
    ChainError,
    DatasetVersionEntry,
    entry_signing_bytes,
    parse_chain,
    sign_entry,
    verify_chain,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "dataset-version"


def _entry(
    version: str,
    supersedes: str | None,
    *,
    split: str = "1",
    dataset: str = "a",
    at: str = "2026-10-01T00:00:00Z",
) -> DatasetVersionEntry:
    return DatasetVersionEntry(
        version=version,
        dataset_hash="sha256:" + dataset * 64,
        split_hash="sha256:" + split * 64,
        supersedes=supersedes,
        effective_at=at,
    )


def _line() -> list[DatasetVersionEntry]:
    return [
        _entry("v1", None, split="1", dataset="a", at="2026-10-01T00:00:00Z"),
        _entry("v2", "v1", split="2", dataset="b", at="2026-11-01T00:00:00Z"),
        _entry("v3", "v2", split="3", dataset="c", at="2026-12-01T00:00:00Z"),
    ]


def _codes(entries: list[DatasetVersionEntry], **kwargs: object) -> list[str]:
    report = verify_chain(entries, **kwargs)  # type: ignore[arg-type]
    return [f.code for f in report.findings]


# ------------------------------------------------------------------- golden fixtures


class TestGoldenFixtures:
    def test_valid_chain_is_unverified_without_a_key(self) -> None:
        entries = parse_chain((FIXTURES / "valid" / "chain.json").read_bytes())
        report = verify_chain(entries, ref="v2")
        assert report.findings == []
        assert report.status == "unverified"
        assert report.signatures_checked is False
        assert report.head == "v3"
        assert report.resolved_index == 1
        assert report.superseded_by == "v3"

    def test_split_swap_fixture_is_flagged(self) -> None:
        entries = parse_chain((FIXTURES / "split-swap" / "chain.json").read_bytes())
        report = verify_chain(entries)
        assert report.status == "failed"
        assert [f.code for f in report.findings] == ["split_swap"]
        finding = report.findings[0]
        assert finding.entry_index == 3
        assert finding.version == "v2"
        assert "sha256:" + "2" * 64 in finding.detail
        assert "sha256:" + "9" * 64 in finding.detail
        assert report.head is None

    def test_split_swap_makes_the_ref_ambiguous(self) -> None:
        entries = parse_chain((FIXTURES / "split-swap" / "chain.json").read_bytes())
        report = verify_chain(entries, ref="v2")
        assert "ref_ambiguous" in [f.code for f in report.findings]
        assert report.resolved_index is None

    def test_malformed_fixture_is_refused(self) -> None:
        with pytest.raises(ChainError, match="entry 0 is invalid"):
            parse_chain((FIXTURES / "malformed" / "chain.json").read_bytes())


# ---------------------------------------------------------------------- parsing


class TestParse:
    def test_not_json(self) -> None:
        with pytest.raises(ChainError, match="not valid JSON"):
            parse_chain(b"[{")

    def test_not_an_array(self) -> None:
        with pytest.raises(ChainError, match="JSON array"):
            parse_chain(b'{"entries": []}')

    def test_entry_not_an_object(self) -> None:
        with pytest.raises(ChainError, match="entry 0 is not a JSON object"):
            parse_chain(b'["v1"]')

    def test_duplicate_keys_are_refused(self) -> None:
        raw = (
            '[{"version": "v1", "dataset_hash": "sha256:' + "a" * 64 + '", '
            '"split_hash": "sha256:' + "1" * 64 + '", '
            '"split_hash": "sha256:' + "2" * 64 + '", '
            '"supersedes": null, "effective_at": "2026-10-01T00:00:00Z"}]'
        )
        with pytest.raises(ChainError, match="duplicate JSON key 'split_hash'"):
            parse_chain(raw)

    def test_unknown_field_is_refused(self) -> None:
        item = _entry("v1", None).model_dump(mode="json")
        item["note"] = "extra"
        with pytest.raises(ChainError, match="entry 0 is invalid"):
            parse_chain(json.dumps([item]))

    @pytest.mark.parametrize("bad", ["2026-10-01", "2026-10-01T00:00:00", "yesterday"])
    def test_effective_at_needs_an_offset(self, bad: str) -> None:
        item = _entry("v1", None).model_dump(mode="json")
        item["effective_at"] = bad
        with pytest.raises(ChainError, match="effective_at"):
            parse_chain(json.dumps([item]))

    def test_uppercase_hex_is_refused(self) -> None:
        item = _entry("v1", None).model_dump(mode="json")
        item["split_hash"] = "sha256:" + "A" * 64
        with pytest.raises(ChainError):
            parse_chain(json.dumps([item]))

    def test_too_many_entries_are_refused(self) -> None:
        with pytest.raises(ChainError, match="at most"):
            parse_chain(json.dumps([{}] * (MAX_ENTRIES + 1)))

    def test_round_trip(self) -> None:
        raw = json.dumps([e.model_dump(mode="json") for e in _line()])
        assert parse_chain(raw) == _line()


# ----------------------------------------------------------------------- checks


class TestChecks:
    def test_clean_line_has_no_findings(self) -> None:
        assert _codes(_line()) == []

    def test_empty_chain_fails(self) -> None:
        report = verify_chain([])
        assert report.status == "failed"
        assert [f.code for f in report.findings] == ["empty_chain"]

    def test_dataset_swap(self) -> None:
        entries = [*_line(), _entry("v3", "v3", split="3", dataset="d", at="2026-12-02T00:00:00Z")]
        assert "dataset_swap" in _codes(entries)

    def test_duplicate_version(self) -> None:
        entries = [_entry("v1", None), _entry("v1", None)]
        codes = _codes(entries)
        assert "duplicate_version" in codes
        assert "multiple_roots" in codes

    def test_multiple_roots(self) -> None:
        entries = [_entry("v1", None), _entry("w1", None, split="2")]
        assert _codes(entries) == ["multiple_roots"]

    def test_link_to_an_unknown_version_is_broken(self) -> None:
        entries = [_entry("v1", None), _entry("v2", "v9", split="2")]
        assert _codes(entries) == ["broken_link"]

    def test_link_to_a_later_version_is_broken(self) -> None:
        entries = [_entry("v1", None), _entry("v2", "v3", split="2"), _entry("v3", "v1", split="3")]
        assert _codes(entries) == ["broken_link"]

    def test_first_entry_with_a_link_is_broken(self) -> None:
        assert _codes([_entry("v2", "v1")]) == ["broken_link"]

    def test_fork(self) -> None:
        entries = [
            _entry("v1", None),
            _entry("v2", "v1", split="2"),
            _entry("v2b", "v1", split="3"),
        ]
        report = verify_chain(entries)
        assert [f.code for f in report.findings] == ["fork"]
        assert report.head is None

    def test_effective_at_going_backwards(self) -> None:
        entries = [
            _entry("v1", None, at="2026-11-01T00:00:00Z"),
            _entry("v2", "v1", split="2", at="2026-10-01T00:00:00Z"),
        ]
        assert _codes(entries) == ["effective_at_out_of_order"]

    def test_offsets_are_compared_as_instants(self) -> None:
        entries = [
            _entry("v1", None, at="2026-10-01T10:00:00+02:00"),  # 08:00 UTC
            _entry("v2", "v1", split="2", at="2026-10-01T09:00:00Z"),
        ]
        assert _codes(entries) == []

    def test_ref_unresolved(self) -> None:
        report = verify_chain(_line(), ref="v9")
        assert [f.code for f in report.findings] == ["ref_unresolved"]
        assert report.status == "failed"

    def test_ref_to_the_head_has_no_successor(self) -> None:
        report = verify_chain(_line(), ref="v3")
        assert report.resolved_index == 2
        assert report.superseded_by is None


# ------------------------------------------------------------------- signatures


class TestSignatures:
    def test_signed_line_verifies(self) -> None:
        key = Ed25519PrivateKey.generate()
        entries = [sign_entry(e, key, "signer-1") for e in _line()]
        report = verify_chain(entries, ref="v3", public_key=key.public_key())
        assert report.findings == []
        assert report.status == "verified"
        assert report.signatures_checked is True

    def test_signature_survives_a_json_round_trip(self) -> None:
        key = Ed25519PrivateKey.generate()
        entries = [sign_entry(e, key, "signer-1") for e in _line()]
        raw = json.dumps([e.model_dump(mode="json") for e in entries])
        report = verify_chain(parse_chain(raw), public_key=key.public_key())
        assert report.status == "verified"

    def test_unsigned_entry_fails_when_a_key_is_given(self) -> None:
        key = Ed25519PrivateKey.generate()
        entries = _line()
        entries[0] = sign_entry(entries[0], key, "signer-1")
        entries[2] = sign_entry(entries[2], key, "signer-1")
        report = verify_chain(entries, public_key=key.public_key())
        assert [(f.code, f.entry_index) for f in report.findings] == [("unsigned_entry", 1)]
        assert report.status == "failed"

    def test_a_tampered_split_hash_breaks_the_signature(self) -> None:
        key = Ed25519PrivateKey.generate()
        entries = [sign_entry(e, key, "signer-1") for e in _line()]
        entries[1] = entries[1].model_copy(update={"split_hash": "sha256:" + "8" * 64})
        report = verify_chain(entries, public_key=key.public_key())
        assert [(f.code, f.entry_index) for f in report.findings] == [("bad_signature", 1)]

    def test_another_key_does_not_verify(self) -> None:
        signer, other = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
        entries = [sign_entry(e, signer, "signer-1") for e in _line()]
        codes = _codes(entries, public_key=other.public_key())
        assert codes == ["bad_signature"] * 3

    def test_garbage_signature_value_is_bad_not_a_crash(self) -> None:
        key = Ed25519PrivateKey.generate()
        entry = sign_entry(_line()[0], key, "signer-1")
        assert entry.sig is not None
        broken = entry.model_copy(
            update={"sig": entry.sig.model_copy(update={"value": "!!not-base64!!"})}
        )
        assert _codes([broken], public_key=key.public_key()) == ["bad_signature"]

    def test_signed_chain_without_a_key_is_unverified_not_verified(self) -> None:
        key = Ed25519PrivateKey.generate()
        entries = [sign_entry(e, key, "signer-1") for e in _line()]
        report = verify_chain(entries)
        assert report.status == "unverified"
        assert report.signatures_checked is False

    def test_signing_bytes_exclude_the_signature_and_sort_keys(self) -> None:
        key = Ed25519PrivateKey.generate()
        plain = _line()[0]
        signed = sign_entry(plain, key, "signer-1")
        assert entry_signing_bytes(signed) == entry_signing_bytes(plain)
        text = entry_signing_bytes(plain).decode()
        assert "sig" not in json.loads(text)
        assert text.startswith('{"dataset_hash":')


def test_report_carries_the_honesty_line() -> None:
    dumped = verify_chain(_line()).model_dump(mode="json")
    assert dumped["honesty_line"] == HONESTY_LINE
