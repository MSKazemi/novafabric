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
    SealConfigUnusableError,
    load_signing_profile,
    read_seal_config,
    resolve_merkle_db_uri,
)
from novafabric.trust.novaseal.removed_seal import (
    CONFIG_NOT_USABLE,
    ConfiguredLog,
    removed_seal_not_checked,
)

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


@pytest.fixture(params=[*KINDS, "named-missing"])
def unusable_host(
    host: Host, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Host:
    """As ``bad_host``, or the variable names a file that is not there."""
    if request.param == "named-missing":
        host.config = host.home / "nowhere.yaml"
        monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(host.config))
    else:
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


def test_a_named_file_that_is_missing_is_not_no_config(
    host: Host, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(tmp_path / "nowhere.yaml"))
    for read in (load_signing_profile, resolve_merkle_db_uri):
        with pytest.raises(SealConfigUnusableError, match="missing file: .*nowhere.yaml"):
            read()
    found = check_integrity(host.stripped)
    assert (found.state, found.reasons) == ("unverifiable", [CONFIG_NOT_USABLE])
    # A log named by the environment needs no config, and an empty variable names no file.
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(host.log))
    assert resolve_merkle_db_uri() == str(host.log)
    monkeypatch.delenv("NOVAFABRIC_SEAL_DB_PATH")
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", "")
    assert resolve_merkle_db_uri() == str(host.log)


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
    unusable_host: Host, capsys: pytest.CaptureFixture[str]
) -> None:
    reason = seal_capsule(unusable_host.stripped, {"run_id": "again"})
    assert reason is not None and str(unusable_host.config) in reason
    assert MARK not in reason
    assert "NovaSeal config error" in capsys.readouterr().err
    assert not (unusable_host.stripped / ".seal").exists()
    assert not unusable_host.default_log.exists()


def test_verify_says_it_could_not_check(unusable_host: Host) -> None:
    signed = _nova("verify", str(unusable_host.signed), "--json")
    report = json.loads(signed.stdout)
    assert signed.exit_code == 1 and report["valid"] is False
    assert str(unusable_host.config) in report["error"]

    stripped = _nova("verify", str(unusable_host.stripped), "--json")
    report = json.loads(stripped.stdout)
    assert stripped.exit_code == 1
    assert report["removed_seal_not_checked"] == CONFIG_NOT_USABLE
    assert report["sealed_manifest_digest_status"] == "removal_not_checked"
    text = _nova("verify", str(unusable_host.stripped)).output
    assert "Not checked" in text and "was not sealed" not in text


def test_assure_says_it_could_not_check(host: Host) -> None:
    assert check_integrity(host.stripped).state == "seal_invalid"
    host.config.write_text(BAD["yaml-error"])
    found = check_integrity(host.stripped)
    assert (found.state, found.reasons) == ("unverifiable", [CONFIG_NOT_USABLE])
    assert check_integrity(host.signed).state == "unverifiable"


def test_an_export_refuses_what_it_cannot_check(unusable_host: Host, tmp_path: Path) -> None:
    for capsule in (unusable_host.stripped, unusable_host.signed):
        with pytest.raises(CapsuleSealInvalidError) as caught:
            seal_is_valid_or_refuse(capsule)
        assert caught.value.reason == "seal_config_unusable"
        assert str(unusable_host.config) in str(caught.value)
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


def test_log_verify_checks_no_other_log(unusable_host: Host) -> None:
    shutil.copy(unusable_host.log, unusable_host.default_log)  # a consistent log at the default place
    done = _nova("seal", "log", "verify")
    assert done.exit_code == 2
    assert "no log was checked" in done.output and "OK" not in done.output
    assert _nova("seal", "log", "verify", "--db", str(unusable_host.log)).exit_code == 0


def test_the_policy_store_is_not_moved(unusable_host: Host) -> None:
    done = _nova("policy", "list")
    assert done.exit_code == 2, done.output
    assert not unusable_host.default_log.exists()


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


def test_doctor_does_not_call_it_ok(unusable_host: Host) -> None:
    finding = check_seal_config()
    assert finding.state is State.FAILED
    assert MARK not in finding.known and str(unusable_host.home) not in finding.known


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


def _misspell(host: Host, key: str = "merkel_db") -> None:
    marker, _, body = host.config.read_text().partition("\n")
    raw = yaml.safe_load(body)
    raw[key] = raw.pop("merkle_db")
    host.config.write_text(f"{marker}\n{yaml.safe_dump(raw)}")


def test_an_unknown_key_is_named_once_and_not_refused(
    host: Host, capsys: pytest.CaptureFixture[str]
) -> None:
    assert resolve_merkle_db_uri() == str(host.log)
    assert capsys.readouterr().err == ""
    _misspell(host)
    for _ in range(2):
        assert resolve_merkle_db_uri() == str(host.default_log)
    said = capsys.readouterr()
    assert said.out == ""
    assert said.err.count("\n") == 1
    assert "'merkel_db' (did you mean 'merkle_db'?)" in said.err
    assert str(host.config) in said.err and str(host.log) not in said.err


