"""A command the CLI prints for copying is read back by the CLI's own parser.

The paths here hold a space and a quote. A shell has to give each back as one word, and
the command has to take it where it is put, with everything the command requires.
"""

from __future__ import annotations

import shlex
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import typer
from _promote_capsule import make_capsule
from _sealed_capsule import seal_home, sealed_capsule
from typer.testing import CliRunner

from novafabric.cli.main import app

FIXTURE_KEYS = Path(__file__).parent.parent / "fixtures" / "promote" / "keys"
SIGN = "novafabric.trust.novaseal.sigstore_signer.SigstoreSigner.sign_artifact"
runner = CliRunner()


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    path = tmp_path.resolve() / "my runs" / "o'brien"
    path.mkdir(parents=True)
    return path


def _printed(text: str, start: str, end: str = "`") -> list[str]:
    """The words, as a shell reads them, of the command in *text* that begins with *start*."""
    line = text[text.index(start) :].splitlines()[0]
    return shlex.split(line.split(end)[0])


def _parsed(words: list[str]) -> dict[str, Any]:
    """What the command of *words* is given. It is parsed, not run."""
    command: Any = typer.main.get_command(app)
    rest = words[1:]
    while rest and rest[0] in getattr(command, "commands", {}):
        command = command.commands[rest.pop(0)]
    return dict(command.make_context(words[0], rest).params)


def test_a_refused_export_names_the_capsule_to_verify(folder: Path) -> None:
    from novafabric._export_refusal import CapsuleSealInvalidError

    message = str(CapsuleSealInvalidError(folder))

    assert str(_parsed(_printed(message, "nova verify"))["capsule_dir"]) == str(folder)


def test_a_refused_replay_names_the_capsule_to_verify(folder: Path) -> None:
    from novafabric.replay._errors import CapsuleSealError

    message = str(CapsuleSealError(folder, "seal_failed"))

    assert str(_parsed(_printed(message, "nova verify"))["capsule_dir"]) == str(folder)


