"""A ``novaseal.yaml`` that is there and cannot be used is never read as "no config".

It was skipped where the Merkle log is looked up, so the default log was used instead of
the configured one: a capsule whose seal had been deleted read as never sealed and could be
exported, ``nova policy sign`` wrote to another store, and ``nova seal init --force`` moved
the log. No message quotes the file, which may hold a password.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest
import typer
import yaml
from _sealed_capsule import seal_home, sealed_capsule
from typer.testing import CliRunner, Result

from novafabric.assure.integrity import check_integrity
from novafabric.capture.finalize import seal_capsule
from novafabric.cli._troubleshoot import State, check_seal_config
from novafabric.cli.main import app
from novafabric.compliance.export._seal_guard import (
    CapsuleSealInvalidError,
    seal_is_valid_or_refuse,
)
from novafabric.trust.novaseal.config import (
    SealConfigError,
    load_signing_profile,
    read_seal_config,
    resolve_merkle_db_uri,
)
from novafabric.trust.novaseal.removed_seal import CONFIG_NOT_USABLE

#: Stands for a DSN password in the file; an undefined alias makes PyYAML quote it.
MARK = "not-a-" + "real-pw"

BAD = {
    "yaml-error": f"merkle_db: [{MARK}\n",
    "yaml-error-that-quotes": f"merkle_db: *{MARK}\n",
    "list": f"- {MARK}\n",
    "scalar": f"{MARK}\n",
    "empty": "",
}
KINDS = [*BAD, "not-utf8", "unreadable", "directory", "dangling-link"]


def _spoil(config: Path, kind: str) -> None:
    if kind == "unreadable":
        config.chmod(0)
        if os.access(config, os.R_OK):
            pytest.skip("this user reads every file")
        return
    config.unlink()
    if kind == "directory":
        config.mkdir()
    elif kind == "dangling-link":
        config.symlink_to(config.parent / "gone.yaml")
    elif kind == "not-utf8":
        config.write_bytes(b"merkle_db: /srv/caf\xe9-" + MARK.encode() + b"\n")
    else:
        config.write_text(BAD[kind])


class Host:
    """A home that seals into a log of its own choice, and two capsules sealed there."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.home = tmp_path / "home"
        self.home.mkdir()
        for name in ("NOVAFABRIC_SEAL_CONFIG", "NOVAFABRIC_SEAL_DB_PATH"):
            monkeypatch.delenv(name, raising=False)
        seal_home(self.home, monkeypatch)
        self.config = self.home / "novaseal.yaml"
        self.log = tmp_path / "logs" / "seals.db"
        self.default_log = self.home / "novaseal-merkle.db"
        self.log.parent.mkdir()
        marker, _, body = self.config.read_text().partition("\n")
        raw = yaml.safe_load(body) | {"merkle_db": str(self.log)}
        self.config.write_text(f"{marker}\n{yaml.safe_dump(raw)}")
        self.signed = sealed_capsule(tmp_path / "runs" / "signed")
        self.stripped = sealed_capsule(tmp_path / "runs" / "stripped")
        shutil.rmtree(self.stripped / ".seal")
        assert self.log.is_file() and not self.default_log.exists()


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Host:
    return Host(tmp_path, monkeypatch)


@pytest.fixture(params=KINDS)
def bad_host(host: Host, request: pytest.FixtureRequest) -> Host:
    _spoil(host.config, request.param)
    return host


def _nova(*args: str) -> Result:
    done = CliRunner().invoke(app, list(args))
    assert MARK not in done.output
    return done


def _one_line(text: str) -> str:
    return "".join(text.split())


def test_the_readers_name_the_file_and_quote_nothing(bad_host: Host) -> None:
    for read in (
        load_signing_profile,
        resolve_merkle_db_uri,
        lambda: read_seal_config(bad_host.config),
    ):
        with pytest.raises(SealConfigError) as caught:
            read()
        assert str(bad_host.config) in str(caught.value)
        assert MARK not in str(caught.value)
        # A logged traceback quotes nothing either.
        assert caught.value.__suppress_context__ or caught.value.__context__ is None


@pytest.mark.parametrize("kind", ["yaml-error", "list"])
def test_a_named_config_is_held_to_the_same_rule(
    host: Host, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str
) -> None:
    named = tmp_path / "etc-novaseal.yaml"
    named.write_text(BAD[kind])
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(named))
    with pytest.raises(SealConfigError, match="etc-novaseal.yaml"):
        resolve_merkle_db_uri()


def test_no_file_still_means_the_default_log(host: Host) -> None:
    host.config.unlink()
    assert read_seal_config(host.config) is None
    assert load_signing_profile() is None
    assert resolve_merkle_db_uri() == str(host.default_log)
    assert seal_is_valid_or_refuse(host.stripped) is False


def test_a_log_named_by_the_environment_needs_no_config(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.config.write_text(BAD["yaml-error"])
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(host.log))
    assert resolve_merkle_db_uri() == str(host.log)
    assert _nova("seal", "log", "verify").exit_code == 0