def test_an_unknown_key_cannot_drive_the_terminal(
    host: Host, capsys: pytest.CaptureFixture[str]
) -> None:
    _misspell(host, "merkle\x1b[2J\ndb")
    resolve_merkle_db_uri()
    err = capsys.readouterr().err
    assert "\x1b" not in err and err.count("\n") == 1 and "merkle" in err


def test_the_json_report_stays_clean_with_an_unknown_key(host: Host) -> None:
    _misspell(host)
    done = _nova("verify", str(host.stripped), "--json")
    assert json.loads(done.stdout)["sealed"] is False
    assert "merkel_db" in done.stderr and "merkel_db" not in done.stdout


def test_doctor_names_an_unknown_key(host: Host) -> None:
    assert check_seal_config().state is State.OK
    _misspell(host)
    finding = check_seal_config()
    assert finding.state is State.FAILED
    assert "'merkel_db' (did you mean 'merkle_db'?)" in finding.known
    assert str(host.log) not in finding.known


def _never_sealed(host: Host) -> Path:
    """The stripped capsule under a run id that no log names."""
    capsule = host.stripped.with_name("never")
    shutil.copytree(host.stripped, capsule)
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest | {"run_id": "never-sealed"}))
    return capsule


def _refusal(capsule: Path) -> str:
    with pytest.raises(CapsuleSealInvalidError) as caught:
        seal_is_valid_or_refuse(capsule)
    if caught.value.reason == "seal_config_unusable":
        assert "did you mean" in str(caught.value)
    return caught.value.reason


def test_a_misspelt_merkle_db_does_not_let_a_removed_seal_be_exported(host: Host) -> None:
    never = _never_sealed(host)
    assert _refusal(host.stripped) == "seal_removed"
    assert seal_is_valid_or_refuse(never) is False
    _misspell(host)
    # Nothing tells the stripped capsule from the never sealed one, so both are refused.
    for capsule in (host.stripped, never, host.signed):
        assert _refusal(capsule) == "seal_config_unusable"


def test_verify_and_assure_say_not_checked_with_a_misspelt_merkle_db(host: Host) -> None:
    never = _never_sealed(host)
    assert removed_seal_not_checked(never) is None
    _misspell(host)
    for capsule in (host.stripped, never):
        done = _nova("verify", str(capsule), "--json")
        report = json.loads(done.stdout)
        assert done.exit_code == 1
        assert report["removed_seal_not_checked"] == CONFIG_NOT_USABLE
        assert report["sealed_manifest_digest_status"] == "removal_not_checked"
        text = _nova("verify", str(capsule)).output
        assert "Not checked" in text and "was not sealed" not in text
        found = check_integrity(capsule)
        assert (found.state, found.reasons) == ("unverifiable", [CONFIG_NOT_USABLE])
        assert removed_seal_not_checked(capsule, ConfiguredLog()) == CONFIG_NOT_USABLE


@pytest.mark.parametrize("known_by", ["merkle_db", "environment"])
def test_a_log_whose_place_is_known_is_searched_despite_an_unknown_key(
    host: Host, monkeypatch: pytest.MonkeyPatch, known_by: str
) -> None:
    never = _never_sealed(host)
    if known_by == "merkle_db":
        host.config.write_text(host.config.read_text() + "crl_strct: true\n")
    else:
        _misspell(host, "crl_strct")
        monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(host.log))
    assert check_integrity(host.stripped).state == "seal_invalid"
    assert _refusal(host.stripped) == "seal_removed"
    # What that log does not hold is not known to be unsealed: the key may name another one.
    assert removed_seal_not_checked(never) == CONFIG_NOT_USABLE
    assert _refusal(never) == "seal_config_unusable"


def test_a_removed_seal_found_in_the_default_log_stays_a_finding(host: Host) -> None:
    shutil.copy(host.log, host.default_log)
    _misspell(host)
    assert _refusal(host.stripped) == "seal_removed"
    assert check_integrity(host.stripped).state == "seal_invalid"


@pytest.mark.parametrize("log", ["default", "configured"])
def test_assure_fails_a_removed_seal_it_cannot_look_for(
    unusable_host: Host, log: str
) -> None:
    """A CI gate reads the exit code. Before the lookup refused such a config it read the
    default log, and failed the capsule when that was the log it was sealed into."""
    if log == "default":
        shutil.copy(unusable_host.log, unusable_host.default_log)
    done = _nova("assure", str(unusable_host.stripped), "--format", "json")
    report = json.loads(done.stdout)
    assert done.exit_code == 1
    assert (report["integrity"], report["overall_status"]) == ("unverifiable", "FAIL")
    assert report["integrity_detail"] == [CONFIG_NOT_USABLE]
    text = _nova("assure", str(unusable_host.stripped))
    assert text.exit_code == 1
    assert "FAIL" in text.output and "a seal is present" not in text.output


def test_assure_fails_a_removed_seal_with_a_misspelt_merkle_db(host: Host) -> None:
    _misspell(host)
    assert _nova("assure", str(host.stripped)).exit_code == 1


def test_assure_does_not_fail_an_unsealed_capsule_without_a_seal_config(host: Host) -> None:
    host.config.unlink()
    done = _nova("assure", str(host.stripped), "--format", "json")
    assert (done.exit_code, json.loads(done.stdout)["integrity"]) == (0, "unsealed")
