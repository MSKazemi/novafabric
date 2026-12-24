"""A signed key-rotation record lets the ledger accept lines from the incoming key.

``attestations.jsonl`` is verified against the root key the ledger started with. A
rotation record, signed by the current key, hands over to its incoming key and fixes
every byte before it (``prior_sha256``). Only the key in force after the last rotation
signs further lines and checkpoints. Nothing already signed is rewritten.
"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path

import pytest

from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.trust.ledger import _anchor as anchor
from novafabric.trust.ledger._chain import write_chain
from novafabric.trust.ledger._checkpoint import build_checkpoint, sign_checkpoint
from novafabric.trust.ledger._verify import LedgerExit, verify_ledger


def _signer(tmp_path: Path, name: str) -> LocalSigner:
    private, _ = generate_keypair(tmp_path / name)
    return LocalSigner(private)


def _capsule(tmp_path: Path) -> Path:
    capsule = tmp_path / "cap"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: cap\n")
    return capsule


def _serialized(*records: dict) -> bytes:
    return "".join(json.dumps(r, sort_keys=True) + "\n" for r in records).encode()


def _write(capsule: Path, *records: dict) -> None:
    (capsule / anchor.ATTESTATION_STREAM).write_bytes(_serialized(*records))


def _stream(capsule: Path) -> bytes:
    return (capsule / anchor.ATTESTATION_STREAM).read_bytes()


def _line(signer: LocalSigner, note: str = "x") -> dict:
    return anchor.sign_attestation_line({"run_id": "cap", "note": note}, signer)


def _rotation(outgoing: LocalSigner, incoming: LocalSigner, *before: dict) -> dict:
    """The rotation line that follows the lines *before*."""
    return anchor.sign_key_rotation(
        outgoing, incoming.public_pem, run_id="cap", prior=_serialized(*before)
    )


def test_lines_of_the_root_key_still_verify(tmp_path: Path) -> None:
    root = _signer(tmp_path, "root")
    capsule = _capsule(tmp_path)
    _write(capsule, _line(root), _line(root, "y"))

    anchor.verify_attestation_lines(capsule, root.public_pem)


def test_a_line_of_the_incoming_key_after_its_rotation_verifies(tmp_path: Path) -> None:
    root, new = _signer(tmp_path, "root"), _signer(tmp_path, "new")
    capsule = _capsule(tmp_path)
    _write(capsule, _line(root), _rotation(root, new, _line(root)), _line(new, "after"))

    anchor.verify_attestation_lines(capsule, root.public_pem)


def test_a_chain_of_two_rotations_verifies(tmp_path: Path) -> None:
    a, b, c = (_signer(tmp_path, n) for n in ("a", "b", "c"))
    capsule = _capsule(tmp_path)
    first = [_line(a), _rotation(a, b, _line(a)), _line(b)]
    _write(capsule, *first, _rotation(b, c, *first), _line(c))

    history = anchor.verify_attestation_lines(capsule, a.public_pem)

    assert history.current == c.public_pem
    assert history.rotations == 2


def test_an_incoming_line_without_a_rotation_is_refused(tmp_path: Path) -> None:
    root, new = _signer(tmp_path, "root"), _signer(tmp_path, "new")
    capsule = _capsule(tmp_path)
    _write(capsule, _line(root), _line(new, "no rotation"))

    with pytest.raises(anchor.UnsignedAttestationLineError, match="not signed by this key"):
        anchor.verify_attestation_lines(capsule, root.public_pem)


def test_an_incoming_line_before_its_rotation_is_refused(tmp_path: Path) -> None:
    root, new = _signer(tmp_path, "root"), _signer(tmp_path, "new")
    capsule = _capsule(tmp_path)
    _write(capsule, _line(new, "too early"), _rotation(root, new, _line(new, "too early")))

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
    other = anchor.sign_key_rotation(root, new.public_pem, run_id="elsewhere", prior=b"")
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
    _write(capsule, _line(root), _rotation(root, new, _line(root)), _line(new, "after"))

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
    before = _line(root, "before")
    _write(capsule, before, _rotation(root, new, before), _line(root, "after"))

    with pytest.raises(anchor.UnsignedAttestationLineError, match="line 3"):
        anchor.verify_attestation_lines(capsule, root.public_pem)


def test_lines_of_a_retired_key_before_its_rotation_stay_valid(tmp_path: Path) -> None:
    root, new = _signer(tmp_path, "root"), _signer(tmp_path, "new")
    capsule = _capsule(tmp_path)
    before = _line(root, "before")
    _write(capsule, before, _rotation(root, new, before), _line(new, "after"))

    anchor.verify_attestation_lines(capsule, root.public_pem)


def test_attest_replay_anchor_accepts_the_operator_root(tmp_path: Path) -> None:
    # `evidence attest-replay --anchor --root-pubkey` must accept a rotated capsule.
    import typer

    from novafabric.cli.evidence import _require_anchorable

    root, new = _signer(tmp_path, "root"), _signer(tmp_path, "new")
    capsule = _anchorable(tmp_path)
    _write(capsule, _line(root), _rotation(root, new, _line(root)), _line(new, "after"))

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


# ── only the current key signs ───────────────────────────────────────────────


def _rotated(tmp_path: Path) -> tuple[Path, LocalSigner, LocalSigner]:
    """A capsule with two lines of the old key, a rotation, and one line of the new key."""
    old, new = _signer(tmp_path, "old"), _signer(tmp_path, "new")
    capsule = _anchorable(tmp_path)
    before = [_line(old, "1"), _line(old, "2")]
    _write(capsule, *before, _rotation(old, new, *before), _line(new, "3"))
    return capsule, old, new


def _forge_checkpoint(capsule: Path, signer: LocalSigner) -> None:
    """What anyone holding *signer* can do without ``nova``: chain every stream and sign."""
    for stream in anchor.discover_jsonl_streams(capsule):
        write_chain(capsule, stream)
    record = build_checkpoint(
        capsule, node_id="x", epoch=0, epoch_pubkey=signer.public_pem.decode()
    )
    sign_checkpoint(record, signer, capsule_dir=capsule)


@pytest.mark.parametrize("who", ["retired", "stranger"])
def test_only_the_current_key_anchors_under_the_root(who: str, tmp_path: Path) -> None:
    capsule, old, _new = _rotated(tmp_path)
    signer = old if who == "retired" else _signer(tmp_path, "stranger")

    with pytest.raises(anchor.NotCurrentKeyError):
        anchor.anchor_capsule(capsule, signer, root_public_pem=old.public_pem)

    assert not (capsule / ".ledger").exists()


@pytest.mark.parametrize("who", ["retired", "stranger"])
def test_verify_from_the_root_refuses_a_checkpoint_of_another_key(
    who: str, tmp_path: Path
) -> None:
    capsule, old, _new = _rotated(tmp_path)
    signer = old if who == "retired" else _signer(tmp_path, "stranger")
    _forge_checkpoint(capsule, signer)

    verdict = verify_ledger(capsule, root_public_pem=old.public_pem)

    assert verdict.exit is LedgerExit.BAD_SIGNATURE, verdict.reasons


def test_a_rotation_stripped_by_the_old_key_passes_the_root_and_fails_the_pin(
    tmp_path: Path,
) -> None:
    capsule, old, new = _rotated(tmp_path)
    _write(capsule, _line(old, "forged"))
    anchor.anchor_capsule(capsule, old, root_public_pem=old.public_pem)

    # The documented limit: the root alone cannot know that a rotation existed.
    assert verify_ledger(capsule, root_public_pem=old.public_pem).ok
    pinned = verify_ledger(
        capsule, root_public_pem=old.public_pem, pinned_public_pem=new.public_pem
    )

    assert pinned.exit is LedgerExit.BAD_SIGNATURE
    assert "not the pinned" in pinned.reasons[0]


@pytest.mark.parametrize("how", ["dropped", "reordered", "duplicated"])
def test_the_incoming_key_cannot_change_the_lines_before_its_rotation(
    how: str, tmp_path: Path
) -> None:
    old, new = _signer(tmp_path, "old"), _signer(tmp_path, "new")
    capsule = _anchorable(tmp_path)
    one, two = _line(old, "1"), _line(old, "2")
    changed = {"dropped": [two], "reordered": [two, one], "duplicated": [one, two, one]}[how]
    _write(capsule, *changed, _rotation(old, new, one, two), _line(new, "3"))

    with pytest.raises(anchor.UnsignedAttestationLineError, match="prior_sha256"):
        anchor.anchor_capsule(capsule, new, root_public_pem=old.public_pem)
    assert not (capsule / ".ledger").exists()

    _forge_checkpoint(capsule, new)
    verdict = verify_ledger(capsule, root_public_pem=old.public_pem)
    assert verdict.exit is LedgerExit.TAMPER
    assert "prior_sha256" in verdict.reasons[0]


def test_a_rotation_line_without_prior_sha256_is_refused(tmp_path: Path) -> None:
    # Releases before this one could write such a line through the library.
    old, new = _signer(tmp_path, "old"), _signer(tmp_path, "new")
    capsule = _capsule(tmp_path)
    record = {
        "run_id": "cap",
        "type": anchor.KEY_ROTATION_TYPE,
        "incoming_public_pem": new.public_pem.decode(),
    }
    _write(capsule, anchor.sign_attestation_line(record, old))

    with pytest.raises(anchor.UnsignedAttestationLineError, match="without prior_sha256"):
        anchor.verify_attestation_lines(capsule, old.public_pem)


def test_a_rotation_back_to_a_used_key_is_refused(tmp_path: Path) -> None:
    old, new = _signer(tmp_path, "old"), _signer(tmp_path, "new")
    capsule = _capsule(tmp_path)
    first = _rotation(old, new)
    _write(capsule, first, _rotation(new, old, first))

    with pytest.raises(anchor.UnsignedAttestationLineError, match="already used"):
        anchor.verify_attestation_lines(capsule, old.public_pem)


def test_a_rotation_to_something_that_is_not_a_key_is_refused(tmp_path: Path) -> None:
    old = _signer(tmp_path, "old")
    capsule = _capsule(tmp_path)
    _write(capsule, anchor.sign_key_rotation(old, b"not a key", run_id="cap", prior=b""))

    with pytest.raises(anchor.UnsignedAttestationLineError, match="Ed25519"):
        anchor.verify_attestation_lines(capsule, old.public_pem)


def test_a_pin_needs_a_root(tmp_path: Path) -> None:
    capsule, _old, new = _rotated(tmp_path)

    with pytest.raises(ValueError, match="root"):
        verify_ledger(capsule, pinned_public_pem=new.public_pem)


def test_without_a_root_the_first_key_still_anchors_a_rotated_stream(tmp_path: Path) -> None:
    # Unchanged behaviour: retirement is enforced only against an operator root.
    capsule, old, _new = _rotated(tmp_path)

    anchor.anchor_capsule(capsule, old)


# ── rotating ─────────────────────────────────────────────────────────────────


def test_rotate_key_twice_and_verify_from_the_first_root(tmp_path: Path) -> None:
    a, b, c = (_signer(tmp_path, n) for n in ("a", "b", "c"))
    capsule = _anchorable(tmp_path)
    _write(capsule, _line(a))

    assert anchor.rotate_key(capsule, a, b.public_pem, root_public_pem=a.public_pem) is True
    anchor.anchor_capsule(capsule, b, root_public_pem=a.public_pem)
    assert anchor.rotate_key(capsule, b, c.public_pem, root_public_pem=a.public_pem) is True
    anchor.anchor_capsule(capsule, c, root_public_pem=a.public_pem)

    verdict = verify_ledger(capsule, root_public_pem=a.public_pem, pinned_public_pem=c.public_pem)
    assert verdict.ok, verdict.reasons
    assert verdict.rotations == 2


def test_rotate_key_after_a_stopped_run_appends_no_second_line(tmp_path: Path) -> None:
    old, new = _signer(tmp_path, "old"), _signer(tmp_path, "new")
    capsule = _anchorable(tmp_path)
    assert anchor.rotate_key(capsule, old, new.public_pem, root_public_pem=old.public_pem)
    after_first = _stream(capsule)

    assert not anchor.rotate_key(capsule, old, new.public_pem, root_public_pem=old.public_pem)

    assert _stream(capsule) == after_first


def test_rotate_key_on_a_stream_without_a_final_newline(tmp_path: Path) -> None:
    old, new = _signer(tmp_path, "old"), _signer(tmp_path, "new")
    capsule = _anchorable(tmp_path)
    (capsule / anchor.ATTESTATION_STREAM).write_bytes(_serialized(_line(old)).rstrip(b"\n"))

    anchor.rotate_key(capsule, old, new.public_pem, root_public_pem=old.public_pem)

    assert anchor.verify_attestation_lines(capsule, old.public_pem).current == new.public_pem


@pytest.mark.parametrize("why", ["not-current", "same-key", "used-key", "wrong-root"])
def test_a_refused_rotation_writes_nothing(why: str, tmp_path: Path) -> None:
    a, b, c = (_signer(tmp_path, n) for n in ("a", "b", "c"))
    capsule = _anchorable(tmp_path)
    _write(capsule, _line(a))
    anchor.rotate_key(capsule, a, b.public_pem, root_public_pem=a.public_pem)
    before = _stream(capsule)
    outgoing, incoming, root = {
        "not-current": (c, b, a),
        "same-key": (b, b, a),
        "used-key": (b, a, a),
        "wrong-root": (b, c, c),
    }[why]

    with pytest.raises(ValueError):
        anchor.rotate_key(
            capsule, outgoing, incoming.public_pem, root_public_pem=root.public_pem
        )

    assert _stream(capsule) == before
    assert not (capsule / ".ledger").exists()


def test_the_line_is_built_and_written_under_the_stream_lock(tmp_path: Path) -> None:
    # prior_sha256 covers what the builder read: no other append may land in between.
    fcntl = pytest.importorskip("fcntl")
    capsule = _capsule(tmp_path)
    seen: list[bytes] = []

    def _make(data: bytes) -> dict:
        with (capsule / anchor.ATTESTATION_STREAM).open("rb") as other:
            with pytest.raises(BlockingIOError):
                fcntl.flock(other.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        seen.append(data)
        return {"n": 1}

    anchor.append_attestation_line(capsule, _make, operation="test")

    assert seen == [b""]


def test_no_line_is_appended_after_the_signer_was_rotated_away(tmp_path: Path) -> None:
    # A rotation that lands while attest-replay is replaying: the old key's line would
    # never verify, so it must not be written.
    from novafabric.cli.evidence import _anchor_attestation

    capsule, old, _new = _rotated(tmp_path)
    before = _stream(capsule)
    attestation = tmp_path / "attestation.json"
    attestation.write_text("{}")

    with pytest.raises(anchor.NotCurrentKeyError):
        _anchor_attestation(capsule, attestation, old)

    assert _stream(capsule) == before


def test_attest_replay_without_a_root_refuses_a_retired_key(tmp_path: Path) -> None:
    import typer

    from novafabric.cli.evidence import _require_anchorable

    capsule, old, _new = _rotated(tmp_path)

    with pytest.raises(typer.Exit):
        _require_anchorable(capsule, old)


# ── lines the checkpoint says nothing about ──────────────────────────────────


@pytest.mark.parametrize("anchored_with_root", [False, True])
def test_lines_with_no_head_in_the_checkpoint_fail_from_the_root(
    anchored_with_root: bool, tmp_path: Path
) -> None:
    # A retired key writes the whole stream after the anchor: a line of its own, and a
    # rotation to the key that signed the checkpoint.
    old, new = _signer(tmp_path, "old"), _signer(tmp_path, "new")
    capsule = _anchorable(tmp_path)
    signer = old if anchored_with_root else new
    root = signer.public_pem if anchored_with_root else None
    anchor.anchor_capsule(capsule, signer, root_public_pem=root)
    forged = _line(old, "forged")
    if anchored_with_root:
        _write(capsule, forged)
    else:
        _write(capsule, forged, _rotation(old, new, forged))

    verdict = verify_ledger(
        capsule, root_public_pem=old.public_pem, pinned_public_pem=signer.public_pem
    )

    assert verdict.exit is LedgerExit.TAMPER, verdict.reasons
    assert "signs no head" in verdict.reasons[0]


def test_blank_lines_need_no_head_in_the_checkpoint(tmp_path: Path) -> None:
    key = _signer(tmp_path, "key")
    capsule = _anchorable(tmp_path)
    anchor.anchor_capsule(capsule, key, root_public_pem=key.public_pem)
    (capsule / anchor.ATTESTATION_STREAM).write_bytes(b"\n \n")

    verdict = verify_ledger(capsule, root_public_pem=key.public_pem)

    assert verdict.ok, verdict.reasons


# ── the keyid is the key's, not the file's ───────────────────────────────────


@pytest.mark.parametrize("spelling", ["crlf", "trailing-blank-line", "leading-text"])
def test_the_current_keyid_does_not_depend_on_how_the_root_file_is_written(
    spelling: str, tmp_path: Path
) -> None:
    key = _signer(tmp_path, "key")
    pem = key.public_pem
    spelled = {
        "crlf": pem.replace(b"\n", b"\r\n"),
        "trailing-blank-line": pem + b"\n\n",
        "leading-text": b"the first key\n" + pem,
    }[spelling]
    capsule = _anchorable(tmp_path)

    history = anchor.verify_attestation_lines(capsule, spelled)

    assert history.current_keyid == key.keyid


# ── lines are bound to the manifest run_id ───────────────────────────────────


def _renamed(tmp_path: Path) -> Path:
    """A capsule whose directory no longer carries its run_id (``cap``)."""
    renamed = tmp_path / "renamed"
    _capsule(tmp_path).rename(renamed)
    return renamed


def test_a_line_written_by_a_released_version_in_a_renamed_directory_verifies(
    tmp_path: Path,
) -> None:
    # Released versions signed the directory name; such a line must keep verifying.
    key = _signer(tmp_path, "key")
    capsule = _renamed(tmp_path)
    _write(capsule, anchor.sign_attestation_line({"run_id": "renamed"}, key), _line(key))

    anchor.verify_attestation_lines(capsule, key.public_pem)


@pytest.mark.parametrize("which", ["the-rotation", "a-line-after-it"])
def test_from_a_rotation_on_the_directory_name_is_not_enough(
    which: str, tmp_path: Path
) -> None:
    old, new = _signer(tmp_path, "old"), _signer(tmp_path, "new")
    capsule = _renamed(tmp_path)
    if which == "the-rotation":
        rotation = anchor.sign_key_rotation(old, new.public_pem, run_id="renamed", prior=b"")
        _write(capsule, rotation)
    else:
        line = anchor.sign_attestation_line({"run_id": "renamed"}, new)
        _write(capsule, _rotation(old, new), line)

    with pytest.raises(anchor.UnsignedAttestationLineError, match="another capsule"):
        anchor.verify_attestation_lines(capsule, old.public_pem)


def test_a_rotation_in_a_renamed_directory_signs_the_manifest_run_id(tmp_path: Path) -> None:
    old, new = _signer(tmp_path, "old"), _signer(tmp_path, "new")
    capsule = _renamed(tmp_path)

    anchor.rotate_key(capsule, old, new.public_pem, root_public_pem=old.public_pem)

    assert json.loads(_stream(capsule))["run_id"] == "cap"
    assert anchor.verify_attestation_lines(capsule, old.public_pem).rotations == 1


def test_a_capsule_without_a_run_id_is_not_rotated(tmp_path: Path) -> None:
    old, new = _signer(tmp_path, "old"), _signer(tmp_path, "new")
    capsule = _capsule(tmp_path)
    (capsule / "capsule.yaml").unlink()

    with pytest.raises(ValueError, match="run_id"):
        anchor.rotate_key(capsule, old, new.public_pem, root_public_pem=old.public_pem)

    assert not (capsule / anchor.ATTESTATION_STREAM).exists()


def _anchored_by(tmp_path: Path, signer: LocalSigner) -> Path:
    capsule = _anchorable(tmp_path)
    anchor.anchor_capsule(capsule, signer)
    return capsule


@pytest.mark.parametrize("anchored", [False, True], ids=["before-anchor", "after-anchor"])
def test_a_truncated_rotation_line_is_refused_and_never_restarts_trust(
    anchored: bool, tmp_path: Path
) -> None:
    old, new = _signer(tmp_path, "old"), _signer(tmp_path, "new")
    capsule = _anchored_by(tmp_path, old)
    anchor.rotate_key(capsule, old, new.public_pem, root_public_pem=old.public_pem)
    if anchored:
        anchor.anchor_capsule(capsule, new, root_public_pem=old.public_pem)
    whole = _stream(capsule)

    # Up to the closing brace: only the final newline can go without losing the record.
    for size in (1, len(whole) // 2, len(whole) - 2):
        (capsule / anchor.ATTESTATION_STREAM).write_bytes(whole[:size])

        verdict = verify_ledger(capsule, root_public_pem=old.public_pem)
        assert verdict.exit == LedgerExit.TAMPER, size
        for signer in (old, new):
            with pytest.raises(anchor.UnsignedAttestationLineError):
                anchor.anchor_capsule(capsule, signer, root_public_pem=old.public_pem)
        with pytest.raises(anchor.UnsignedAttestationLineError):
            anchor.rotate_key(capsule, old, new.public_pem, root_public_pem=old.public_pem)
        assert _stream(capsule) == whole[:size]


def test_a_rotation_write_that_fails_part_way_leaves_the_ledger_verifiable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, new = _signer(tmp_path, "old"), _signer(tmp_path, "new")
    capsule = _anchored_by(tmp_path, old)
    real_write = os.write
    stored: list[int] = []

    def _disk_full(fd: int, data: bytes) -> int:
        if stored:
            raise OSError(errno.ENOSPC, "No space left on device")
        stored.append(real_write(fd, bytes(data)[:40]))
        return stored[0]

    with monkeypatch.context() as patched:
        patched.setattr(os, "write", _disk_full)
        with pytest.raises(OSError, match="No space left"):
            anchor.rotate_key(capsule, old, new.public_pem, root_public_pem=old.public_pem)

    assert stored == [40]
    assert _stream(capsule) == b""
    assert verify_ledger(capsule, root_public_pem=old.public_pem).ok

    assert anchor.rotate_key(capsule, old, new.public_pem, root_public_pem=old.public_pem)
    anchor.anchor_capsule(capsule, new, root_public_pem=old.public_pem)
    assert verify_ledger(
        capsule, root_public_pem=old.public_pem, pinned_public_pem=new.public_pem
    ).ok


def test_a_rotation_killed_mid_write_recovers_once_the_partial_line_is_removed(
    tmp_path: Path,
) -> None:
    old, new = _signer(tmp_path, "old"), _signer(tmp_path, "new")
    capsule = _anchorable(tmp_path)
    _write(capsule, _line(old))
    anchor.anchor_capsule(capsule, old)
    signed = _stream(capsule)
    anchor.rotate_key(capsule, old, new.public_pem, root_public_pem=old.public_pem)
    stream = capsule / anchor.ATTESTATION_STREAM
    stream.write_bytes(_stream(capsule)[: len(signed) + 60])
    assert not verify_ledger(capsule, root_public_pem=old.public_pem).ok

    stream.write_bytes(signed)

    assert verify_ledger(capsule, root_public_pem=old.public_pem).ok
    assert anchor.rotate_key(capsule, old, new.public_pem, root_public_pem=old.public_pem)
    anchor.anchor_capsule(capsule, new, root_public_pem=old.public_pem)
    assert verify_ledger(
        capsule, root_public_pem=old.public_pem, pinned_public_pem=new.public_pem
    ).ok