def test_a_seal_finding_names_the_capsule_to_verify(
    folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from novafabric.cli._capsule_check import say_seal_finding

    say_seal_finding(folder, "seal_failed")

    words = _printed(capsys.readouterr().err, "nova verify")
    assert str(_parsed(words)["capsule_dir"]) == str(folder)


def test_a_session_refusal_names_the_capsule_to_replay(folder: Path) -> None:
    from novafabric.session.replay import _for_session

    message = _for_session("pass --permissive to send it", str(folder))

    assert str(_parsed(_printed(message, "nova replay"))["capsule"]) == str(folder)


def test_the_suggestion_hint_names_the_capsule_directory_not_its_run_id(
    folder: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.cli.capture import _print_suggestion_hint
    from novafabric.registry.suggestion_engine import SuggestionEngine

    monkeypatch.setattr(
        SuggestionEngine, "analyze", lambda *a, **k: [SimpleNamespace(asset_type="tool")]
    )

    _print_suggestion_hint(folder, None)

    words = _printed(capsys.readouterr().out, "nova suggest-register")
    assert _parsed(words)["capsule_ref"] == str(folder)


def test_a_missing_key_names_the_identity_to_create_it_for(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.trust.keyring import KeyNotFoundError, ensure_keypair

    monkeypatch.setenv("NOVAFABRIC_HOME", str(folder))

    with pytest.raises(KeyNotFoundError) as refused:
        ensure_keypair("Jo O'Brien", create=False)

    words = _printed(str(refused.value), "nova promote keygen")
    assert _parsed(words)["identity"] == "Jo O'Brien"


def test_a_sealed_capsule_is_given_to_export_aibom_as_its_directory(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seal_home(folder / "home", monkeypatch)
    capsule = sealed_capsule(folder / "cap")

    result = runner.invoke(app, ["aibom", "generate", str(capsule)], standalone_mode=False)

    message = str(getattr(result.exception, "message", result.exception))
    filled = message.replace("<path outside the capsule>.", "aibom-out.json")
    params = _parsed(_printed(filled, "nova export-aibom"))
    assert str(params["capsule_dir"]) == str(capsule)
    assert str(params["output"]) == "aibom-out.json"


def test_the_maker_checker_lines_run_with_a_capsule_outside_the_store(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``propose`` prints ``approve`` with the directory: a run id would not be found."""
    # The trust root is the approver's configuration, not part of the line.
    monkeypatch.setenv("NOVAFABRIC_PROMOTE_INSECURE_SELF_SIGNED", "1")
    capsule = make_capsule("cap-quoted", folder)
    db, data = folder / "policy.db", folder / "data"
    signed = runner.invoke(app, [
        "policy", "sign", "--key", str(FIXTURE_KEYS / "admin.pem"),
        "--cert", str(FIXTURE_KEYS / "admin_cert.pem"), "--proposer-subjects", "proposer",
        "--approver-subjects", "approver", "--db", str(db),
    ])
    assert signed.exit_code == 0, signed.output
    proposed = runner.invoke(app, [
        "seal", "propose", str(capsule),
        "--justification", "Ready for production after the full review cycle.",
        "--key", str(FIXTURE_KEYS / "proposer.pem"),
        "--cert", str(FIXTURE_KEYS / "proposer_cert.pem"),
        "--db", str(db), "--data-dir", str(data),
    ])
    assert proposed.exit_code == 0, proposed.output

    words = _printed(proposed.output, "nova seal approve", end=" as a different")
    params = _parsed(words)
    assert params["capsule_id"] == str(capsule)
    assert str(params["data_dir"]) == str(data)

    gaps = {
        "<approver_key.pem>": str(FIXTURE_KEYS / "approver.pem"),
        "<approver_cert.pem>": str(FIXTURE_KEYS / "approver_cert.pem"),
    }
    time.sleep(0.05)
    approved = runner.invoke(app, [gaps.get(w, w) for w in words[1:]], input="y\n")
    assert approved.exit_code == 0, approved.output

    words = _printed(approved.output, "nova seal verify", end=" to check")
    assert _parsed(words)["capsule_id"] == str(capsule)
    assert str(_parsed(words)["data_dir"]) == str(data)


def test_a_sigstore_signature_is_verified_by_the_printed_line(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``nova verify`` takes a capsule directory, and the home the bundle was stored under."""
    monkeypatch.setattr(SIGN, lambda self, data: {"mediaType": "test"})
    pytest.importorskip("sigstore")
    capsule = make_capsule("cap-sig", folder)
    home = folder / "sig home"

    result = runner.invoke(app, [
        "seal", "sign", str(capsule / "capsule.yaml"), "--backend", "sigstore",
        "--capsule-id", "c1", "--home", str(home),
    ])
    assert result.exit_code == 0, result.output

    params = _parsed(_printed(result.output, "nova verify", end=" to verify"))
    assert str(params["capsule_dir"]) == str(capsule)
    assert (params["backend"], params["capsule_id"], params["home"]) == (
        "sigstore", "c1", str(home),
    )


def test_an_unfinished_run_names_the_store_to_recover_it_in(folder: Path) -> None:
    from novafabric.cli._capsule_ref import UnfinishedCapsuleRefError, resolve_capsule_ref

    capsule = folder / "01KZMDB3V38GV86AYTBR77JJQD"
    capsule.mkdir()
    (capsule / "trace.jsonl").write_text('{"event": "start"}\n')

    with pytest.raises(UnfinishedCapsuleRefError) as refused:
        resolve_capsule_ref(str(capsule))

    params = _parsed(_printed(str(refused.value), "nova doctor"))
    assert str(params["capsules"]) == str(folder)
    assert params["recover"] and params["legacy"]  # no run lock: an older capture


def test_a_new_backup_set_is_named_to_verify_in_one_line(folder: Path) -> None:
    home = folder / "home"
    home.mkdir()
    with closing(sqlite3.connect(home / "registry.db")) as db:  # a set needs one
        db.execute("CREATE TABLE t (x)")
    archive = folder / "a set with a name long enough to be folded [b].tar.gz"

    result = runner.invoke(
        app,
        ["backup", "create", "--home", str(home), "--output", str(archive)],
        env={"COLUMNS": "60"},
    )

    assert result.exit_code == 0, result.output
    words = _printed(result.output, "nova backup verify", end="\n")
    assert _parsed(words)["set_path"] == archive


@pytest.mark.parametrize("run_id", ["o'brien run", "-starts-with-a-hyphen"])
def test_an_unfinished_delete_names_a_command_that_finishes_it(
    folder: Path, monkeypatch: pytest.MonkeyPatch, run_id: str
) -> None:
    from novafabric.cli.retention import _leftover_advice
    from novafabric.server import capsule_delete

    monkeypatch.setattr(capsule_delete, "resumable_run_id", lambda *_: run_id)
    monkeypatch.setattr(capsule_delete, "computed_age_days", lambda _: 7)

    advice = _leftover_advice(folder, folder / "tomb", "my registry", folder)

    params = _parsed(_printed(advice, "nova capsule delete"))
    assert params["capsule_id"] == run_id
    assert params["registry"] == "my registry"
    assert str(params["capsule_dir"]) == str(folder)
    assert params["age_days"] == 7
