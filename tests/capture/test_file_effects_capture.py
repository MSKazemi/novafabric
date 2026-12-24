"""``nova capture`` records the files the workload wrote (ADR-0321 amendment, corpus S6).

Paths and end-of-run sha256 digests only -- never contents. The workload side is an
audit hook in the workload's own Python process; the orchestrator digests what it
handed off. A process that ended without handing off makes the record incomplete,
which replay reads as "not compared", never as "wrote nothing".
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.capture.file_effects import (
    HANDOFF_PREFIX,
    OBSERVED_OPERATIONS,
    FileEffectsRecord,
    FileState,
    collect_file_effects,
    display_path,
    file_state,
    parse_record,
    render_record,
    resolve_recorded_path,
    write_intent,
)
from novafabric.cli.main import app


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


# ── the write-intent rule ────────────────────────────────────────────────────


@pytest.mark.parametrize("mode,flags,expected", [
    ("r", 0, False), ("rb", 0, False), ("w", 0, True), ("ab", 0, True), ("x", 0, True),
    ("r+", 0, True), (None, os.O_RDONLY, False), (None, os.O_WRONLY | os.O_CREAT, True),
    (None, os.O_RDWR, True), (None, os.O_RDONLY | os.O_APPEND, True), (None, True, False),
])
def test_write_intent(mode: object, flags: object, expected: bool) -> None:
    assert write_intent(mode, flags) is expected


# ── the workload-side observer, in a real child interpreter ──────────────────

_CHILD = textwrap.dedent("""
    import os, sys, pathlib
    from novafabric.capture.file_effects import install_file_write_observer
    capsule, work, outside = map(pathlib.Path, sys.argv[1:4])
    assert install_file_write_observer(capsule) is not None
    os.chdir(work)
    open("out.txt", "w").write("hello")                       # relative to cwd
    with open(outside / "ledger.txt", "a") as fh:              # outside the work dir
        fh.write("row\\n")
    pathlib.Path("p.txt").write_text("p")                      # pathlib
    os.close(os.open("raw.bin", os.O_WRONLY | os.O_CREAT))     # os.open
    open("out.txt").read()                                     # read-only: not a write
    open(os.devnull, "w").close()                              # excluded later, by rule
    if sys.argv[4] == "os_exit":
        os._exit(0)
