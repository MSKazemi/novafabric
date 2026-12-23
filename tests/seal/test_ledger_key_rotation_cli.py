"""``nova ledger anchor --rotate-from`` and ``nova ledger verify --root-pubkey``."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from novafabric.capsule._unseal import unseal_capsule
from novafabric.cli import ledger as ledger_cli
from novafabric.cli.main import app
from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.trust.ledger._anchor import sign_attestation_line

from .test_ledger_key_rotation import _forge_checkpoint
from .test_uncovered_evidence import _captured, _isolated, _seal, runner

__all__ = ["_isolated"]

STREAM = "attestations.jsonl"


def _keys(tmp_path: Path, *names: str) -> list[tuple[str, str]]:
    """(private, public) PEM paths per name."""
    pairs = []
    for name in names:
        private, public = generate_keypair(tmp_path / name)
        pairs.append((str(private), str(public)))
    return pairs


def _state(capsule: Path) -> dict[str, bytes]:
    return {
        p.relative_to(capsule).as_posix(): p.read_bytes()
        for p in sorted(capsule.rglob("*"))
        if p.is_file()
    }


def _ledger(*args: str) -> tuple[int, str]:
    result = runner.invoke(app, ["ledger", *args], terminal_width=400)
    return result.exit_code, " ".join(result.output.split())


def _rotate(capsule: Path, old: str, new: str, *more: str) -> tuple[int, str]:
    return _ledger("anchor", str(capsule), "--key", new, "--rotate-from", old, *more)


def _verify(capsule: Path, *args: str) -> tuple[int, str]:
    return _ledger("verify", str(capsule), *args)


def _attest_anchor(capsule: Path, key: str, tmp_path: Path, *more: str) -> tuple[int, str]:
    result = runner.invoke(
        app,
        [
            "evidence", "attest-replay", str(capsule), "--key", key, "--anchor",
            "--output-dir", str(tmp_path / "replays"), "-o", str(tmp_path / "att.json"),
            *more,
        ],
        terminal_width=400,
    )
    return result.exit_code, " ".join(result.output.split())


def _rotation_lines(capsule: Path) -> int:
    lines = (capsule / STREAM).read_text().splitlines()
    return sum(json.loads(line).get("type") == "key_rotation" for line in lines)


def _anchored(tmp_path: Path, key: str) -> Path:
    capsule = _captured(tmp_path)
    code, output = _ledger("anchor", str(capsule), "--key", key)
    assert code == 0, output
    return capsule


def test_rotate_then_verify_from_the_root(tmp_path: Path) -> None:
    (old, old_pub), (new, new_pub) = _keys(tmp_path, "old", "new")
    capsule = _anchored(tmp_path, old)

    code, output = _rotate(capsule, old, new, "--root-pubkey", old_pub)

    assert code == 0, output
    assert "Rotation line appended" in output
    code, output = _verify(capsule, "--root-pubkey", old_pub)
    assert code == 0, output
    assert "after 1 rotation(s)" in output
    assert "is not detected" in output  # the root alone does not catch stripping
    code, output = _verify(capsule, "--root-pubkey", old_pub, "--pubkey", new_pub)
    assert code == 0, output
    assert "--pubkey is the current key" in output
    assert _verify(capsule, "--root-pubkey", old_pub, "--pubkey", old_pub)[0] == 6
    assert _verify(capsule, "--pubkey", new_pub)[0] == 0
    assert _verify(capsule, "--pubkey", old_pub)[0] == 6


def test_after_a_rotation_only_the_new_key_signs(tmp_path: Path) -> None:
    (old, old_pub), (new, new_pub) = _keys(tmp_path, "old", "new")
    capsule = _anchored(tmp_path, old)
    assert _rotate(capsule, old, new, "--root-pubkey", old_pub)[0] == 0
    code, output = _attest_anchor(capsule, new, tmp_path, "--root-pubkey", old_pub)
    assert code == 0, output
    before = _state(capsule)

    for more in ((), ("--root-pubkey", old_pub)):
        code, output = _attest_anchor(capsule, old, tmp_path, *more)
        assert code == 1, output
    code, output = _ledger("anchor", str(capsule), "--key", old, "--root-pubkey", old_pub)
    assert code == 1, output
    assert "not the current key" in output

    assert _state(capsule) == before
    assert _verify(capsule, "--root-pubkey", old_pub, "--pubkey", new_pub)[0] == 0


def test_without_a_root_a_retired_key_anchors_with_a_warning(tmp_path: Path) -> None:
    (old, old_pub), (new, _new_pub) = _keys(tmp_path, "old", "new")
    capsule = _anchored(tmp_path, old)
    assert _rotate(capsule, old, new, "--root-pubkey", old_pub)[0] == 0

    result = runner.invoke(app, ["ledger", "anchor", str(capsule), "--key", old])

    assert result.exit_code == 0, result.output
    assert "rotates away from this --key" in result.stderr
    assert _verify(capsule, "--root-pubkey", old_pub)[0] == 6


def test_every_rotation_needs_the_root(tmp_path: Path) -> None:
    (a, a_pub), (b, _b_pub), (c, c_pub) = _keys(tmp_path, "a", "b", "c")
    capsule = _anchored(tmp_path, a)

    for old, new in ((a, b), (b, c)):
        before = _state(capsule)
        code, output = _rotate(capsule, old, new)
        assert code == 1, output
        assert "needs --root-pubkey" in output
        assert _state(capsule) == before
        code, output = _rotate(capsule, old, new, "--root-pubkey", a_pub)
        assert code == 0, output
    assert _verify(capsule, "--root-pubkey", a_pub, "--pubkey", c_pub)[0] == 0


@pytest.mark.parametrize(
    "why", ["not-current", "wrong-root", "empty-root", "same-key", "not-a-key"]
)
def test_a_refused_rotation_leaves_the_capsule_as_it_was(why: str, tmp_path: Path) -> None:
    (old, old_pub), (new, _new_pub), (other, other_pub) = _keys(tmp_path, "old", "new", "c")
    capsule = _anchored(tmp_path, old)
    empty = tmp_path / "empty.pem"
    empty.write_bytes(b"")
    before = _state(capsule)
    args = {
        "not-current": (other, new, "--root-pubkey", old_pub),
        "wrong-root": (old, new, "--root-pubkey", other_pub),
        "empty-root": (old, new, "--root-pubkey", str(empty)),
        "same-key": (old, old, "--root-pubkey", old_pub),
        "not-a-key": (old_pub, new, "--root-pubkey", old_pub),
    }[why]

    code, output = _rotate(capsule, *args)

    assert code == 1, output
    assert _state(capsule) == before


def test_a_wrong_rotate_from_key_writes_nothing_without_attestation_lines(
    tmp_path: Path,
) -> None:
    # No line names the old key here, so only the operator root can tell a wrong one.
    (real, real_pub), (wrong, _wrong_pub), (new, _new_pub) = _keys(tmp_path, "a", "b", "c")
    capsule = _anchored(tmp_path, real)
    assert not (capsule / STREAM).exists()
    before = _state(capsule)

    for more, said in (((), "needs --root-pubkey"), (("--root-pubkey", real_pub), "not the")):
        code, output = _rotate(capsule, wrong, new, *more)
        assert code == 1, output
        assert said in output
        assert _state(capsule) == before


def test_a_rotation_stopped_before_its_anchor_is_completed_by_running_it_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (old, old_pub), (new, new_pub) = _keys(tmp_path, "old", "new")
    capsule = _anchored(tmp_path, old)

    def _stops(*_args: object, **_kwargs: object) -> None:
        raise OSError("stopped")

    with monkeypatch.context() as patched:
        patched.setattr(ledger_cli, "anchor_capsule", _stops)
        code, output = _rotate(capsule, old, new, "--root-pubkey", old_pub)
    assert code == 1, output
    assert "run the same command again" in output  # an OSError, reported, no traceback
    assert _rotation_lines(capsule) == 1
    assert _verify(capsule, "--root-pubkey", old_pub)[0] == 6  # not anchored yet

    code, output = _rotate(capsule, old, new, "--root-pubkey", old_pub)

    assert code == 0, output
    assert "already recorded" in output
    assert _rotation_lines(capsule) == 1
    assert _verify(capsule, "--root-pubkey", old_pub, "--pubkey", new_pub)[0] == 0


def test_a_capsule_without_rotations_verifies_as_before(tmp_path: Path) -> None:
    ((key, public),) = _keys(tmp_path, "only")
    capsule = _anchored(tmp_path, key)

    assert _verify(capsule, "--pubkey", public)[0] == 0
    code, output = _verify(capsule, "--root-pubkey", public)

    assert code == 0, output
    assert "after 0 rotation(s)" in output


@pytest.mark.parametrize("what", ["missing", "empty", "not-a-key"])
def test_verify_refuses_an_unusable_root(what: str, tmp_path: Path) -> None:
    ((key, _public),) = _keys(tmp_path, "only")
    capsule = _anchored(tmp_path, key)
    root = tmp_path / "root.pem"
    if what != "missing":
        root.write_bytes(b"" if what == "empty" else b"not a key\n")

    code, output = _verify(capsule, "--root-pubkey", str(root))

    assert code == 1, output
    assert "ledger OK" not in output


def test_verify_says_tamper_for_a_line_the_current_key_slipped_in(tmp_path: Path) -> None:
    (old, old_pub), (new, _new_pub) = _keys(tmp_path, "old", "new")
    capsule = _anchored(tmp_path, old)
    assert _rotate(capsule, old, new, "--root-pubkey", old_pub)[0] == 0
    with (capsule / STREAM).open("a") as fh:
        fh.write('{"planted": true}\n')
    _forge_checkpoint(capsule, LocalSigner(Path(new)))  # chains are consistent again

    code, output = _verify(capsule, "--root-pubkey", old_pub)

    assert code == 3, output
    assert "attestations.jsonl line 2" in output


def test_nova_validate_accepts_a_rotation_line(tmp_path: Path) -> None:
    (old, old_pub), (new, _new_pub) = _keys(tmp_path, "old", "new")
    capsule = _anchored(tmp_path, old)
    before = runner.invoke(app, ["validate", str(capsule)])
    assert _rotate(capsule, old, new, "--root-pubkey", old_pub)[0] == 0

    after = runner.invoke(app, ["validate", str(capsule)])

    assert before.exit_code == 0, before.output
    assert after.exit_code == 0, after.output


def test_rotating_a_sealed_capsule_warns_and_fails_strict_verify(tmp_path: Path) -> None:
    (old, old_pub), (new, new_pub) = _keys(tmp_path, "old", "new")
    capsule = _captured(tmp_path)
    _seal(capsule, tmp_path)

    rotation = ["--key", new, "--rotate-from", old, "--root-pubkey", old_pub]
    result = runner.invoke(app, ["ledger", "anchor", str(capsule), *rotation])

    assert result.exit_code == 0, result.output
    assert "attestations.jsonl" in result.stderr
    assert "not covered by the seal" in result.stderr
    assert _rotate(capsule, old, new, "--root-pubkey", old_pub)[0] == 0  # the same run again is not refused
    assert _verify(capsule, "--root-pubkey", old_pub, "--pubkey", new_pub)[0] == 0
    assert runner.invoke(app, ["verify", str(capsule)]).exit_code == 0
    strict = runner.invoke(
        app,
        ["verify", "--strict", "--ledger-pubkey", new_pub, str(capsule)],
        terminal_width=400,
    )
    assert strict.exit_code == 1, strict.output
    assert "attestations.jsonl" in strict.output


def test_a_seal_over_the_attestations_stops_a_rotation(tmp_path: Path) -> None:
    (old, old_pub), (new, _new_pub) = _keys(tmp_path, "old", "new")
    capsule = _captured(tmp_path)
    line = sign_attestation_line({"run_id": capsule.name, "n": 1}, LocalSigner(Path(old)))
    (capsule / STREAM).write_text(json.dumps(line) + "\n")
    _seal(capsule, tmp_path)
    before = _state(capsule)

    code, output = _rotate(capsule, old, new, "--root-pubkey", old_pub)

    assert code == 1, output
    assert "cannot be rotated" in output
    assert _state(capsule) == before


# ── a .ledger that cannot be written ─────────────────────────────────────────


@pytest.mark.parametrize("what", ["a-file", "a-dangling-link", "a-taken-checkpoint"])
def test_an_unwritable_ledger_stops_every_anchor_before_a_line_is_written(
    what: str, tmp_path: Path
) -> None:
    (old, old_pub), (new, _new_pub) = _keys(tmp_path, "old", "new")
    capsule = _captured(tmp_path)
    ledger = capsule / ".ledger"
    if what == "a-file":
        ledger.write_text("not a directory")
    elif what == "a-dangling-link":
        ledger.symlink_to(tmp_path / "nowhere")
    else:
        (ledger / "checkpoint.json").mkdir(parents=True)
    before = _state(capsule)

    for code, output in (
        _rotate(capsule, old, new, "--root-pubkey", old_pub),
        _ledger("anchor", str(capsule), "--key", old),
        _attest_anchor(capsule, old, tmp_path),
    ):
        # A link or a wrong kind of file ends in the root command's `error:` line.
        assert code != 0, output
        assert ".ledger" in output and "Traceback" not in output, output
    assert _state(capsule) == before
    assert not (capsule / STREAM).exists()


# ── rollback ─────────────────────────────────────────────────────────────────


def test_a_copy_from_before_the_rotation_passes_the_root_and_fails_the_pin(
    tmp_path: Path,
) -> None:
    (old, old_pub), (new, new_pub) = _keys(tmp_path, "old", "new")
    capsule = _anchored(tmp_path, old)
    kept = tmp_path / "kept"
    shutil.copytree(capsule, kept)
    assert _rotate(capsule, old, new, "--root-pubkey", old_pub)[0] == 0
    shutil.rmtree(capsule)
    shutil.copytree(kept, capsule)

    code, output = _verify(capsule, "--root-pubkey", old_pub)

    assert code == 0, output  # the documented limit
    assert "a copy from before it, is not detected" in output
    assert _verify(capsule, "--root-pubkey", old_pub, "--pubkey", new_pub)[0] == 6


# ── a rotation line belongs to one seal ──────────────────────────────────────


def _same_name_copies(tmp_path: Path) -> tuple[Path, Path]:
    """Two sealed capsules with one name and one run_id, and different seals."""
    source = _captured(tmp_path)
    copies = []
    for where in ("x", "y"):
        copy = tmp_path / where / source.name
        shutil.copytree(source, copy)
        (copy / "note.txt").write_text(where)
        _seal(copy, tmp_path)
        copies.append(copy)
    return copies[0], copies[1]


def test_a_rotation_line_is_not_accepted_under_another_seal(tmp_path: Path) -> None:
    (old, old_pub), (new, new_pub) = _keys(tmp_path, "old", "new")
    x, y = _same_name_copies(tmp_path)
    for capsule in (x, y):
        code, output = _ledger("anchor", str(capsule), "--key", old, "--root-pubkey", old_pub)
        assert code == 0, output
    assert _rotate(x, old, new, "--root-pubkey", old_pub)[0] == 0
    assert "seal_capsule_id" in json.loads((x / STREAM).read_text())
    shutil.copy(x / STREAM, y / STREAM)  # its first line: the hash of no lines fits y too
    before = _state(y)

    code, output = _ledger("anchor", str(y), "--key", new, "--root-pubkey", old_pub)

    assert code == 1, output
    assert "not signed for this capsule's seal" in output
    assert _state(y) == before
    _forge_checkpoint(y, LocalSigner(Path(new)))
    code, output = _verify(y, "--root-pubkey", old_pub, "--pubkey", new_pub)
    assert code == 3, output
    assert "not signed for this capsule's seal" in output


def test_a_rotation_line_that_names_no_seal_is_not_accepted_in_a_sealed_capsule(
    tmp_path: Path,
) -> None:
    (old, old_pub), (new, _new_pub) = _keys(tmp_path, "old", "new")
    capsule = _captured(tmp_path)
    twin = tmp_path / "twin" / capsule.name
    shutil.copytree(capsule, twin)
    assert _rotate(twin, old, new, "--root-pubkey", old_pub)[0] == 0  # unsealed: no seal id
    _seal(capsule, tmp_path)
    shutil.copy(twin / STREAM, capsule / STREAM)

    code, output = _ledger("anchor", str(capsule), "--key", new, "--root-pubkey", old_pub)

    assert code == 1, output
    assert "not signed for this capsule's seal" in output


def test_a_rotation_made_before_sealing_is_covered_by_the_seal(tmp_path: Path) -> None:
    (old, old_pub), (new, new_pub) = _keys(tmp_path, "old", "new")
    capsule = _captured(tmp_path)
    assert _rotate(capsule, old, new, "--root-pubkey", old_pub)[0] == 0
    shutil.rmtree(capsule / ".ledger")
    _seal(capsule, tmp_path)

    code, output = _ledger("anchor", str(capsule), "--key", new, "--root-pubkey", old_pub)

    assert code == 0, output
    assert _verify(capsule, "--root-pubkey", old_pub, "--pubkey", new_pub)[0] == 0


def test_a_rotation_stays_valid_after_an_unseal(tmp_path: Path) -> None:
    (old, old_pub), (new, new_pub) = _keys(tmp_path, "old", "new")
    capsule = _captured(tmp_path)
    _seal(capsule, tmp_path)
    assert _rotate(capsule, old, new, "--root-pubkey", old_pub)[0] == 0
    unseal_capsule(capsule, reason="test", command="test")
    assert not (capsule / ".seal" / "manifest.dsse").exists()

    assert _verify(capsule, "--root-pubkey", old_pub, "--pubkey", new_pub)[0] == 0


# ── the manifest run_id, not the directory name ──────────────────────────────


def test_a_renamed_capsule_rotates_and_attests_under_its_run_id(tmp_path: Path) -> None:
    (old, old_pub), (new, new_pub) = _keys(tmp_path, "old", "new")
    captured = _captured(tmp_path)
    capsule = captured.rename(captured.parent / "renamed")
    assert _attest_anchor(capsule, old, tmp_path)[0] == 0

    code, output = _rotate(capsule, old, new, "--root-pubkey", old_pub)
    assert code == 0, output
    code, output = _attest_anchor(capsule, new, tmp_path, "--root-pubkey", old_pub)

    assert code == 0, output
    lines = [json.loads(line) for line in (capsule / STREAM).read_text().splitlines()]
    assert [line["run_id"] for line in lines] == [captured.name] * 3
    assert _verify(capsule, "--root-pubkey", old_pub, "--pubkey", new_pub)[0] == 0



# ── a stream that cannot be chained ─────────────────────────────────────────


def _break_a_stream(capsule: Path, what: str, key: str) -> Path:
    extra = capsule / "extra.jsonl"
    if what == "directory":
        extra.mkdir()
        return extra
    extra.write_text('{"a": 1}\n')
    if what == "unreadable":
        extra.chmod(0)
    else:  # a chain left behind by a stream that is gone
        code, output = _ledger("anchor", str(capsule), "--key", key)
        assert code == 0, output
        extra.unlink()
    return extra


@pytest.mark.parametrize(
    ("what", "cause"),
    [
        ("directory", "extra.jsonl is not a regular file"),
        ("unreadable", "extra.jsonl is not readable"),
        ("stale-chain", "made over extra.jsonl, which is gone"),
    ],
)
def test_a_stream_that_cannot_be_chained_stops_before_a_line_is_written(
    what: str, cause: str, tmp_path: Path
) -> None:
    if what == "unreadable" and os.geteuid() == 0:
        pytest.skip("root reads any file")
    (old, old_pub), (new, _new_pub) = _keys(tmp_path, "old", "new")
    capsule = _captured(tmp_path)
    extra = _break_a_stream(capsule, what, old)

    try:
        for code, output in (
            _rotate(capsule, old, new, "--root-pubkey", old_pub),
            _attest_anchor(capsule, old, tmp_path),
        ):
            assert code == 1, output
            assert cause in output and "Nothing was written" in output, output
    finally:
        if what == "unreadable":
            extra.chmod(0o600)
    assert not (capsule / STREAM).exists()


def _disk_full(*_args: object, **_kwargs: object) -> None:
    raise OSError("no space left")


def test_the_retry_advice_after_a_rotation_names_the_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (old, old_pub), (new, _new_pub) = _keys(tmp_path, "old", "new")
    capsule = _anchored(tmp_path, old)
    monkeypatch.setattr(ledger_cli, "anchor_capsule", _disk_full)

    code, output = _rotate(capsule, old, new, "--root-pubkey", old_pub)

    assert code == 1, output
    assert "Fix what stopped the anchor (no space left), then run the same command" in output


def test_a_failed_anchor_after_the_attestation_line_says_how_to_finish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ((old, _old_pub),) = _keys(tmp_path, "old")
    capsule = _captured(tmp_path)
    monkeypatch.setattr("novafabric.trust.ledger.anchor_capsule", _disk_full)

    code, output = _attest_anchor(capsule, old, tmp_path)

    assert code == 1, output
    assert "The attestation line is recorded but not anchored" in output
    assert "(no space left)" in output
    code, output = _ledger("anchor", str(capsule), "--key", old)  # not patched
    assert code == 0, output


# ── a manifest or a seal that is not this capsule's ─────────────────────────


@pytest.mark.parametrize("manifest", [b"a: [\n", b"\xff\xfe\x00"], ids=["yaml", "bytes"])
def test_verify_gives_a_verdict_for_a_manifest_it_cannot_parse(
    manifest: bytes, tmp_path: Path
) -> None:
    (old, old_pub), (new, _new_pub) = _keys(tmp_path, "old", "new")
    capsule = _anchored(tmp_path, old)
    code, output = _rotate(capsule, old, new, "--root-pubkey", old_pub)
    assert code == 0, output
    (capsule / "capsule.yaml").write_bytes(manifest)

    result = runner.invoke(
        app,
        ["ledger", "verify", str(capsule), "--root-pubkey", old_pub],
        terminal_width=400,
    )

    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 3, result.output


def test_a_copied_seal_passes_ledger_verify_but_not_nova_verify(tmp_path: Path) -> None:
    ((old, old_pub),) = _keys(tmp_path, "old")
    capsule = _anchored(tmp_path, old)  # anchored before any seal: no seal id to judge
    other = _captured(tmp_path)
    _seal(other, tmp_path)
    shutil.copytree(other / ".seal", capsule / ".seal")

    code, output = _verify(capsule, "--pubkey", old_pub)

    assert code == 0, output
    assert runner.invoke(app, ["verify", str(capsule)]).exit_code != 0
