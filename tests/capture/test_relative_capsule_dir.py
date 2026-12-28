"""A relative capsule location must not move when the captured program changes directory.

``nova capture -o relruns`` handed the workload ``relruns/<run_id>`` as it stood: after
``chdir`` (or in a child with another ``cwd``) every write failed, the hand-off that counts
lost records failed with it, and the run read as a success with no calls and no
``capture-health.json``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric._paths import absolute_path, absolute_path_env
from novafabric.capture import record
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app
from novafabric.runners._local import write_capture_site
from novafabric.sdk.agent import agent

_TOOL = """\
import os
from novafabric.capture import record

@record.tool
def ping() -> str:
    return "pong"
"""

#: The program moves before its call.
_CHDIR = _TOOL + """
os.makedirs("sub", exist_ok=True)
os.chdir("sub")
ping()
"""

#: A child started in another directory, inheriting the environment.
_CHILD = _TOOL + """
import subprocess, sys
if os.environ.get("IS_CHILD"):
    ping()
else:
    os.makedirs("sub", exist_ok=True)
    subprocess.run(
        [sys.executable, os.path.abspath(__file__)],
        cwd="sub", env={**os.environ, "IS_CHILD": "1"}, check=True,
    )
"""


def _lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


def _script(tmp_path: Path, text: str) -> Path:
    script = tmp_path / "workload.py"
    script.write_text(text, encoding="utf-8")
    return script


@pytest.mark.parametrize("workload", [_CHDIR, _CHILD], ids=["chdir", "child-cwd"])
def test_records_reach_a_relative_capsule_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, workload: str
) -> None:
    monkeypatch.chdir(tmp_path)
    script = _script(tmp_path, workload)

    result = CaptureOrchestrator(base_dir=Path("runs")).run([sys.executable, str(script)])

    assert result.exit_code == 0
    assert result.capsule_dir == Path("runs") / result.run_id  # reported as it was named
    assert len(_lines(result.capsule_dir / "tool-calls.jsonl")) == 1
    assert not (result.capsule_dir / "capture-health.json").exists()
    assert not list((tmp_path / "sub").iterdir())


def test_the_workload_gets_an_absolute_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NOVAFABRIC_HOME", "home")
    seen = tmp_path / "seen.json"
    script = _script(
        tmp_path,
        "import json, os, pathlib\n"
        f"pathlib.Path({str(seen)!r}).write_text(json.dumps("
        "[os.environ['NOVAFABRIC_HOME'], os.environ['NOVAFABRIC_CAPSULE_DIR']]))\n",
    )

    result = CaptureOrchestrator(base_dir=Path("home") / "capsules").run(
        [sys.executable, str(script)]
    )

    home, capsule = json.loads(seen.read_text(encoding="utf-8"))
    assert Path(home) == tmp_path / "home"
    assert Path(capsule) == tmp_path / "home" / "capsules" / result.run_id
    assert os.environ["NOVAFABRIC_HOME"] == "home"  # this process is left as it was


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a mode that is enforced"
)
def test_a_record_that_cannot_be_written_is_in_capture_health(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    lock = (
        "import os\n"
        "os.chmod(os.path.join(os.environ['NOVAFABRIC_CAPSULE_DIR'], 'tool-calls.jsonl'), 0o400)\n"
    )
    script = _script(tmp_path, lock + _CHDIR)

    result = CaptureOrchestrator(base_dir=Path("runs")).run([sys.executable, str(script)])

    health = json.loads((result.capsule_dir / "capture-health.json").read_text(encoding="utf-8"))
    assert health["dropped_events"] == {"tool-calls.jsonl": 1}


def test_a_decorated_function_that_changes_directory_keeps_its_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "sub").mkdir()

    @record.tool
    def ping() -> str:
        return "pong"

    @agent(name="mover", version="1.0", capsule_dir="caps")
    def mover() -> None:
        os.chdir("sub")
        ping()

    mover()

    (capsule,) = (tmp_path / "caps").iterdir()
    assert len(_lines(capsule / "tool-calls.jsonl")) == 1
    assert (capsule / "capsule.yaml").is_file()


def test_a_writer_resolves_its_store_when_it_is_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    writer = CapsuleWriter(run_id="run", base_dir=Path("store"))
    writer.open()
    (tmp_path / "sub").mkdir()
    monkeypatch.chdir(tmp_path / "sub")

    writer.append_tool_call({"tool_name": "ping"})

    assert writer.capsule_dir == tmp_path / "store" / "run"
    assert len(_lines(writer.capsule_dir / "tool-calls.jsonl")) == 1
    writer.release_lock()


def test_the_hook_loader_accepts_a_relative_capsule_directory(tmp_path: Path) -> None:
    site = tmp_path / "site"
    site.mkdir()
    write_capture_site(site)
    (tmp_path / "capsule").mkdir()
    env = {
        **os.environ,
        "NOVAFABRIC_CAPSULE_DIR": "capsule",
        "NOVAFABRIC_SPAN_ID": "0" * 16,
        "PYTHONPATH": os.pathsep.join([str(site), os.environ.get("PYTHONPATH", "")]),
    }

    subprocess.run(
        [sys.executable, str(_script(tmp_path, _CHDIR))],
        cwd=tmp_path, env=env, check=True, timeout=120,
    )

    assert len(_lines(tmp_path / "capsule" / "tool-calls.jsonl")) == 1


def test_only_relative_local_paths_are_rewritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    env = {
        "NOVAFABRIC_HOME": "home",
        "NOVAFABRIC_DB_PATH": "~/registry.db",
        "NOVAFABRIC_SPOOL_DIR": "",
        "NOVAFABRIC_EVIDENCE_DIR": "/srv/evidence",
        "NOVAFABRIC_URL_REGISTRY": "https://example.org/registry.yaml",
        "OTHER_DIR": "other",
    }

    absolute_path_env(env)

    assert env == {
        "NOVAFABRIC_HOME": str(tmp_path / "home"),
        "NOVAFABRIC_DB_PATH": "~/registry.db",
        "NOVAFABRIC_SPOOL_DIR": "",
        "NOVAFABRIC_EVIDENCE_DIR": "/srv/evidence",
        "NOVAFABRIC_URL_REGISTRY": "https://example.org/registry.yaml",
        "OTHER_DIR": "other",
    }


#: The program renames the directory it runs in, which holds the relative store.
_RENAME = _TOOL + """
import subprocess, sys
if os.environ.get("IS_CHILD"):
    ping()
    # A capture proxy started here reads the variable: it must name the capsule.
    assert os.path.isdir(os.environ["NOVAFABRIC_CAPSULE_DIR"])
