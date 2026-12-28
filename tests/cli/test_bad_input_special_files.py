"""A config, token, key or dataset path that is not a regular file is refused, not read.

A link to ``/dev/zero`` filled the memory until a ``MemoryError`` traceback, and a FIFO
blocked the command for ever. The tests use a FIFO and a link to ``/dev/null``: both are
harmless to read if the check is missing, which ``/dev/zero`` is not.
"""

from __future__ import annotations

import os
import signal
import socket
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric import _bounded_read
from novafabric.cli.main import app

pytestmark = pytest.mark.skipif(
    not hasattr(os, "mkfifo") or not hasattr(signal, "SIGALRM"),
    reason="needs a named pipe and an alarm",
)

runner = CliRunner()

KINDS = ("fifo", "device")


class _Hung(BaseException):
    """Not an Exception, so no handler of the command under test swallows it."""


@pytest.fixture(autouse=True)
def _never_hang() -> Iterator[None]:
    def hung(*_: object) -> None:
        raise _Hung("the command blocked on a special file")

    previous = signal.signal(signal.SIGALRM, hung)
    signal.alarm(30)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, previous)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    nf = tmp_path / "nf"
    nf.mkdir()
    (tmp_path / "work").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(nf))
    monkeypatch.chdir(tmp_path / "work")
    return tmp_path


