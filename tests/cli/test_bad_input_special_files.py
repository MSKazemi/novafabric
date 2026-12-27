"""A config, token, key or dataset path that is not a regular file is refused, not read.

A link to ``/dev/zero`` filled the memory until a ``MemoryError`` traceback, and a FIFO
blocked the command for ever. The tests use a FIFO and a link to ``/dev/null``: both are
harmless to read if the check is missing, which ``/dev/zero`` is not.
"""

from __future__ import annotations

import os
import signal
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
    return " ".join(result.output.split())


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

    assert "MemoryError" not in output
    assert "FAIL" in output


# ── nova serve ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("kind", KINDS)
def test_serve_refuses_a_special_token_file(home: Path, kind: str) -> None:
    from novafabric._paths import serve_token_path

    _special(serve_token_path(), kind)

    output = _refused(["serve", "--experimental", "--no-browser", "--port", "0"], 2)

    assert "cannot be read" in output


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

    assert "cannot be read" in output


@pytest.mark.parametrize("kind", KINDS)
def test_init_refuses_a_special_public_key(home: Path, kind: str) -> None:
    assert runner.invoke(app, ["init"]).exit_code == 0
    public = home / "nf" / "keys" / "signing_key.pub.pem"
    public.unlink()
    _special(public, kind)

    output = _refused(["init"], 1)

    assert "public key" in output
    assert "cannot be read" in output


@pytest.mark.parametrize("kind", KINDS)
def test_init_reports_a_special_seal_config(home: Path, kind: str) -> None:
    _special(home / "nf" / "novaseal.yaml", kind)

    output = _refused(["init"], 0)

    assert "cannot be read" in output


@pytest.mark.parametrize("flags", [[], ["--force"]], ids=["plain", "--force"])
def test_seal_init_refuses_a_fifo_seal_config(home: Path, flags: list[str]) -> None:
    _special(home / "nf" / "novaseal.yaml", "fifo")

    result = runner.invoke(app, ["seal", "init", *flags])

    assert result.exception is None or isinstance(result.exception, SystemExit), repr(
        result.exception
    )


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("flag", ["--troubleshoot", "--check-server"])
def test_doctor_reports_a_special_seal_config(home: Path, kind: str, flag: str) -> None:
    _special(home / "nf" / "novaseal.yaml", kind)

    output = _refused(["doctor", flag], 1)

    assert "FAIL" in output