else:
    here = os.getcwd()
    os.rename(here, here + "-moved")
    if sys.argv[1] == "same-process":
        ping()
    else:
        subprocess.run(
            [sys.executable, os.path.abspath(__file__), "-"],
            env={**os.environ, "IS_CHILD": "1"}, check=True,
        )
    print("done")
"""


@pytest.mark.parametrize("caller", ["same-process", "child"])
def test_a_program_that_renames_its_own_directory_keeps_its_capsule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caller: str
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    script = _script(tmp_path, _RENAME)

    result = CaptureOrchestrator(base_dir=Path("runs")).run(
        [sys.executable, str(script), caller]
    )

    assert result.exit_code == 0
    assert result.capsule_written
    assert not project.exists()
    capsule = tmp_path / "project-moved" / result.capsule_dir
    assert (capsule / "capsule.yaml").is_file()
    assert _lines(capsule / "outputs" / "stdout.txt") == ["done"]
    assert len(_lines(capsule / "tool-calls.jsonl")) == 1
    assert not (capsule / "capture-health.json").exists()


def test_a_replaced_capsule_directory_is_not_reported_as_written(tmp_path: Path) -> None:
    (tmp_path / "outside").mkdir()
    script = _script(
        tmp_path,
        "import os, sys\n"
        "cap = os.environ['NOVAFABRIC_CAPSULE_DIR']\n"
        "os.rename(cap, cap + '-moved')\n"
        "os.symlink(sys.argv[1], cap)\n",
    )

    done = subprocess.run(
        [
            sys.executable, "-m", "novafabric.cli.main", "capture", "--no-daemon",
            "-o", "runs", "--", sys.executable, str(script), str(tmp_path / "outside"),
        ],
        cwd=tmp_path, capture_output=True, text=True, timeout=300,
    )

    assert done.returncode == 0, done.stderr
    assert "Capsule not written" in done.stdout
    assert "Capsule written" not in done.stdout


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a mode that is enforced"
)
def test_a_path_stays_relative_when_its_absolute_form_cannot_be_reached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "parent" / "work"
    work.mkdir(parents=True)
    monkeypatch.chdir(work)
    work.parent.chmod(0o600)
    try:
        writer = CapsuleWriter(run_id="run", base_dir=Path("caps"))
        writer.open()
        writer.append_tool_call({"tool_name": "ping"})
        writer.release_lock()

        assert absolute_path(Path("caps")) == Path("caps")
        assert len(_lines(Path("caps") / "run" / "tool-calls.jsonl")) == 1
    finally:
        work.parent.chmod(0o700)


def test_an_import_names_the_capsule_directory_as_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = Path(__file__).parents[1] / "fixtures" / "temporal"
    monkeypatch.chdir(tmp_path)

    done = CliRunner().invoke(
        app,
        [
            "capsule", "import-temporal",
            str(fixture / "history-retry-continue-as-new.json"), "--capsule-dir", "caps",
        ],
    )

    assert done.exit_code == 0, done.output
    assert "Capsule: caps/" in done.output