def _special(path: Path, kind: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "fifo":
        os.mkfifo(path)
    else:
        path.symlink_to(os.devnull)
    return path


def _refused(args: list[str], code: int) -> str:
    result = runner.invoke(app, args)
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(
        result.exception
    )
    assert result.exit_code == code, result.output
    return _flat(result.output)


def _flat(output: str) -> str:
    """One line, without the box an error is drawn in."""
    return " ".join(output.replace("\u2502", " ").split())


# ── the shared reader ────────────────────────────────────────────────────────


@pytest.mark.parametrize("kind", KINDS)
def test_reader_refuses_what_is_not_a_regular_file(tmp_path: Path, kind: str) -> None:
    path = _special(tmp_path / "x", kind)

    with pytest.raises(_bounded_read.NotRegularFileError, match="not a regular file"):
        _bounded_read.read_regular_bytes(path, 10)


def test_reader_names_a_directory_as_one(tmp_path: Path) -> None:
    with pytest.raises(IsADirectoryError):
        _bounded_read.read_regular_bytes(tmp_path, 10)


def test_reader_follows_a_link_to_a_file_and_stops_at_the_cap(tmp_path: Path) -> None:
    target = tmp_path / "f"
    target.write_bytes(b"0123456789")
    link = tmp_path / "l"
    link.symlink_to(target)

    assert _bounded_read.read_regular_bytes(link, 10) == b"0123456789"
    with pytest.raises(_bounded_read.FileTooLargeError, match="9 byte limit"):
        _bounded_read.read_regular_bytes(link, 9)


def test_reader_text_keeps_universal_newlines(tmp_path: Path) -> None:
    path = tmp_path / "f"
    path.write_bytes(b"a\r\nb\rc\n")

    assert _bounded_read.read_regular_text(path) == "a\nb\nc\n"


# ── nova server ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("named", [True, False], ids=["--config", "default"])
def test_scim_map_group_refuses_a_special_config(home: Path, kind: str, named: bool) -> None:
    from novafabric.server.config import default_config_path

    path = _special(home / "x.yaml" if named else default_config_path(), kind)
    args = ["server", "scim-map-group", "g", "writer"]

    output = _refused(args + (["--config", str(path)] if named else []), 2)

    assert "not a regular file" in output
    assert path.is_symlink() or path.is_fifo()  # nothing replaced it


@pytest.mark.parametrize("kind", KINDS)
def test_server_start_refuses_a_special_default_config(home: Path, kind: str) -> None:
    from novafabric.server.config import default_config_path

    _special(default_config_path(), kind)

    assert "not a regular file" in _refused(["server", "start"], 2)


@pytest.mark.parametrize("kind", KINDS)
def test_server_start_refuses_a_special_token_file(home: Path, kind: str) -> None:
    from novafabric._paths import server_token_path

    _special(server_token_path(), kind)

    output = _refused(["server", "start"], 2)

    assert "server token file" in output
    assert "NotRegularFileError" in output


def test_server_config_over_the_cap_is_refused(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_bounded_read, "MAX_CONFIG_BYTES", 16)
    path = home / "big.yaml"
    path.write_text("host: 127.0.0.1\n# more\n")

    output = _refused(["server", "start", "--config", str(path)], 2)

    assert "16 byte limit" in output


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("which", ["config", "token"])
def test_doctor_check_server_reports_a_special_file(home: Path, kind: str, which: str) -> None:
    from novafabric._paths import server_token_path
    from novafabric.server.config import default_config_path

    _special(default_config_path() if which == "config" else server_token_path(), kind)

    output = _refused(["doctor", "--check-server"], 1)

    assert "not a regular file" in output


# ── nova serve ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("kind", KINDS)
def test_serve_refuses_a_special_token_file(home: Path, kind: str) -> None:
    from novafabric._paths import serve_token_path

    _special(serve_token_path(), kind)

    output = _refused(["serve", "--experimental", "--no-browser", "--port", "0"], 2)

    assert "NotRegularFileError" in output


# ── nova capture, nova experiment run ────────────────────────────────────────


@pytest.mark.parametrize("kind", KINDS)
def test_capture_refuses_a_special_masking_config(home: Path, kind: str) -> None:
    path = _special(home / "m.yaml", kind)

    output = _refused(["capture", "--masking-config", str(path), "true"], 2)

    assert "not a regular file" in output


@pytest.mark.parametrize("kind", KINDS)
def test_experiment_run_refuses_a_special_dataset(home: Path, kind: str) -> None:
    path = _special(home / "d.jsonl", kind)
    args = ["experiment", "run", "--dataset", str(path), "--target", "a@1", "--", "true"]

    assert "not a regular file" in _refused(args, 2)


def test_dataset_over_the_cap_is_refused(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from novafabric.eval.experiment_dataset import DatasetError, load_dataset

    monkeypatch.setattr(_bounded_read, "MAX_DATASET_BYTES", 8)
    path = home / "d.jsonl"
    path.write_text('{"item_id": "1", "input": "a"}\n')

    with pytest.raises(DatasetError, match="8 byte limit"):
        load_dataset(path)


# ── nova init, nova seal init, nova doctor ───────────────────────────────────


@pytest.mark.parametrize("kind", KINDS)
def test_init_refuses_a_special_signing_key(home: Path, kind: str) -> None:
    _special(home / "nf" / "keys" / "signing_key.pem", kind)

    output = _refused(["init"], 1)

    assert "cannot be read (NotRegularFileError)" in output


@pytest.mark.parametrize("kind", KINDS)
def test_init_refuses_a_special_public_key(home: Path, kind: str) -> None:
    assert runner.invoke(app, ["init"]).exit_code == 0
    public = home / "nf" / "keys" / "signing_key.pub.pem"
    public.unlink()
    _special(public, kind)

    output = _refused(["init"], 1)

    assert "public key" in output
    assert "cannot be read (NotRegularFileError)" in output


@pytest.mark.parametrize("kind", KINDS)
def test_init_reports_a_special_seal_config(home: Path, kind: str) -> None:
    _special(home / "nf" / "novaseal.yaml", kind)

    output = _refused(["init"], 0)

    assert "cannot be read (NotRegularFileError)" in output


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("flags", [[], ["--force"]], ids=["plain", "--force"])
def test_seal_init_refuses_a_special_seal_config(
    home: Path, kind: str, flags: list[str]
) -> None:
    _special(home / "nf" / "novaseal.yaml", kind)

    output = _refused(["seal", "init", *flags], 1)

    assert "cannot be read (NotRegularFileError)" in output
    assert "Nothing was changed" in output


@pytest.mark.parametrize("kind", KINDS)
def test_doctor_check_server_reports_a_special_seal_config(home: Path, kind: str) -> None:
    _special(home / "nf" / "novaseal.yaml", kind)

    assert "NotRegularFileError" in _refused(["doctor", "--check-server"], 1)


def test_doctor_troubleshoot_reports_a_fifo_seal_config(home: Path) -> None:
    # FIFO only: this report says the same of an empty file, which a device link reads as.
    _special(home / "nf" / "novaseal.yaml", "fifo")

    assert "cannot be read" in _refused(["doctor", "--troubleshoot"], 1)


# ── sealing: the workload has already run, so the capsule is kept ────────────


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("name", ["signing.key.pem", "signing.crt.pem"])
def test_capture_keeps_the_capsule_when_a_seal_file_is_special(
    home: Path, kind: str, name: str
) -> None:
    assert runner.invoke(app, ["seal", "init"]).exit_code == 0
    path = home / "nf" / "keys" / "novaseal" / name
    path.unlink()
    _special(path, kind)

    output = _refused(["capture", "--", "true"], 0)

    assert "Capsule not sealed" in output
    assert "is not a regular file" in output
    capsules = list((home / "nf" / "capsules").glob("*/capsule.yaml"))
    assert len(capsules) == 1
    assert not (capsules[0].parent / ".seal" / "manifest.dsse").exists()


@pytest.mark.parametrize("kind", KINDS)
def test_envelope_signing_refuses_a_special_key(tmp_path: Path, kind: str) -> None:
    """The key can be swapped after the config check, so the reader refuses it too."""
    from novafabric.trust.novaseal.envelope import EnvelopeError, create_envelope

    key = _special(tmp_path / "k.pem", kind)

    with pytest.raises(EnvelopeError, match="not a regular file"):
        create_envelope(b"{}", key, tmp_path / "absent.crt.pem")


@pytest.mark.parametrize("kind", KINDS)
def test_local_signing_backend_refuses_special_files(tmp_path: Path, kind: str) -> None:
    from novafabric.trust.novaseal.signing_backend import LocalSigningBackend

    path = _special(tmp_path / "x.pem", kind)
    backend = LocalSigningBackend(key_path=path, cert_path=path)

    with pytest.raises(_bounded_read.NotRegularFileError):
        backend.sign_digest(b"0" * 32)
    with pytest.raises(_bounded_read.NotRegularFileError):
        backend.get_cert_der()


# ── commands that read a signing or verifying key ────────────────────────────


@pytest.fixture
def capsule(home: Path) -> Path:
    assert runner.invoke(app, ["seal", "init"]).exit_code == 0
    assert runner.invoke(app, ["capture", "--", "true"]).exit_code == 0
    return next((home / "nf" / "capsules").iterdir())


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    ("args", "code"),
    [
        (["verify", "{capsule}", "--ca-bundle", "{key}"], 1),
        (["verify", "{capsule}", "--tsa-ca-bundle", "{key}"], 1),
        (["ledger", "anchor", "{capsule}", "--key", "{key}"], 1),
        (["ledger", "verify", "{capsule}", "--pubkey", "{key}"], 1),
        (["ledger", "verify", "{capsule}", "--root-pubkey", "{key}"], 1),
        (["safety-case", "build", "{capsule}", "--replay-pubkey", "{key}"], 1),
        (["export-evidence", "{capsule}", "--key", "{key}", "--output", "b.zip"], 1),
    ],
    ids=lambda v: " ".join(a for a in v if "{" not in a) if isinstance(v, list) else None,
)
def test_capsule_command_refuses_a_special_key(
    home: Path, capsule: Path, kind: str, args: list[str], code: int
) -> None:
    key = _special(home / "k.pem", kind)
    filled = [a.format(capsule=capsule, key=key) for a in args]

    assert "not a regular file" in _refused(filled, code)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    ("args", "code"),
    [
        (["verify-envelope", "{doc}", "--key", "{key}"], 2),
        (["import", "{doc}", "--public-key", "{key}"], 2),
        (
            ["evidence", "verify-sample", "{doc}", "--bundle-dir", ".", "--public-key", "{key}"],
            1,
        ),
        (["server", "issue-token", "--subject", "a", "--key-path", "{key}"], 1),
        (["evidence", "check-admissibility", "{doc}", "--pubkey", "{key}"], 1),
    ],
    ids=["verify-envelope", "import", "verify-sample", "issue-token", "check-admissibility"],
)
def test_command_refuses_a_special_key(
    home: Path, kind: str, args: list[str], code: int
) -> None:
    key = _special(home / "k.pem", kind)
    doc = home / "doc.json"
    doc.write_text('{"payload":"e30=","payloadType":"a","signatures":[{"sig":"AA=="}]}')
    filled = [a.format(doc=doc, key=key) for a in args]

    assert "not a regular file" in _refused(filled, code)


