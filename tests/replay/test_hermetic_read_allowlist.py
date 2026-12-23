"""The read list of a server replay's sandbox: what is on it, and how bubblewrap gets it.

These are pure: they check the list and the command line built from it, not what a
running sandbox can read. ``tests/server/test_replay_server_sandbox.py`` does that,
where bubblewrap can start.
"""

from __future__ import annotations

import os
import site
import sys
from pathlib import Path

import pytest

import novafabric
from novafabric.replay import _engine
from novafabric.replay._flags import ReplayFlags
from novafabric.replay._hermetic import (
    HermeticSandbox,
    HermeticUnavailableError,
    build_argv,
    confine_reads,
    server_env,
    server_read_paths,
)
from novafabric.server.config import ServerConfig, load_config

_BWRAP = HermeticSandbox(bwrap="/usr/bin/bwrap", version="0.9.0")


def _covered(path: Path, readable: tuple[Path, ...]) -> bool:
    return any(path.is_relative_to(root) for root in readable)


def test_a_read_list_replaces_the_read_only_host_root() -> None:
    argv = build_argv(
        "bwrap", ["prog"], writable=[Path("/tmp/job")], cwd=Path("/tmp/job"),
        runtime_dir=None, is_dir=lambda _d: True, readable=[Path("/usr/lib")],
    )

    mounts = argv[: argv.index("--")]
    joined = " ".join(mounts)
    assert "--ro-bind / /" not in joined
    # Empty temporary directories, then the list, then what is writable, then the root
    # is made read-only.
    assert joined.index("--tmpfs /tmp") < joined.index("--ro-bind /usr/lib /usr/lib")
    assert joined.index("--ro-bind /usr/lib") < joined.index("--bind /tmp/job /tmp/job")
    assert joined.index("--bind /tmp/job") < joined.index("--remount-ro /")
    assert mounts.count("--ro-bind") == 1


def test_without_a_read_list_the_command_line_is_the_one_the_cli_had() -> None:
    argv = build_argv(
        "bwrap", ["prog"], writable=[], cwd=Path("/work"), runtime_dir=None,
        is_dir=lambda _d: False,
    )

    assert "--ro-bind / /" in " ".join(argv)
    assert "--remount-ro" not in argv


def test_the_list_holds_this_installation_and_nothing_above_it() -> None:
    readable = server_read_paths()

    assert _covered(Path(sys.executable), readable)
    assert _covered(Path(os.path.realpath(sys.executable)), readable)
    assert _covered(Path(novafabric.__file__), readable)
    for above in (Path("/"), Path("/etc"), Path("/usr"), Path("/usr/local"), Path.home(),
                  Path(sys.prefix)):
        assert above not in readable
    assert not _covered(Path("/etc/passwd"), readable)
    assert all(path.exists() for path in readable)


def test_every_name_of_a_linked_interpreter_is_on_the_list(tmp_path: Path) -> None:
    """A venv's ``python`` links to an installation reached through a linked directory."""
    real = tmp_path / "python-3.12.1"
    (real / "bin").mkdir(parents=True)
    (real / "bin" / "python3").write_text("")
    (tmp_path / "python-3.12").symlink_to(real)
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "python").symlink_to(tmp_path / "python-3.12" / "bin" / "python3")
    (venv / "pyvenv.cfg").write_text("")
    (venv / "secrets.env").write_text("")

    readable = server_read_paths(
        executable=str(venv / "bin" / "python"), prefixes=[str(venv)],
        package_dir=tmp_path / "src" / "novafabric",
    )

    for path in (venv / "bin", venv / "pyvenv.cfg", tmp_path / "python-3.12" / "bin", real / "bin"):
        assert path in readable
    assert not _covered(venv / "secrets.env", readable)


def test_a_protected_path_on_the_list_refuses_the_replay(tmp_path: Path) -> None:
    library = tmp_path / "lib"
    (library / "state").mkdir(parents=True)

    with pytest.raises(HermeticUnavailableError) as caught:
        confine_reads(_BWRAP, protected=[library / "state"], readable=[library])

    assert caught.value.check == "readable-path"
    assert str(tmp_path) not in str(caught.value)


