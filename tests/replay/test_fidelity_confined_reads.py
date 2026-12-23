"""A confined replay reads nothing outside the directories it may write.

The fidelity file checks run in the orchestrating process, not in the sandbox, over
paths a capsule records and paths the replayed processes report. A replay that is
sandboxed, or runs in a directory made for it, therefore reads only inside its own
writable directories, through no symbolic link; any other path is not compared.
A plain local replay of the user's own run compares what it compared before.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.capture.file_effects import OBSERVED_OPERATIONS
from novafabric.replay import ReplayEngine, ReplayFlags

_SECRET = b"pin=4821\n"
_SECRET_HEX = hashlib.sha256(_SECRET).hexdigest()
#: What a capsule claims the file held: any other digest.
_CLAIMED = "sha256:" + "0" * 64


@pytest.fixture
def secret(tmp_path: Path) -> Path:
    directory = tmp_path / "server-data"
    directory.mkdir()
    path = directory / "secret.txt"
    path.write_bytes(_SECRET)
    return path


@pytest.fixture
def work(tmp_path: Path) -> Path:
    path = tmp_path / "work"
    path.mkdir()
    return path


@pytest.fixture
def touched(secret: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every call in this process that reads, stats or resolves something under the
    secret's directory by path. The replayed command is another process."""
    seen: list[str] = []
    root = str(secret.parent)

    def spy(name: str, real: Callable[..., Any]) -> Callable[..., Any]:
        def wrapper(path: Any, *args: Any, **kwargs: Any) -> Any:
            if isinstance(path, (str, bytes, os.PathLike)):
                if os.path.normpath(os.fsdecode(path)).startswith(root):
                    seen.append(f"{name} {os.fsdecode(path)}")
            return real(path, *args, **kwargs)

        return wrapper

    for name in ("open", "stat", "lstat", "readlink"):
        monkeypatch.setattr(os, name, spy(name, getattr(os, name)))
    return seen


def _capsule(tmp_path: Path, code: str, files: list[dict[str, Any]], **extra: Any) -> Path:
    capsule = tmp_path / "runs" / "01JZZZZZZZZZZZZZZZZZZZZZZZ"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(yaml.safe_dump({
        "schema_version": "0.1.0",
        "run_id": capsule.name,
        "status": "success",
        "exit_code": 0,
        "command": [sys.executable, "-c", code],
        "capture_mode": "cli-wrapper",
    }))
    (capsule / "file-effects.json").write_text(json.dumps({
        "schema": "novafabric.file-effects/1",
        "operations": list(OBSERVED_OPERATIONS),
        "complete": True,
        "files": files,
        **extra,
    }))
    return capsule


def _recorded(path: str, **extra: Any) -> dict[str, Any]:
    return {"path": path, "state": "file", "sha256": _CLAIMED, **extra}


def _replay(tmp_path: Path, capsule: Path, work: Path | None) -> tuple[dict[str, Any], str]:
    """The fidelity checks by name, and everything the replay wrote, as text."""
    base = tmp_path / "replays"
    result = ReplayEngine(
        capsule, ReplayFlags(mode="mocked"), base_dir=base, work_dir=work
    ).run()
    assert result.fidelity is not None
    written = "".join(
        p.read_text(errors="replace") for p in sorted(base.rglob("*")) if p.is_file()
    )
    return {c["name"]: c for c in result.fidelity["checks"]}, written


#: Opens *path* for appending and writes nothing: the observer reports the path
#: whether or not the open succeeds.
def _touch(path: str) -> str:
    return f"\ntry:\n    open({path!r}, 'a').close()\nexcept OSError:\n    pass\n"


@pytest.mark.parametrize("spelling", ["absolute", "parent-traversal", "home"])
def test_a_recorded_path_outside_is_neither_read_nor_statted(
    tmp_path: Path, secret: Path, work: Path, touched: list[str],
    monkeypatch: pytest.MonkeyPatch, spelling: str,
) -> None:
    monkeypatch.setenv("HOME", str(secret.parent))
    recorded = {
        "absolute": str(secret),
        "parent-traversal": f"../{secret.parent.name}/{secret.name}",
        "home": f"~/{secret.name}",
    }[spelling]
    capsule = _capsule(tmp_path, _touch(str(secret)), [_recorded(recorded)])

    checks, written = _replay(tmp_path, capsule, work)

    assert _SECRET_HEX not in written
    assert touched == []
    files = checks["file_effects"]
    assert files["equal"] is None
    assert files["uncompared_files"] == 1
    assert "outside" in files["note"]