@pytest.mark.parametrize("kind", KINDS)
def test_promote_keygen_refuses_a_special_keyring_entry(home: Path, kind: str) -> None:
    from novafabric.trust.keyring import key_path_for

    _special(key_path_for("a@example.org"), kind)

    output = _refused(["promote", "keygen", "--identity", "a@example.org"], 2)

    assert "not a regular file" in output


@pytest.mark.parametrize("kind", KINDS)
def test_evidence_signer_and_signer_key_refuse_a_special_file(
    tmp_path: Path, kind: str
) -> None:
    from novafabric.backup.verify import SignerKeyError, resolve_signer_key
    from novafabric.evidence.signing import LocalSigner

    path = _special(tmp_path / "k.pem", kind)

    with pytest.raises(_bounded_read.NotRegularFileError):
        LocalSigner(path)
    with pytest.raises(SignerKeyError, match="not a regular file"):
        resolve_signer_key(str(path))


# ── config readers, sockets, and the dataset writer ──────────────────────────


@pytest.mark.parametrize("kind", KINDS)
def test_export_config_tsa_url_refuses_a_special_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    from novafabric.cli import export_evidence

    path = _special(tmp_path / "config.yaml", kind)
    monkeypatch.setattr(export_evidence, "_CONFIG_FILE", path)

    with pytest.raises(export_evidence.TsaConfigError, match="not a regular file"):
        export_evidence._config_tsa_url()


@pytest.mark.parametrize("kind", KINDS)
def test_backup_reports_a_special_seal_config(tmp_path: Path, kind: str) -> None:
    from novafabric.backup.coverage import _seal_config_files

    path = _special(tmp_path / "novaseal.yaml", kind)

    _files, problems = _seal_config_files(path)

    assert any("cannot be read" in problem for problem in problems)


def test_reader_calls_a_socket_not_a_regular_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)  # a socket name may be at most about 100 bytes
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind("s")

        with pytest.raises(_bounded_read.NotRegularFileError):
            _bounded_read.read_regular_bytes("s")


def test_dataset_writer_refuses_what_the_reader_would(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.eval.experiment_dataset import DatasetItem
    from novafabric.eval.regression_bridge import RegressionBridgeError, _write_dataset

    monkeypatch.setattr(_bounded_read, "MAX_DATASET_BYTES", 8)
    path = tmp_path / "d.jsonl"

    with pytest.raises(RegressionBridgeError, match="8 byte limit"):
        _write_dataset(path, [DatasetItem(item_id="1", input="a")])

    assert not path.exists()
