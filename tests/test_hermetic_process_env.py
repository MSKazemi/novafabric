"""A test run started with live-looking data variables and ``HOME`` never writes there.

The per-test and session fixtures of ``tests/conftest.py`` do not cover test-module import
(collection), nor a thread or exit handler that outlives the session, where their undo has
put the shell's values back. The probe below writes at
those moments from a nested run whose variables name sentinel directories, itself and from a
child process.
"""

from __future__ import annotations

import atexit
import os
import pwd
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from novafabric._paths import default_capsule_dir, nova_home

_PROBE = "NOVA_HERMETIC_PROBE"


_OPT_IN = "NOVAFABRIC_TEST_PROBE_OPT_IN"

#: Variables that name a directory, then variables that name a file.
_DIR_VARS = (
    "NOVAFABRIC_HOME",
    "NOVAFABRIC_CAPSULE_DIR",
    "NOVAFABRIC_SESSION_DIR",
    "NOVAFABRIC_SPOOL_DIR",
    "NOVA_DATA_DIR",
    "XDG_DATA_HOME",
    "XDG_CONFIG_HOME",
    "XDG_STATE_HOME",
)
_FILE_VARS = ("NOVAFABRIC_DB_PATH", "NOVA_EVENTS_LOG", "NOVA_KG_PATH", "NOVA_BYPASS_NOTIFY_FILE")


def _write(moment: str) -> None:
    home = Path.home()
    roots = [
        nova_home(),
        default_capsule_dir(),
        home / ".novafabric",
        home / ".config" / "novafabric",
        home / ".local" / "share" / "novafabric",
        *(Path(os.environ[name]) for name in _DIR_VARS if os.environ.get(name)),
    ]
    for root in roots:
        root.mkdir(parents=True, exist_ok=True)
        (root / f"written-at-{moment}").touch()
    for name in _FILE_VARS:
        if os.environ.get(name):
            Path(os.environ[name]).touch()


def _write_from_a_child(moment: str) -> None:
    code = (
        "from pathlib import Path; from novafabric._paths import nova_home; "
        f"[(r.mkdir(parents=True, exist_ok=True), (r / 'child-at-{moment}').touch()) "
        "for r in (nova_home(), Path.home() / '.novafabric')]"
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=120)  # noqa: S603


if os.environ.get(_PROBE):
    assert os.environ.get(_OPT_IN), "a live-service opt-in was gone at collection"
    _write("collection")
    _write_from_a_child("collection")
    atexit.register(_write, "exit")


def test_the_probe_writes_nothing_by_itself() -> None:
    """The body of the nested run; the writes are at import and at exit."""


@pytest.mark.parametrize("workers", [[], ["-n", "2"]], ids=["one-process", "xdist"])
def test_a_run_started_with_live_data_variables_leaves_them_empty(
    workers: list[str], tmp_path: Path
) -> None:
    live = tmp_path / "live"
    user_home = live / "user-home"
    user_home.mkdir(parents=True)
    env = dict(os.environ)
    env.update({_PROBE: "1", _OPT_IN: "1", "HOME": str(user_home)})
    for name in (*_DIR_VARS, *_FILE_VARS):
        env[name] = str(live / name)
        if name in _DIR_VARS:
            (live / name).mkdir()

    run = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *workers,
         f"--basetemp={tmp_path / 'nested'}",
         f"{__file__}::test_the_probe_writes_nothing_by_itself"],
        cwd=Path(__file__).parents[1], env=env, capture_output=True, text=True,
        timeout=300, check=False,
    )  # fmt: skip

    assert run.returncode == 0, run.stdout + run.stderr
    written = [p for p in live.rglob("*") if p.is_file() and ".cache" not in p.parts]
    assert written == []


def test_the_test_process_does_not_use_the_accounts_home() -> None:
    account_home = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()

    assert Path.home().resolve() != account_home
    assert Path.home().resolve().is_relative_to(Path(tempfile.gettempdir()).resolve())