@pytest.mark.usefixtures("result_values_kept")
def test_a_path_only_the_replay_names_is_listed_without_a_digest(
    tmp_path: Path, secret: Path, work: Path, touched: list[str]
) -> None:
    capsule = _capsule(tmp_path, _touch(str(secret)), [])

    checks, written = _replay(tmp_path, capsule, work)

    assert _SECRET_HEX not in written
    assert touched == []
    only_replay = checks["file_writes_not_recorded"]
    (listed,) = [d for d in only_replay["differences"] if d["path"] == str(secret)]
    assert listed["replayed"] == "not compared"


def test_an_excluded_move_outside_is_not_read(
    tmp_path: Path, secret: Path, work: Path, touched: list[str]
) -> None:
    capsule = _capsule(
        tmp_path, _touch(str(secret)), [],
        excluded=[{"path": str(secret), "rule": "moved_to_compared_file", "to": "x"}],
    )

    checks, written = _replay(tmp_path, capsule, work)

    assert _SECRET_HEX not in written
    assert touched == []
    assert checks["file_effects"]["equal"] is None


@pytest.mark.parametrize("linked", ["the-file", "a-directory"])
def test_a_link_left_in_the_work_directory_is_not_followed(
    tmp_path: Path, secret: Path, work: Path, touched: list[str], linked: str
) -> None:
    if linked == "the-file":
        name, target = "out.txt", secret
        code = f"import os\nos.symlink({str(target)!r}, 'out.txt')" + _touch("out.txt")
    else:
        name, target = f"sub/{secret.name}", secret.parent
        code = f"import os\nos.symlink({str(target)!r}, 'sub')" + _touch(name)
    capsule = _capsule(tmp_path, code, [_recorded(name)])

    checks, written = _replay(tmp_path, capsule, work)

    assert _SECRET_HEX not in written
    assert touched == []
    assert checks["file_effects"]["equal"] is None


def test_a_database_journal_link_is_not_followed(
    tmp_path: Path, work: Path
) -> None:
    """The answer is the same whatever the link leads to: here, to nothing."""
    code = (
        f"import os\nos.symlink({str(tmp_path / 'absent')!r}, 'db-wal')\n"
        "open('db', 'w').write('rows')\n"
    )
    capsule = _capsule(tmp_path, code, [_recorded("db", database=True)])

    checks, _ = _replay(tmp_path, capsule, work)

    assert checks["file_effects"]["equal"] is None


@pytest.mark.usefixtures("result_values_kept")
def test_files_in_the_work_directory_are_still_compared(tmp_path: Path, work: Path) -> None:
    digest = "sha256:" + hashlib.sha256(b"done\n").hexdigest()
    capsule = _capsule(
        tmp_path,
        "import os\nos.mkdir('sub')\nopen('sub/out.txt', 'w').write('done\\n')\n"
        "open('other.txt', 'w').write('changed')",
        [
            {"path": "sub/out.txt", "state": "file", "sha256": digest},
            _recorded(str(work / "other.txt")),
        ],
    )

    checks, _ = _replay(tmp_path, capsule, work)

    files = checks["file_effects"]
    assert files["equal"] is False
    assert files["replayed"] == 2
    assert [d["path"] for d in files["differences"]] == [str(work / "other.txt")]


def test_a_local_replay_still_compares_a_file_anywhere(
    tmp_path: Path, secret: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(work)
    capsule = _capsule(
        tmp_path,
        f"open({str(secret)!r}, 'w').write({_SECRET.decode()!r})",
        [{"path": str(secret), "state": "file", "sha256": "sha256:" + _SECRET_HEX}],
    )

    checks, _ = _replay(tmp_path, capsule, None)

    files = checks["file_effects"]
    assert files["equal"] is True
    assert files["replayed"] == 1
