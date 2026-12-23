"""The signing key id: read on the signing host, and pinned at verification."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.evidence.intoto import dsse_sign, make_intoto_statement
from novafabric.evidence.signing import LocalSigner, generate_keypair

runner = CliRunner()


def _signed(tmp_path: Path, name: str = "a") -> tuple[Path, Path, LocalSigner]:
    priv, pub = generate_keypair(tmp_path / name)
    signer = LocalSigner(priv)
    statement = make_intoto_statement(
        predicate_type="https://novafabric.io/system-card/v0",
        subject_name="system-card/r1",
        subject_sha256="sha256:" + "a" * 64,
        predicate={"run_id": "r1"},
    )
    env = tmp_path / f"{name}.intoto.json"
    env.write_text(json.dumps(dsse_sign(statement, signer)))
    return env, pub, signer


def _verify(env: Path, key: Path, expected: str) -> tuple[int, str]:
    result = runner.invoke(
        app,
        ["verify-envelope", str(env), "--key", str(key), "--expected-key-id", expected],
    )
    return result.exit_code, result.output


def test_matching_key_id_passes(tmp_path: Path) -> None:
    env, pub, signer = _signed(tmp_path)
    code, output = _verify(env, pub, signer.keyid)
    assert code == 0, output
    assert "matches the expected id" in output


def test_hex_case_is_ignored(tmp_path: Path) -> None:
    env, pub, signer = _signed(tmp_path)
    code, output = _verify(env, pub, "sha256:" + signer.keyid[7:].upper())
    assert code == 0, output


def test_another_signer_fails_even_with_its_own_key(tmp_path: Path) -> None:
    _, _, genuine = _signed(tmp_path, "genuine")
    env, pub, other = _signed(tmp_path, "other")
    # The envelope claims the genuine id; only the key that is used counts.
    body = json.loads(env.read_text())
    body["signatures"][0]["keyid"] = genuine.keyid
    env.write_text(json.dumps(body))

    code, output = _verify(env, pub, genuine.keyid)

    assert code == 1, output
    assert "key id mismatch" in output
    assert other.keyid in output.replace("\n", "")
    assert "✓" not in output


def test_expected_id_does_not_replace_the_signature_check(tmp_path: Path) -> None:
    env, _, _ = _signed(tmp_path, "a")
    _, other_pub, other = _signed(tmp_path, "b")
    code, output = _verify(env, other_pub, other.keyid)
    assert code == 1, output


def test_malformed_expected_id_is_a_usage_error(tmp_path: Path) -> None:
    env, pub, signer = _signed(tmp_path)
    for bad in ("", "abc", signer.keyid[7:], signer.keyid[:-1]):
        code, output = _verify(env, pub, bad)
        assert code == 2, (bad, output)


def test_show_key_id_reads_the_home_signing_key(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    priv, _ = generate_keypair(home / "keys")

    result = runner.invoke(app, ["export-system-card", "--show-key-id"])

    assert result.exit_code == 0, result.output
    assert result.output == LocalSigner(priv).keyid + "\n"
    assert "PRIVATE" not in result.output


def test_show_key_id_takes_a_named_key(tmp_path: Path) -> None:
    priv, _ = generate_keypair(tmp_path / "k")
    result = runner.invoke(app, ["export-system-card", "--show-key-id", "--key", str(priv)])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == LocalSigner(priv).keyid


def test_show_key_id_never_creates_a_key(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    result = runner.invoke(app, ["export-system-card", "--show-key-id"])
    assert result.exit_code == 1, result.output
    assert not (home / "keys").exists()


def test_show_key_id_refuses_a_capsule_or_output(tmp_path: Path) -> None:
    for extra in ([str(tmp_path)], ["-o", str(tmp_path / "card.json")]):
        result = runner.invoke(app, ["export-system-card", "--show-key-id", *extra])
        assert result.exit_code == 2, result.output


def test_capsule_dir_is_still_required_without_the_flag() -> None:
    result = runner.invoke(app, ["export-system-card"])
    assert result.exit_code == 2, result.output