""")


def _run_child(tmp_path: Path, how: str) -> tuple[Path, Path, Path]:
    capsule, work, outside = tmp_path / "capsule", tmp_path / "work", tmp_path / "outside"
    for d in (capsule, work, outside):
        d.mkdir()
    proc = subprocess.run(
        [sys.executable, "-c", _CHILD, str(capsule), str(work), str(outside), how],
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return capsule, work, outside


def test_the_observer_hands_off_every_path_opened_for_writing(tmp_path: Path) -> None:
    capsule, work, outside = _run_child(tmp_path, "exit")
    handoffs = sorted(p.name for p in capsule.iterdir() if p.name.startswith(HANDOFF_PREFIX))
    assert len(handoffs) == 2 and handoffs[0].endswith(".json")
    assert handoffs[1].endswith(".started")
    doc = json.loads((capsule / handoffs[0]).read_text())
    assert doc["capped"] is False
    written = (work / "out.txt", outside / "ledger.txt", work / "p.txt", work / "raw.bin")
    assert sorted(doc["paths"]) == sorted([os.devnull, *map(str, written)])


def test_a_process_that_skips_atexit_is_seen_as_incomplete(tmp_path: Path) -> None:
    capsule, work, _outside = _run_child(tmp_path, "os_exit")
    record = collect_file_effects(
        capsule, cwd=work, home=tmp_path / "home", digest=True
    )
    assert record is not None
    assert record.complete is False
    assert "ended without handing off" in (record.reason or "")
    assert not [p for p in capsule.iterdir() if p.name.startswith(HANDOFF_PREFIX)]


# ── the orchestrator-side merge ──────────────────────────────────────────────


def _handoff(capsule: Path, pid: int, paths: list[str] | None, *, capped: bool = False,
             raw: bytes | None = None) -> None:
    (capsule / f"{HANDOFF_PREFIX}{pid}.started").write_bytes(b"")
    if paths is not None or raw is not None:
        data = raw if raw is not None else json.dumps({"pid": pid, "paths": paths,
                                                       "capped": capped}).encode()
        (capsule / f"{HANDOFF_PREFIX}{pid}.json").write_bytes(data)


def test_collect_merges_processes_and_excludes_nothing_by_location_or_name(
    tmp_path: Path
) -> None:
    capsule, work, home, nova = (tmp_path / n for n in ("capsule", "work", "home", "nova"))
    for d in (capsule, work, home, nova, work / "__pycache__"):
        d.mkdir()
    (work / "a.txt").write_bytes(b"A")
    (home / "h.txt").write_bytes(b"H")
    _handoff(capsule, 1, [str(work / "a.txt"), str(work / "gone.tmp"),
                          str(nova / "audit.jsonl"), str(work / "__pycache__" / "m.pyc")])
    _handoff(capsule, 2, [str(home / "h.txt"), str(work / "a.txt")])
    record = collect_file_effects(capsule, cwd=work, home=home, digest=True)
    assert record is not None and record.complete, record
    states = {f.path: f.state for f in record.files}
    # A workload write under NovaFabric's home or a __pycache__ directory is a write:
    # only NovaFabric's own code and the import system are skipped, by the observer.
    assert states.pop("a.txt") == states.pop("~/h.txt") == "file"
    assert states.pop("gone.tmp") == "absent"
    assert sorted(Path(p).name for p in states) == ["audit.jsonl", "m.pyc"], states
    assert record.excluded == []
    assert list(capsule.iterdir()) == []  # every hand-off removed


@pytest.mark.parametrize("raw,needle", [
    (b"{", "not UTF-8 JSON"),
    (json.dumps({"paths": ["relative"], "capped": False}).encode(), "not an absolute path"),
    (json.dumps({"paths": "x", "capped": False}).encode(), "no paths list"),
])
def test_an_invalid_handoff_makes_the_record_incomplete(
    tmp_path: Path, raw: bytes, needle: str
) -> None:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    _handoff(capsule, 7, None, raw=raw)
    record = collect_file_effects(capsule, cwd=tmp_path, home=tmp_path, digest=True)
    assert record is not None and not record.complete
    assert needle in (record.reason or "")


def test_a_capped_process_makes_the_record_incomplete(tmp_path: Path) -> None:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    _handoff(capsule, 7, [str(tmp_path / "x")], capped=True)
    record = collect_file_effects(capsule, cwd=tmp_path, home=tmp_path, digest=True)
    assert record is not None and not record.complete


def test_a_linked_handoff_is_never_followed(tmp_path: Path) -> None:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    target = tmp_path / "elsewhere.json"
    target.write_text(json.dumps({"paths": [], "capped": False}))
    (capsule / f"{HANDOFF_PREFIX}9.started").write_bytes(b"")
    (capsule / f"{HANDOFF_PREFIX}9.json").symlink_to(target)
    record = collect_file_effects(capsule, cwd=tmp_path, home=tmp_path, digest=True)
    assert record is not None and not record.complete
    assert target.exists()  # the link was removed, never its target


def test_no_observed_process_means_no_record(tmp_path: Path) -> None:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    assert collect_file_effects(
        capsule, cwd=tmp_path, home=tmp_path, digest=True
    ) is None


def test_a_runner_on_another_filesystem_records_nothing(tmp_path: Path) -> None:
    """Under a container or batch runner the paths name another filesystem: no record
    (replay lists file_effects as unchecked), and the hand-offs are still removed."""
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    _handoff(capsule, 3, [str(tmp_path / "x")])
    record = collect_file_effects(capsule, cwd=tmp_path, home=tmp_path,
                                  digest=False)
    assert record is None
    assert list(capsule.iterdir()) == []


# ── file state and paths ─────────────────────────────────────────────────────


def test_file_state_never_reads_a_special_file_or_past_its_bound(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "fifo")
    assert file_state(tmp_path / "fifo", "fifo").state == "not_regular"
    assert file_state(tmp_path, "dir").state == "not_regular"
    assert file_state(Path("/dev/zero"), "z").state == "not_regular"
    (tmp_path / "big").write_bytes(b"x" * 10)
    big = file_state(tmp_path / "big", "big", max_bytes=5)
    assert (big.state, big.size_bytes, big.sha256) == ("too_large", 10, None)
    assert file_state(tmp_path / "missing", "m").state == "absent"


def test_paths_round_trip_against_the_run_directories(tmp_path: Path) -> None:
    cwd, home = tmp_path / "home" / "proj", tmp_path / "home"
    for absolute, shown in (
        (cwd / "out" / "a.json", "out/a.json"),
        (home / ".cache" / "x", "~/.cache/x"),
        (Path("/var/tmp/report.txt"), "/var/tmp/report.txt"),
    ):
        assert display_path(str(absolute), cwd=cwd, home=home) == shown
        assert resolve_recorded_path(shown, cwd=cwd, home=home) == absolute


def test_the_record_round_trips() -> None:
    record = FileEffectsRecord(True, [FileState("a", "file", _sha(b"a"), 1),
                                      FileState("b", "absent")])
    parsed = parse_record(render_record(record).encode())
    assert parsed == record


# ── end to end through `nova capture` ────────────────────────────────────────

_WORKLOAD = textwrap.dedent("""
    import os, sys
    open("result.json", "w").write('{"answer": "content-sentinel"}')
    with open(sys.argv[1], "a") as fh:
        fh.write("secret-free row\\n")