def test_capture_goes_on_unsealed_and_gives_the_reason(
    bad_host: Host, capsys: pytest.CaptureFixture[str]
) -> None:
    reason = seal_capsule(bad_host.stripped, {"run_id": "again"})
    assert reason is not None and str(bad_host.config) in reason
    assert MARK not in reason
    assert "NovaSeal config error" in capsys.readouterr().err
    assert not (bad_host.stripped / ".seal").exists()
    assert not bad_host.default_log.exists()


def test_verify_says_it_could_not_check(bad_host: Host) -> None:
    signed = _nova("verify", str(bad_host.signed), "--json")
    report = json.loads(signed.stdout)
    assert signed.exit_code == 1 and report["valid"] is False
    assert str(bad_host.config) in report["error"]

    stripped = _nova("verify", str(bad_host.stripped), "--json")
    report = json.loads(stripped.stdout)
    assert stripped.exit_code == 1
    assert report["removed_seal_not_checked"] == CONFIG_NOT_USABLE
    assert report["sealed_manifest_digest_status"] == "removal_not_checked"
    text = _nova("verify", str(bad_host.stripped)).output
    assert "Not checked" in text and "was not sealed" not in text


def test_assure_says_it_could_not_check(host: Host) -> None:
    assert check_integrity(host.stripped).state == "seal_invalid"
    host.config.write_text(BAD["yaml-error"])
    found = check_integrity(host.stripped)
    assert (found.state, found.reasons) == ("unsealed", [CONFIG_NOT_USABLE])
    assert check_integrity(host.signed).state == "unverifiable"


def test_an_export_refuses_what_it_cannot_check(bad_host: Host, tmp_path: Path) -> None:
    for capsule in (bad_host.stripped, bad_host.signed):
        with pytest.raises(CapsuleSealInvalidError) as caught:
            seal_is_valid_or_refuse(capsule)
        assert caught.value.reason == "seal_config_unusable"
        assert str(bad_host.config) in str(caught.value)
        assert MARK not in str(caught.value)


def test_an_export_refuses_when_the_named_log_is_no_location(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.config.unlink()
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", f"mysql://nova:{MARK}@db.invalid/seals")
    with pytest.raises(CapsuleSealInvalidError) as caught:
        seal_is_valid_or_refuse(host.stripped)
    assert caught.value.reason == "seal_config_unusable"
    assert MARK not in str(caught.value)


def test_an_export_refuses_a_removed_seal_with_a_good_config(host: Host) -> None:
    with pytest.raises(CapsuleSealInvalidError) as caught:
        seal_is_valid_or_refuse(host.stripped)
    assert caught.value.reason == "seal_removed"


def test_log_verify_checks_no_other_log(bad_host: Host) -> None:
    shutil.copy(bad_host.log, bad_host.default_log)  # a consistent log at the default place
    done = _nova("seal", "log", "verify")
    assert done.exit_code == 2
    assert "no log was checked" in done.output and "OK" not in done.output
    assert _nova("seal", "log", "verify", "--db", str(bad_host.log)).exit_code == 0


def test_the_policy_store_is_not_moved(bad_host: Host) -> None:
    done = _nova("policy", "list")
    assert done.exit_code == 2, done.output
    assert not bad_host.default_log.exists()


@pytest.mark.parametrize("flags", [(), ("--force",), ("--force", "--new-ca")])
def test_seal_init_changes_nothing(bad_host: Host, flags: tuple[str, ...]) -> None:
    keys = {p: p.read_bytes() for p in (bad_host.home / "keys").rglob("*") if p.is_file()}
    done = _nova("seal", "init", "--home", str(bad_host.home), *flags)
    assert done.exit_code == 1
    assert "Nothingwaschanged" in _one_line(done.output)
    assert str(bad_host.config) in _one_line(done.output)
    assert keys == {p: p.read_bytes() for p in (bad_host.home / "keys").rglob("*") if p.is_file()}
    assert os.path.lexists(bad_host.config)
    assert not bad_host.default_log.exists()


def test_doctor_does_not_call_it_ok(bad_host: Host) -> None:
    finding = check_seal_config()
    assert finding.state is State.FAILED
    assert MARK not in finding.known


def test_init_force_does_not_rotate_a_key_the_config_may_name(bad_host: Host) -> None:
    from novafabric.cli.init_ import _refuse_if_sealing_uses

    with pytest.raises(typer.Exit) as caught:
        _refuse_if_sealing_uses(bad_host.home, bad_host.home / "keys" / "signing_key.pem")
    assert caught.value.exit_code == 1


def test_a_run_ai_binding_is_unknown_not_invalid(host: Host) -> None:
    from novafabric.evidence.runai import _capsule_problem

    host.config.write_text(BAD["yaml-error"])
    found = _capsule_problem(None, host.stripped)  # type: ignore[arg-type]  # never compared
    assert found == ("UNKNOWN", "capsule_unreadable")
