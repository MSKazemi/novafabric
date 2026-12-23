"""``nova ledger anchor --rotate-from`` and ``nova ledger verify --root-pubkey``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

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
        assert _rotate(capsule, old, new, "--root-pubkey", old_pub)[0] != 0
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
