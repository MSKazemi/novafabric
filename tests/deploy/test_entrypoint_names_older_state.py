"""The Docker entrypoint says which audit log is used when an older one is still there.

The image now keeps the NovaFabric home, the audit log, the trust keyring and the saved
views on the data volume. A container whose user mounted the old location would otherwise
start a second hash chain, or new keys, without a word. The script is executed for real with ``nova``
and ``pg_isready`` replaced by stubs, and ``/data`` redirected into ``tmp_path``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
ENTRYPOINT = REPO / "deploy" / "docker" / "entrypoint.sh"

pytestmark = pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX sh")


def _start(tmp_path: Path, **env: str) -> str:
    """Run the entrypoint in *tmp_path*; the lines it printed as a notice."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("nova", "pg_isready"):
        stub = bindir / name
        stub.write_text("#!/bin/sh\nexit 0\n")
        stub.chmod(0o755)
    script = tmp_path / "entrypoint.sh"
    data = tmp_path / "data"
    script.write_text(ENTRYPOINT.read_text(encoding="utf-8").replace("/data/", f"{data}/"))
    result = subprocess.run(
        ["sh", str(script)],
        env={
            "PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
            "HOME": str(tmp_path / "home"),
            **env,
        },
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    return "\n".join(x for x in result.stdout.splitlines() if x.startswith("[nova] notice:"))


def _image_env(tmp_path: Path) -> dict[str, str]:
    nova = tmp_path / "data" / "nova"
    return {
        "NOVAFABRIC_HOME": str(nova),
        "NOVAFABRIC_AUDIT_LOG_PATH": str(nova / "audit" / "audit.jsonl"),
        "NOVAFABRIC_KEYRING_DIR": str(nova / "keyring"),
        "NOVAFABRIC_VIEWS_DIR": str(nova / "views"),
    }


def _older_audit(tmp_path: Path) -> Path:
    path = tmp_path / "home" / ".local" / "share" / "novafabric" / "audit.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text('{"seq": 0}\n')
    return path


def test_nothing_is_said_when_nothing_older_is_there(tmp_path: Path) -> None:
    (tmp_path / "home" / ".config" / "novafabric").mkdir(parents=True)  # the image makes it
    assert _start(tmp_path, **_image_env(tmp_path)) == ""


def test_an_older_audit_log_is_named_and_left_alone(tmp_path: Path) -> None:
    older = _older_audit(tmp_path)
    env = _image_env(tmp_path)
    said = _start(tmp_path, **env)
    assert f"the audit log in use is {env['NOVAFABRIC_AUDIT_LOG_PATH']}" in said
    assert f"an older audit log is at {older}. It is not read, moved or deleted." in said
    assert f"-e NOVAFABRIC_AUDIT_LOG_PATH={older}" in said
    assert older.read_text() == '{"seq": 0}\n'
    assert not Path(env["NOVAFABRIC_AUDIT_LOG_PATH"]).exists()


def test_an_older_audit_log_under_xdg_data_home_is_named(tmp_path: Path) -> None:
    older = tmp_path / "xdg" / "novafabric" / "audit.jsonl"
    older.parent.mkdir(parents=True)
    older.write_text("{}\n")
    said = _start(tmp_path, XDG_DATA_HOME=str(tmp_path / "xdg"), **_image_env(tmp_path))
    assert f"an older audit log is at {older}." in said


def test_a_mounted_old_location_without_a_log_is_named(tmp_path: Path) -> None:
    mounted = tmp_path / "home" / ".local" / "share" / "novafabric"
    mounted.mkdir(parents=True)
    env = _image_env(tmp_path)
    said = _start(tmp_path, **env)
    assert f"the audit log in use is {env['NOVAFABRIC_AUDIT_LOG_PATH']}" in said
    assert f"{mounted} exists, but the audit log is not written there." in said


@pytest.mark.parametrize("how", ["named", "unset", "linked", "beside"])
def test_nothing_is_said_when_the_old_location_is_the_one_in_use(tmp_path: Path, how: str) -> None:
    older = _older_audit(tmp_path)
    env = _image_env(tmp_path)
    if how == "named":
        env["NOVAFABRIC_AUDIT_LOG_PATH"] = str(older)
    elif how == "unset":  # an empty value counts as unset: the default is the old location
        env["NOVAFABRIC_AUDIT_LOG_PATH"] = ""
    elif how == "linked":
        link = Path(env["NOVAFABRIC_AUDIT_LOG_PATH"])
        link.parent.mkdir(parents=True)
        link.symlink_to(older)
    else:  # another file name in the mounted directory, before its first entry
        older.unlink()
        env["NOVAFABRIC_AUDIT_LOG_PATH"] = str(older.with_name("mine.jsonl"))
    assert _start(tmp_path, **env) == ""


def test_an_older_home_keyring_and_views_are_named(tmp_path: Path) -> None:
    home = tmp_path / "home" / ".novafabric"
    keyring = tmp_path / "home" / ".config" / "novafabric" / "keyring"
    views = tmp_path / ".novafabric" / "views"
    for folder in (home, keyring, views):
        folder.mkdir(parents=True)
    said = _start(tmp_path, **_image_env(tmp_path))
    assert f"-e NOVAFABRIC_HOME={home}" in said
    assert f"-e NOVAFABRIC_KEYRING_DIR={keyring}" in said
    assert f"-e NOVAFABRIC_VIEWS_DIR={views}" in said


def _capsule(tmp_path: Path, store: str) -> None:
    capsule = tmp_path / "data" / store / "01RUN"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("{}\n")


def test_capsules_the_dashboard_does_not_list_are_named(tmp_path: Path) -> None:
    _capsule(tmp_path, "nova/capsules")
    said = _start(tmp_path, **_image_env(tmp_path))
    data = tmp_path / "data"
    assert f"the dashboard reads {data}/capsules." in said
    assert f"does not list the capsules that are in {data}/nova/capsules" in said


@pytest.mark.parametrize("case", ["served-store", "empty", "same-store", "server-mode"])
def test_nothing_is_said_about_capsules_when_none_are_hidden(tmp_path: Path, case: str) -> None:
    env = _image_env(tmp_path)
    if case == "empty":
        (tmp_path / "data" / "nova" / "capsules").mkdir(parents=True)
    else:
        _capsule(tmp_path, "capsules")
    if case == "same-store":
        (tmp_path / "data" / "nova").mkdir()
        (tmp_path / "data" / "nova" / "capsules").symlink_to(tmp_path / "data" / "capsules")
    if case == "server-mode":  # the server warns for itself, in its log
        _capsule(tmp_path, "nova/capsules")
        env["NOVA_MODE"] = "server"
    assert _start(tmp_path, **env) == ""
