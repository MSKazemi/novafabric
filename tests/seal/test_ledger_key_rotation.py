"""A signed key-rotation record lets the ledger accept lines from the incoming key.

Slice 2 of the ADR draft: ``attestations.jsonl`` is verified against the root key the
ledger started with. A line signed by a key the root has not vouched for is refused. A
rotation record, signed by a key already trusted, vouches for its incoming key. Lines
after it verify with that key. Nothing already signed is rewritten.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.trust.ledger import _anchor as anchor


def _signer(tmp_path: Path, name: str) -> LocalSigner:
    private, _ = generate_keypair(tmp_path / name)
    return LocalSigner(private)


def _capsule(tmp_path: Path) -> Path:
    capsule = tmp_path / "cap"  # run_id is the directory name when no capsule.yaml exists
    capsule.mkdir()
    return capsule


def _write(capsule: Path, *records: dict) -> None:
    (capsule / anchor.ATTESTATION_STREAM).write_text(
        "".join(json.dumps(r, sort_keys=True) + "\n" for r in records)
    )


def _line(signer: LocalSigner, note: str = "x") -> dict:
    return anchor.sign_attestation_line({"run_id": "cap", "note": note}, signer)


def _rotation(outgoing: LocalSigner, incoming: LocalSigner) -> dict:
    return anchor.sign_key_rotation(outgoing, incoming.public_pem, run_id="cap")


def test_lines_of_the_root_key_still_verify(tmp_path: Path) -> None:
    root = _signer(tmp_path, "root")
    capsule = _capsule(tmp_path)
    _write(capsule, _line(root), _line(root, "y"))

    anchor.verify_attestation_lines(capsule, root.public_pem)


def test_a_line_of_the_incoming_key_after_its_rotation_verifies(tmp_path: Path) -> None:
    root, new = _signer(tmp_path, "root"), _signer(tmp_path, "new")
    capsule = _capsule(tmp_path)
    _write(capsule, _line(root), _rotation(root, new), _line(new, "after"))

    anchor.verify_attestation_lines(capsule, root.public_pem)


def test_a_chain_of_two_rotations_verifies(tmp_path: Path) -> None:
    a, b, c = (_signer(tmp_path, n) for n in ("a", "b", "c"))
    capsule = _capsule(tmp_path)
    _write(capsule, _line(a), _rotation(a, b), _line(b), _rotation(b, c), _line(c))

    anchor.verify_attestation_lines(capsule, a.public_pem)


def test_an_incoming_line_without_a_rotation_is_refused(tmp_path: Path) -> None:
    root, new = _signer(tmp_path, "root"), _signer(tmp_path, "new")
    capsule = _capsule(tmp_path)
    _write(capsule, _line(root), _line(new, "no rotation"))

    with pytest.raises(anchor.UnsignedAttestationLineError, match="not signed by this key"):
        anchor.verify_attestation_lines(capsule, root.public_pem)


def test_an_incoming_line_before_its_rotation_is_refused(tmp_path: Path) -> None:
    root, new = _signer(tmp_path, "root"), _signer(tmp_path, "new")
    capsule = _capsule(tmp_path)
    _write(capsule, _line(new, "too early"), _rotation(root, new))

    with pytest.raises(anchor.UnsignedAttestationLineError, match="line 1"):
        anchor.verify_attestation_lines(capsule, root.public_pem)


def test_a_rotation_signed_by_a_stranger_vouches_for_nothing(tmp_path: Path) -> None:
    root, stranger, new = (_signer(tmp_path, n) for n in ("root", "stranger", "new"))
    capsule = _capsule(tmp_path)
    _write(capsule, _rotation(stranger, new), _line(new))

    with pytest.raises(anchor.UnsignedAttestationLineError, match="line 1"):
        anchor.verify_attestation_lines(capsule, root.public_pem)


def test_a_rotation_whose_incoming_key_was_swapped_is_refused(tmp_path: Path) -> None:
    root, new, mallory = (_signer(tmp_path, n) for n in ("root", "new", "mallory"))
    capsule = _capsule(tmp_path)
    record = _rotation(root, new)
    record["incoming_public_pem"] = mallory.public_pem.decode()  # signature no longer covers it
    _write(capsule, record, _line(mallory))

    with pytest.raises(anchor.UnsignedAttestationLineError, match="line 1"):
        anchor.verify_attestation_lines(capsule, root.public_pem)


def test_a_rotation_for_another_capsule_is_refused(tmp_path: Path) -> None:
    root, new = _signer(tmp_path, "root"), _signer(tmp_path, "new")
    capsule = _capsule(tmp_path)
    other = anchor.sign_key_rotation(root, new.public_pem, run_id="elsewhere")
    _write(capsule, other, _line(new))

    with pytest.raises(anchor.UnsignedAttestationLineError, match="another capsule"):
        anchor.verify_attestation_lines(capsule, root.public_pem)


def _anchorable(tmp_path: Path) -> Path:
    capsule = _capsule(tmp_path)
    (capsule / "events.jsonl").write_text('{"event": 1}\n')
    return capsule


def test_a_rotated_capsule_anchors_under_the_operator_root(tmp_path: Path) -> None:
    root, new = _signer(tmp_path, "root"), _signer(tmp_path, "new")
    capsule = _anchorable(tmp_path)
    _write(capsule, _line(root), _rotation(root, new), _line(new, "after"))

    record = anchor.anchor_capsule(capsule, new, root_public_pem=root.public_pem)

    assert record is not None
    assert (capsule / ".ledger" / "checkpoint.json").is_file()


def test_a_self_made_chain_is_refused_when_the_operator_root_differs(tmp_path: Path) -> None:
    operator, attacker = _signer(tmp_path, "operator"), _signer(tmp_path, "attacker")
    capsule = _anchorable(tmp_path)
    _write(capsule, _line(attacker, "forged"))

    with pytest.raises(anchor.UnsignedAttestationLineError, match="not signed by this key"):
        anchor.anchor_capsule(capsule, attacker, root_public_pem=operator.public_pem)
    assert not (capsule / ".ledger").exists()  # refused before anything was written


def test_without_an_operator_root_the_signer_key_is_the_root(tmp_path: Path) -> None:
    # Today's behaviour, kept: no root given means the anchoring key is the root. The
    # operator-held root above is what closes a self-made chain.
    attacker = _signer(tmp_path, "attacker")
    capsule = _anchorable(tmp_path)
    _write(capsule, _line(attacker, "own chain"))

    anchor.anchor_capsule(capsule, attacker)


def test_an_empty_root_file_is_refused_and_writes_nothing(tmp_path: Path) -> None:
    # An empty --root-pubkey must not fall back to the anchoring key as the root.
    attacker = _signer(tmp_path, "attacker")
    capsule = _anchorable(tmp_path)
    _write(capsule, _line(attacker, "own chain"))

    with pytest.raises(ValueError, match="empty"):
        anchor.anchor_capsule(capsule, attacker, root_public_pem=b"")
    assert not (capsule / ".ledger").exists()


def test_a_line_of_a_retired_key_after_its_rotation_is_refused(tmp_path: Path) -> None:
    root, new = _signer(tmp_path, "root"), _signer(tmp_path, "new")
    capsule = _capsule(tmp_path)
    _write(capsule, _line(root, "before"), _rotation(root, new), _line(root, "after"))

    with pytest.raises(anchor.UnsignedAttestationLineError, match="line 3"):
        anchor.verify_attestation_lines(capsule, root.public_pem)


def test_lines_of_a_retired_key_before_its_rotation_stay_valid(tmp_path: Path) -> None:
    root, new = _signer(tmp_path, "root"), _signer(tmp_path, "new")
    capsule = _capsule(tmp_path)
    _write(capsule, _line(root, "before"), _rotation(root, new), _line(new, "after"))

    anchor.verify_attestation_lines(capsule, root.public_pem)


def test_attest_replay_anchor_accepts_the_operator_root(tmp_path: Path) -> None:
    # `evidence attest-replay --anchor --root-pubkey` must accept a rotated capsule.
    import typer

    from novafabric.cli.evidence import _require_anchorable

    root, new = _signer(tmp_path, "root"), _signer(tmp_path, "new")
    capsule = _anchorable(tmp_path)
    _write(capsule, _line(root), _rotation(root, new), _line(new, "after"))

    _require_anchorable(capsule, new, root_public_pem=root.public_pem)  # no exit
    with pytest.raises(typer.Exit):
        _require_anchorable(capsule, new)  # without the root it is refused


def test_a_kept_seal_no_unseal_record_names_is_not_a_carried_seal(tmp_path: Path) -> None:
    import base64

    from novafabric.trust.ledger._seal_binding import carried_seal_ids
    from novafabric.trust.novaseal.capsule_verify import derive_capsule_id

    planted = json.dumps(
        {
            "payloadType": "application/vnd.novafabric.capsule+json",
            "payload": base64.b64encode(b"planted old envelope").decode(),
            "signatures": [],
        }
    ).encode()
    planted_id = derive_capsule_id(planted)
    assert planted_id, "precondition: the planted bytes must have a seal id"
    kept = tmp_path / ".seal.unsealed-20260101T000000Z"
    kept.mkdir()
    (kept / "manifest.dsse").write_bytes(planted)

    assert planted_id not in carried_seal_ids(tmp_path)