""")


def test_nova_capture_records_paths_and_digests_never_contents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work, outside = tmp_path / "work", tmp_path / "outside"
    work.mkdir()
    outside.mkdir()
    (tmp_path / "w.py").write_text(_WORKLOAD)
    monkeypatch.chdir(work)
    result = CliRunner().invoke(app, [
        "capture", "--output-dir", str(tmp_path / "runs"), sys.executable,
        str(tmp_path / "w.py"), str(outside / "ledger.txt"),
    ])
    assert result.exit_code == 0, result.output
    (capsule,) = [p for p in (tmp_path / "runs").iterdir() if (p / "capsule.yaml").exists()]
    raw = (capsule / "file-effects.json").read_bytes()
    record = parse_record(raw)
    assert record.complete, record
    assert {f.path: f.sha256 for f in record.files} == {
        "result.json": _sha(b'{"answer": "content-sentinel"}'),
        str(outside / "ledger.txt"): _sha(b"secret-free row\n"),
    }
    # A sentinel, not a short number: the record holds absolute tmp paths.
    assert b"content-sentinel" not in raw
    assert b"secret-free row" not in raw
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    assert manifest["evidence_digests"]["file-effects.json"]["sha256"] == _sha(raw)
    assert not [p for p in capsule.iterdir() if p.name.startswith(HANDOFF_PREFIX)]


def test_a_non_python_workload_records_nothing_and_cannot_forge_a_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No process observed: no record -- and a record the workload planted is removed,
    or a replay would compare against it and could read ``faithful``."""
    monkeypatch.chdir(tmp_path)
    forged = json.dumps({"schema": "novafabric.file-effects/1", "complete": True, "files": []})
    script = f"echo x > f.txt; printf '%s' '{forged}' > \"$NOVAFABRIC_CAPSULE_DIR/file-effects.json\""
    result = CliRunner().invoke(
        app, ["capture", "--output-dir", str(tmp_path / "runs"), "sh", "-c", script]
    )
    assert result.exit_code == 0, result.output
    (capsule,) = [p for p in (tmp_path / "runs").iterdir() if (p / "capsule.yaml").exists()]
    assert not (capsule / "file-effects.json").exists()


# ── a time limit of the workload's own that ends while the observer runs ──────

_LIMIT_CHILD = textwrap.dedent("""
    import os, pathlib, signal, subprocess, sys
    work, form, where = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[3]
    (work / "from").write_text("")
    if sys.argv[4] == "capture":
        from novafabric.capture import file_effects as module
        observer = module.FileWriteObserver([])
    else:
        from novafabric.replay import _child_observer as module
        observer = module.WriteObserver([])
    assert observer.install()

    class Limit(Exception):
        pass

    def named(number, frame):
        raise Limit

    def os_error(number, frame):
        raise TimeoutError

    def any_arguments(*_):
        raise Limit

    signal.signal(signal.SIGALRM, globals()[form])
    # What the observer calls is replaced, so the signal arrives there every time.
    owner, name = {
        "hook": (module, "code_rule"),
        "method": (observer, "_keep"),
        "directory": (os, "readlink"),
        "rename": (os, "stat"),
        "program": (module, "_reaches_loader"),
        "own_error": (module, "code_rule"),
    }[where]
    real = getattr(owner, name)

    def interrupted(*args, **kwargs):
        setattr(owner, name, real)
        if where == "own_error":
            raise ValueError("a defect of the observer")
        signal.raise_signal(signal.SIGALRM)
        return real(*args, **kwargs)

    folder = os.open(work, os.O_RDONLY)
    setattr(owner, name, interrupted)
    try:
        if where in ("directory", "rename"):
            os.rename("from", "to", src_dir_fd=folder, dst_dir_fd=folder)
        elif where == "program":
            subprocess.run(["touch", str(work / "out")])
        else:
            open(work / "out", "w").close()
    except (Limit, TimeoutError):
        print("limit", (work / "out").exists() or (work / "to").exists())
    else:
        print("nothing")
    open(work / "after", "w").close()
    print("after" in "".join(observer.paths))
""")