def test_a_protected_path_reached_through_a_link_refuses_the_replay(tmp_path: Path) -> None:
    library = tmp_path / "lib"
    (library / "state").mkdir(parents=True)
    (tmp_path / "state").symlink_to(library / "state")

    with pytest.raises(HermeticUnavailableError):
        confine_reads(_BWRAP, protected=[tmp_path / "state"], readable=[library])


def test_a_confined_sandbox_wraps_with_its_list(tmp_path: Path) -> None:
    library = tmp_path / "lib"
    library.mkdir()

    sandbox = confine_reads(_BWRAP, protected=[tmp_path / "data"], readable=[library])

    argv = sandbox.wrap(["prog"], writable=[], cwd=tmp_path)
    assert f"--ro-bind {library} {library}" in " ".join(argv)
    assert "--ro-bind / /" not in " ".join(argv)


def test_a_server_replay_s_environment_is_built_from_a_fixed_list(tmp_path: Path) -> None:
    environ = {
        "PATH": "/usr/bin", "LANG": "C.UTF-8", "HOME": "/srv/nova", "USER": "nova",
        "NOVAFABRIC_HOME": "/srv/nova/state", "API_TOKEN": "t", "LD_PRELOAD": "/x.so",
        "PYTHONSTARTUP": "/srv/nova/start.py",
    }

    env = server_env(environ, tmp_path)

    assert env == {"PATH": "/usr/bin", "LANG": "C.UTF-8", "HOME": str(tmp_path)}


def test_a_user_site_install_is_still_found_from_the_job_s_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = Path(novafabric.__file__).parent.parent
    monkeypatch.setattr(site, "ENABLE_USER_SITE", True)
    monkeypatch.setattr(site, "getusersitepackages", lambda: str(base))
    monkeypatch.setattr(site, "getuserbase", lambda: "/srv/nova/.local")

    assert server_env({}, tmp_path)["PYTHONUSERBASE"] == "/srv/nova/.local"


@pytest.mark.parametrize(
    "variable", ["NOVA_TLS_KEY_PATH", "NOVA_TLS_CERT_PATH", "NOVAFABRIC_SERVER_DB_PATH"]
)
def test_a_file_the_server_s_environment_names_is_protected(
    variable: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library = tmp_path / "lib"
    library.mkdir()
    monkeypatch.setenv(variable, str(library / "server.file"))

    with pytest.raises(HermeticUnavailableError) as caught:
        confine_reads(_BWRAP, protected=[], readable=[library])

    assert caught.value.check == "readable-path"


def test_the_config_names_every_file_of_its_own(tmp_path: Path) -> None:
    source = tmp_path / "server.yaml"
    source.write_text(
        f"db_path: {tmp_path / 'registry.db'}\n"
        f"tls:\n  cert_path: {tmp_path / 'tls.crt'}\n  key_path: {tmp_path / 'tls.key'}\n"
    )
    config = load_config(source)
    config.offline_key_path = str(tmp_path / "offline.key")

    assert set(config.secret_paths()) == {
        source, tmp_path / "registry.db", tmp_path / "tls.crt", tmp_path / "tls.key",
        tmp_path / "offline.key",
    }
    assert ServerConfig().secret_paths() == ()


def test_the_engine_protects_the_paths_it_is_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Path] = []

    def record(sandbox: object, *, protected: list[Path]) -> object:
        seen.extend(protected)
        return sandbox

    monkeypatch.setattr(_engine, "select_sandbox", lambda _backend: _BWRAP)
    monkeypatch.setattr(_engine, "confine_reads", record)
    engine = _engine.ReplayEngine(
        capsule_dir=tmp_path / "runs" / "r1",
        flags=ReplayFlags(mode="mocked", hermetic=True),
        work_dir=tmp_path,
        protected_paths=[tmp_path / "tls.key"],
    )

    engine._select_sandbox()

    assert tmp_path / "tls.key" in seen