def _limit_child(work: Path, form: str, where: str, side: str) -> list[str]:
    proc = subprocess.run(
        [sys.executable, "-c", _LIMIT_CHILD, str(work), form, where, side],
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.split("\n")[:2]


@pytest.mark.parametrize("form", ["named", "os_error", "any_arguments"])
@pytest.mark.parametrize("where", ["hook", "method", "directory", "rename", "program"])
@pytest.mark.parametrize("side", ["capture", "replay"])
def test_a_time_limit_that_ends_in_the_observer_reaches_the_workload(
    tmp_path: Path, form: str, where: str, side: str
) -> None:
    """As without capture: it is raised, the operation is not done, observing goes on."""
    assert _limit_child(tmp_path, form, where, side) == ["limit False", "True"]


@pytest.mark.parametrize("side", ["capture", "replay"])
def test_an_error_of_the_observers_own_does_not_reach_the_workload(
    tmp_path: Path, side: str
) -> None:
    assert _limit_child(tmp_path, "named", "own_error", side) == ["nothing", "True"]


# ── renames and removals: what became of a written path (ADR-0321 amendment) ─

_MOVES_CHILD = textwrap.dedent("""
    import os, sys, pathlib, shutil, sqlite3, tempfile
    capsule, work, which = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), sys.argv[3]
    sys.dont_write_bytecode = False
    if which == "full":
        from novafabric.capture.file_effects import install_file_write_observer
        assert install_file_write_observer(capsule) is not None
    else:  # the bootstrap of a child whose environment lost the capture hooks
        os.environ["NOVAFABRIC_CAPTURE_OBSERVE_CAPSULE_DIR"] = str(capsule)
        from novafabric.replay._child_observer import bootstrap_capture_child
        bootstrap_capture_child(str(work / "site" / "sitecustomize.py"))
    os.chdir(work)
    # an atomic write and an atomic directory publish: the content lives on at the target
    open("report.tmp", "w").write("r")
    os.replace("report.tmp", "report.txt")
    os.mkdir("staging")
    open("staging/item", "w").write("i")
    pathlib.Path("staging").rename("published")
    # written, then discarded: none of these may be excluded, whatever its name
    open("result.dat", "w").write("real content")
    os.unlink("result.dat")
    open("lock", "w").close()
    os.unlink("lock")
    with tempfile.TemporaryDirectory(prefix="scratch-", dir=work) as scratch:
        open(os.path.join(scratch, "part"), "w").write("p")
    fd, random_name = tempfile.mkstemp(prefix="tmp", suffix=".tmp", dir=work)
    os.write(fd, b"x")
    os.close(fd)
    os.remove(random_name)
    with tempfile.NamedTemporaryFile("w", prefix="named-", dir=work) as named:
        named.write("n")
    with tempfile.TemporaryFile(dir=work) as anonymous:        # no name at all
        anonymous.write(b"x")
    open("draft.tmp", "w").write("d")                          # moved, then the target removed
    os.rename("draft.tmp", "draft.txt")
    os.remove("draft.txt")
    # not written by this run
    os.remove("stale.cfg")
    os.rename("old.log", "old.log.1")
    try:
        os.remove("never-there")                               # nothing happened
    except FileNotFoundError:
        pass
    # other ways to change a file
    os.truncate("existing.bin", 1)
    os.link("report.txt", "linked.txt")
    os.symlink("report.txt", "pointer")
    db = sqlite3.connect("rows.db")
    db.execute("create table t (v)")
    db.execute("insert into t values (1)")
    db.commit()
    db.close()
    sqlite3.connect(":memory:").close()
    sqlite3.connect("file:rows.db?mode=ro", uri=True).close()
    # names that look temporary or generated, written by the workload itself
    open("mine.pyc", "w").write("output")
    os.mkdir("__pycache__")
    open("__pycache__/out.txt", "w").write("output")
    open(os.devnull, "w").close()
    # the two narrow code-tied cases
    tempfile.tempdir = None
    tempfile.gettempdir()                                      # CPython's writability probe
    sys.path.insert(0, str(work / "mods"))
    import freshmodule                                         # the import system's cache
""")


@pytest.mark.parametrize("which", ["full", "child"])
def test_only_documented_rules_exclude_a_written_path(tmp_path: Path, which: str) -> None:
    capsule, work = tmp_path / "capsule", tmp_path / "work"
    capsule.mkdir()
    (work / "mods").mkdir(parents=True)
    (work / "mods" / "freshmodule.py").write_text("VALUE = 1\n")
    (work / "stale.cfg").write_text("s")
    (work / "old.log").write_text("o")
    (work / "existing.bin").write_text("abc")
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHONPYCACHE")}
    env.pop("PYTHONDONTWRITEBYTECODE", None)
    env["TMPDIR"] = str(tmp_path)
    proc = subprocess.run(
        [sys.executable, "-c", _MOVES_CHILD, str(capsule), str(work), which],
        capture_output=True, text=True, timeout=60, check=False, env=env,
    )
    assert proc.returncode == 0, proc.stderr
    record = collect_file_effects(
        capsule, cwd=work, home=tmp_path / "home", digest=True
    )
    assert record is not None and record.complete, record
    doc = json.loads(render_record(record))
    assert doc["operations"] == list(OBSERVED_OPERATIONS)
    entries = {f["path"]: (f["state"], f.get("via")) for f in doc["files"]}

    def only(prefix: str, suffix: str = "") -> tuple[str, str | None]:
        (name,) = [p for p in entries if p.startswith(prefix) and p.endswith(suffix)]
        return entries.pop(name)

    for discarded in (only("scratch-", "/part"), only("tmp", ".tmp"), only("named-")):
        assert discarded == ("absent", "discarded")
    assert entries == {
        "report.txt": ("file", None),
        "published/item": ("file", None),
        "result.dat": ("absent", "discarded"),
        "lock": ("absent", "discarded"),
        "(unnamed temporary file)": ("absent", "discarded"),
        "draft.tmp": ("absent", "discarded"),
        "draft.txt": ("absent", "discarded"),
        "stale.cfg": ("absent", "removed"),
        "old.log": ("absent", "renamed"),
        "old.log.1": ("file", None),
        "existing.bin": ("file", None),
        "linked.txt": ("file", None),
        "pointer": ("file", None),
        "rows.db": ("file", None),
        "mine.pyc": ("file", None),
        "__pycache__/out.txt": ("file", None),
    }, entries
    assert [f["path"] for f in doc["files"] if f.get("database")] == ["rows.db"]
    excluded = {e["path"]: (e["rule"], e.get("to")) for e in doc["excluded"]}
    assert excluded.pop("report.tmp") == ("moved_to_compared_file", "report.txt")
    assert excluded.pop("staging/item") == ("moved_to_compared_file", "published/item")
    assert excluded.pop("/dev/null") == ("kernel_or_device_interface", None)
    rules = sorted(rule for rule, _to in excluded.values())
    assert rules == ["import_bytecode_cache", "stdlib_tempdir_probe"], excluded
    (cache,) = [p for p, v in excluded.items() if v[0] == "import_bytecode_cache"]
    assert cache.startswith("mods/__pycache__/freshmodule") and cache.endswith(".pyc")
    assert parse_record(render_record(record).encode()) == record


def test_a_written_path_that_vanished_unobserved_is_not_called_temporary(
    tmp_path: Path
) -> None:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    _handoff(capsule, 1, [str(tmp_path / "gone.tmp")])
    record = collect_file_effects(capsule, cwd=tmp_path, home=tmp_path, digest=True)
    assert record is not None and record.excluded == []
    assert [f.as_dict() for f in record.files] == [{"path": "gone.tmp", "state": "absent"}]


_AFTER_MOVE_CHILD = textwrap.dedent("""
    import os, sys
    from pathlib import Path
    capsule, work, which = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
    if which == "full":
        from novafabric.capture.file_effects import install_file_write_observer
        assert install_file_write_observer(capsule) is not None
    else:
        os.environ["NOVAFABRIC_CAPTURE_OBSERVE_CAPSULE_DIR"] = str(capsule)
        from novafabric.replay._child_observer import bootstrap_capture_child
        bootstrap_capture_child(str(work / "site" / "sitecustomize.py"))
    os.chdir(work)
    open("part", "w").write("1")
    os.replace("part", "part.done")
    open("part", "w").write("2")          # the same name again, after the move
    os.rename("part.done", "gone")        # and a move that is not undone
    open("/proc/self/cwd/through-proc", "w").write("3")
    pid = os.fork()
    if pid == 0:
        os._exit(0)
    os.waitpid(pid, 0)
""")


@pytest.mark.skipif(sys.platform != "linux", reason="fork and /proc")
@pytest.mark.parametrize("which", ["full", "child"])
def test_a_refilled_name_a_proc_path_and_a_fork_are_not_lost(tmp_path: Path, which: str) -> None:
    capsule, work = tmp_path / "capsule", tmp_path / "work"
    capsule.mkdir()
    work.mkdir()
    proc = subprocess.run(
        [sys.executable, "-c", _AFTER_MOVE_CHILD, str(capsule), str(work), which],
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    (work / "part").unlink()  # taken away by something nothing observes
    record = collect_file_effects(capsule, cwd=work, home=tmp_path / "home", digest=True)
    assert record is not None and not record.complete
    assert "forked" in (record.reason or "")
    entries = {f.path: (f.state, f.via) for f in record.files}
    assert entries["part"] == ("absent", "discarded"), entries
    assert entries["through-proc"] == ("file", None), entries
    # "part" was written again after its move, so only the other move stands.
    assert [(e["path"], e.get("to")) for e in record.excluded] == [("part.done", "gone")]
    assert entries["gone"] == ("file", None), entries


# ── a read-only system probe is not an unobserved program ────────────────────

_UNAME = next((p for p in ("/usr/bin/uname", "/bin/uname") if os.path.isfile(p)), None)
_LOADER_VARS = ("LD_", "DYLD_", "MALLOC", "Malloc", "GLIBC_", "GCONV_")


def _both() -> list[object]:
    from novafabric.capture import file_effects
    from novafabric.replay import _child_observer

    return [file_effects, _child_observer]


def _clean(**extra: str) -> dict[str, str]:
    """The ambient environment without anything the rule refuses, plus *extra*."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(_LOADER_VARS)}
    env.update(extra)
    return env


@pytest.fixture
def clean_loader_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in [k for k in os.environ if k.startswith(_LOADER_VARS)]:
        monkeypatch.delenv(name)


pytestmark_uname = pytest.mark.skipif(_UNAME is None, reason="needs the system uname")


@pytestmark_uname
@pytest.mark.usefixtures("clean_loader_env")
@pytest.mark.parametrize("module", range(2))
@pytest.mark.parametrize("argv,expected", [
    (["uname", "-p"], True), (["uname", "-a"], True), (["uname", "-srm"], True),
    (["uname"], True), (["uname", "-p", "-m"], True), (["uname", "-ip"], True),
    (["uname", "--version"], False), (["uname", "-p", "out.txt"], False),
    (["uname", "-z"], False), (["uname", "--"], False), (["uname", "-"], False),
    (["uname", "-pf"], False), (["uname", "-pz"], False), (["uname", "p"], False),
    (["uname", "-p\n"], False), ([], False),
])
def test_uname_is_a_read_only_probe_only_with_listed_flags(
    module: int, argv: list[str], expected: bool
) -> None:
    probe = _both()[module].read_only_probe  # type: ignore[attr-defined]
    assert probe("uname", argv, None, None) is expected
    assert probe(_UNAME, [_UNAME, *argv[1:]] if argv else [], None, {}) is expected


@pytestmark_uname
@pytest.mark.usefixtures("clean_loader_env")
@pytest.mark.parametrize("module", range(2))
def test_a_program_that_only_has_the_name_is_not_a_probe(
    module: int, tmp_path: Path
) -> None:
    probe = _both()[module].read_only_probe  # type: ignore[attr-defined]
    spoof = tmp_path / "uname"
    spoof.write_text("#!/bin/sh\necho x > written\n")
    spoof.chmod(0o755)
    path = os.pathsep.join([str(tmp_path), "/usr/bin", "/bin"])
    assert probe("uname", ["uname", "-p"], None, {"PATH": path}) is False
    assert probe(str(spoof), ["uname", "-p"], None, {"PATH": "/usr/bin"}) is False
    assert probe(str(spoof), ["uname", "-p"], None, None) is False
    # a name with a directory is run as given, so only an absolute one can be the system's
    assert probe("./uname", ["uname", "-p"], tmp_path, {"PATH": "/usr/bin"}) is False
    assert probe("../uname", ["uname", "-p"], tmp_path / "x", {"PATH": "/usr/bin"}) is False
    # a shell, whatever it is asked to run, and a Python are not probes
    for shell in ("/bin/sh", "sh", "bash"):
        assert probe(shell, [shell, "-c", "uname -p"], None, None) is False
    assert probe(sys.executable, [sys.executable, "-c", "0"], None, None) is False
    assert probe("no-such-program-here", ["x"], None, None) is False


@pytestmark_uname
@pytest.mark.usefixtures("clean_loader_env")
@pytest.mark.parametrize("module", range(2))
def test_a_relative_path_entry_is_the_childs_working_directory(
    module: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``exec`` runs after the child's ``chdir``: ``PATH=bin`` means ``<cwd>/bin``."""
    probe = _both()[module].read_only_probe  # type: ignore[attr-defined]
    child, elsewhere = tmp_path / "child", tmp_path / "elsewhere"
    for where in (child, elsewhere):
        (where / "bin").mkdir(parents=True)
    spoof = child / "bin" / "uname"
    spoof.write_text("#!/bin/sh\n")
    spoof.chmod(0o755)
    monkeypatch.chdir(elsewhere)  # this process is not where the child runs
    env = {"PATH": f"bin{os.pathsep}/usr/bin"}
    assert probe("uname", ["uname", "-p"], child, env) is False  # the child finds the spoof
    assert probe("uname", ["uname", "-p"], None, env) is True  # no uname here: the system's
    (elsewhere / "bin" / "uname").write_text("#!/bin/sh\n")
    (elsewhere / "bin" / "uname").chmod(0o755)
    assert probe("uname", ["uname", "-p"], None, env) is False  # now this directory's
    assert probe("uname", ["uname", "-p"], str(tmp_path / "none"), env) is True


@pytestmark_uname
@pytest.mark.usefixtures("clean_loader_env")
@pytest.mark.parametrize("module", range(2))
def test_a_native_uname_outside_the_system_directories_is_not_the_probe(
    module: int, tmp_path: Path
) -> None:
    """A real ``uname`` binary, copied where the workload can write, is the same bytes
    as the system's and still not the system's: the directory decides, not the content."""
    import shutil

    probe = _both()[module].read_only_probe  # type: ignore[attr-defined]
    copy = tmp_path / "uname"
    shutil.copy(_UNAME, copy)  # type: ignore[arg-type]
    copy.chmod(0o755)
    first = {"PATH": os.pathsep.join([str(tmp_path), "/usr/bin", "/bin"])}
    assert probe("uname", ["uname", "-p"], None, first) is False
    assert probe(str(copy), ["uname", "-p"], None, {"PATH": "/usr/bin"}) is False
    assert probe("uname", ["uname", "-p"], None, {"PATH": "/usr/bin:/bin"}) is True  # control


@pytestmark_uname
@pytest.mark.usefixtures("clean_loader_env")
@pytest.mark.parametrize("module", range(2))
def test_only_a_native_executable_in_a_system_directory_is_the_probe(
    module: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The directory is trusted by real path; a script there is another program."""
    import shutil

    mod = _both()[module]
    monkeypatch.setattr(mod, "_SYSTEM_DIRS", frozenset({str(tmp_path.resolve())}))
    env = {"PATH": str(tmp_path)}
    script = tmp_path / "uname"
    script.write_text("#!/bin/sh\necho x\n")
    script.chmod(0o755)
    assert mod.read_only_probe("uname", ["uname", "-p"], None, env) is False  # type: ignore[attr-defined]
    script.unlink()
    shutil.copy(_UNAME, script)  # type: ignore[arg-type]
    assert mod.read_only_probe("uname", ["uname", "-p"], None, env) is True  # type: ignore[attr-defined]
    script.chmod(0o644)  # not executable: exec skips it
    assert mod.read_only_probe("uname", ["uname", "-p"], None, env) is False  # type: ignore[attr-defined]


@pytestmark_uname
@pytest.mark.usefixtures("clean_loader_env")
@pytest.mark.parametrize("module", range(2))
def test_the_childs_argv0_must_name_the_program(module: int) -> None:
    probe = _both()[module].read_only_probe  # type: ignore[attr-defined]
    assert probe(_UNAME, ["sh", "-p"], None, None) is False
    assert probe(_UNAME, ["/usr/bin/uname", "-p"], None, None) is True
    assert probe("uname", ["sh", "-p"], None, None) is False


@pytestmark_uname
@pytest.mark.usefixtures("clean_loader_env")
@pytest.mark.parametrize("module", range(2))
@pytest.mark.parametrize("name", [
    "LD_DEBUG", "LD_DEBUG_OUTPUT", "LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT",
    "DYLD_INSERT_LIBRARIES", "MALLOC_CONF", "MallocStackLogging", "GLIBC_TUNABLES",
    "GCONV_PATH",
])
def test_a_variable_that_makes_the_loader_load_or_write_is_never_a_probe(
    module: int, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    probe = _both()[module].read_only_probe  # type: ignore[attr-defined]
    clean = _clean(PATH="/usr/bin:/bin")
    assert probe("uname", ["uname", "-p"], None, clean) is True
    assert probe("uname", ["uname", "-p"], None, {**clean, name: "x"}) is False
    assert probe("uname", ["uname", "-p"], None, {**clean, name: ""}) is False
    # no env given: the child inherits this process's
    monkeypatch.setenv(name, "x")
    assert probe("uname", ["uname", "-p"], None, None) is False
    assert probe("uname", ["uname", "-p"], None, {b"PATH": b"/usr/bin", name.encode(): b"x"}) is False


def test_the_two_observers_decide_a_probe_with_the_same_code() -> None:
    import inspect

    first, second = _both()
    for name in (
        "read_only_probe", "_system_program", "_loads_or_logs", "_process_environment_names",
        "popen_without_preexec", "_raised_by_a_signal_handler", "_stat",
    ):
        assert inspect.getsource(getattr(first, name)) == inspect.getsource(getattr(second, name))
    for name in ("_SYSTEM_DIRS", "_UNAME_FLAGS", "_LOADER_ENV_PREFIXES"):
        assert getattr(first, name) == getattr(second, name)


_PROBE_CHILD = textwrap.dedent("""
    import os, subprocess, sys, pathlib
    from novafabric.capture.file_effects import install_file_write_observer
    capsule, work = map(pathlib.Path, sys.argv[1:3])
    assert install_file_write_observer(capsule) is not None
    os.chdir(work)
    exec(sys.argv[3])
""")


@pytestmark_uname
@pytest.mark.skipif(sys.platform != "linux", reason="reads the environment through libc; fork")
@pytest.mark.usefixtures("clean_loader_env")
@pytest.mark.parametrize("snippet,complete", [
    ("subprocess.run(['uname', '-p'], capture_output=True)", True),
    ("subprocess.run(['uname', '-p'], capture_output=True, preexec_fn=None)", True),
    # Python code runs in the child first: the fork is marked, and the probe does not count
    ("subprocess.run(['uname', '-p'], capture_output=True, preexec_fn=lambda: None)", False),
    # os.putenv changes what the child inherits and not os.environ
    ("os.putenv('LD_DEBUG_OUTPUT', 'x'); subprocess.run(['uname', '-p'], capture_output=True); "
     "os.unsetenv('LD_DEBUG_OUTPUT')", False),
    ("os.putenv('LD_DEBUG_OUTPUT', 'x'); os.unsetenv('LD_DEBUG_OUTPUT'); "
     "subprocess.run(['uname', '-p'], capture_output=True)", True),
])
def test_the_probe_rule_in_a_real_capture_child(
    tmp_path: Path, snippet: str, complete: bool
) -> None:
    capsule, work = tmp_path / "capsule", tmp_path / "work"
    capsule.mkdir()
    work.mkdir()
    proc = subprocess.run(
        [sys.executable, "-c", _PROBE_CHILD, str(capsule), str(work), snippet],
        capture_output=True, text=True, timeout=60, check=False, env=_clean(),
    )
    assert proc.returncode == 0, proc.stderr
    record = collect_file_effects(capsule, cwd=work, home=tmp_path / "home", digest=True)
    assert record is not None and record.complete is complete, record


class _QuietEnv(dict):  # type: ignore[type-arg]
    """``subprocess`` reads ``env.items()``; a mapping can hide its keys from ``iter``."""

    def __iter__(self):  # type: ignore[no-untyped-def]
        return iter(())


@pytestmark_uname
@pytest.mark.usefixtures("clean_loader_env")
@pytest.mark.parametrize("module", range(2))
def test_the_environment_is_read_as_subprocess_reads_it(module: int) -> None:
    probe = _both()[module].read_only_probe  # type: ignore[attr-defined]
    quiet = _QuietEnv({"PATH": "/usr/bin:/bin", "LD_PRELOAD": "x"})
    assert list(quiet) == [] and "LD_PRELOAD" in dict(quiet.items())
    assert probe("uname", ["uname", "-p"], None, quiet) is False
    assert probe("uname", ["uname", "-p"], None, _QuietEnv({"PATH": "/usr/bin:/bin"})) is True


@pytestmark_uname
@pytest.mark.usefixtures("clean_loader_env")
@pytest.mark.parametrize("module", range(2))
def test_a_process_environment_that_cannot_be_read_is_not_a_probe(
    module: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _both()[module]
    assert mod.read_only_probe("uname", ["uname", "-p"], None, None) is True  # type: ignore[attr-defined]

    def unreadable() -> list[str]:
        raise OSError("no environ here")

    monkeypatch.setattr(mod, "_process_environment_names", unreadable)
    assert mod.read_only_probe("uname", ["uname", "-p"], None, None) is False  # type: ignore[attr-defined]
    # an explicit env does not need to read the process's
    assert mod.read_only_probe(  # type: ignore[attr-defined]
        "uname", ["uname", "-p"], None, {"PATH": "/usr/bin:/bin"}
    ) is True


def _frame(name: str, filename: str, local: object = "absent") -> object:
    import types

    f_locals = {} if local == "absent" else {"preexec_fn": local}
    return types.SimpleNamespace(
        f_code=types.SimpleNamespace(co_name=name, co_filename=filename), f_locals=f_locals
    )


@pytest.mark.parametrize("module", range(2))
@pytest.mark.parametrize("frame,expected", [
    (_frame("_execute_child", "/usr/lib/python3.12/subprocess.py", None), True),
    (_frame("_execute_child", "/usr/lib/python3.12/subprocess.py", print), False),  # a preexec_fn
    (_frame("_execute_child", "/usr/lib/python3.12/subprocess.py"), False),  # no such local
    (_frame("__init__", "/usr/lib/python3.12/subprocess.py", None), False),  # another function
    (_frame("_execute_child", "/work/agent.py", None), False),  # another file
    (_frame("_execute_child", "/usr/lib/python3.12/subprocess.pyc.py", None), False),
    (None, False),
    (object(), False),  # not a frame at all
])
def test_a_popen_without_preexec_is_read_from_the_frame_that_raised_the_event(
    module: int, frame: object, expected: bool
) -> None:
    check = _both()[module].popen_without_preexec  # type: ignore[attr-defined]
    assert check(frame) is expected


@pytestmark_uname
@pytest.mark.parametrize("module", range(2))
@pytest.mark.parametrize("frame,unobserved", [
    (_frame("_execute_child", "/usr/lib/python3.12/subprocess.py", None), False),
    # the classifier itself, not the fork hook, refuses a probe that runs Python first
    (_frame("_execute_child", "/usr/lib/python3.12/subprocess.py", print), True),
    (_frame("_execute_child", "/usr/lib/python3.12/subprocess.py"), True),
    (_frame("__init__", "/usr/lib/python3.12/subprocess.py", None), True),
])
def test_the_observer_counts_a_probe_only_for_a_plain_popen_frame(
    module: int, frame: object, unobserved: bool
) -> None:
    mod = _both()[module]
    observer = (mod.FileWriteObserver if module == 0 else mod.WriteObserver)([])  # type: ignore[attr-defined]
    env = {"PATH": "/usr/bin:/bin"}
    observer._started("subprocess.Popen", ("uname", ["uname", "-p"], None, env), frame)
    assert observer.unobserved_child is unobserved
