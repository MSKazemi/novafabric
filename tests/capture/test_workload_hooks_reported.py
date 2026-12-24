"""A capsule says which capture hooks were active, so a zero count is never "no calls".

``nova capture`` in a pod (or anywhere) of a program that no hook can see used to write
the same capsule as a hooked program that made no call.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml

from novafabric.capture import workload_hooks as wh
from novafabric.capture.hooks import _BUILT_IN_HOOKS
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.evidence.completeness import compute_completeness, compute_coverage
from novafabric.runners._sitecustomize import HOOK_LOADER

_SCHEMA = Path(__file__).parents[2] / "src/novafabric/schemas/run-capsule.schema.json"


def _capture(tmp_path: Path, command: list[str], **options: Any) -> tuple[Path, dict[str, Any]]:
    result = CaptureOrchestrator(base_dir=tmp_path / "runs", **options).run(command=command)
    manifest: dict[str, Any] = yaml.safe_load((result.capsule_dir / "capsule.yaml").read_text())
    jsonschema.validate(manifest, json.loads(_SCHEMA.read_text()))
    assert not list(result.capsule_dir.glob(".capture-hooks*")), "a report was left behind"
    return result.capsule_dir, manifest


def _hooks(manifest: dict[str, Any]) -> list[str]:
    return str(manifest["metadata"][wh.WIRE_CAPTURE_HOOKS_KEY]).split(", ")


def test_a_python_workload_lists_its_active_hooks(tmp_path: Path) -> None:
    capsule, manifest = _capture(tmp_path, [sys.executable, "-c", "pass"])

    # Hard dependencies of NovaFabric, or its own: there in every environment.
    assert {"novafabric.capture.record", "httpx", "urllib.request"} <= set(_hooks(manifest))
    assert "wire_capture" not in manifest["metadata"]
    assert compute_completeness(capsule, "r").active_hooks == _hooks(manifest)
    assert compute_coverage(capsule, "r").not_captured == []


@pytest.mark.parametrize(
    "command",
    [["sh", "-c", "exit 0"], [sys.executable, "-I", "-c", "pass"]],
    ids=["not-python", "isolated-python"],
)
def test_a_workload_without_hooks_never_reads_as_no_calls(
    tmp_path: Path, command: list[str]
) -> None:
    capsule, manifest = _capture(tmp_path, command)

    assert (manifest["status"], manifest["model_call_count"]) == ("success", 0)
    assert manifest["metadata"]["wire_capture"] == "not-reported"
    assert "does not mean that no call was made" in manifest["metadata"]["wire_capture_reason"]
    assert compute_completeness(capsule, "r").active_hooks == []
    [stated] = compute_coverage(capsule, "r").not_captured
    assert "not-reported" in stated and "model and tool calls" in stated


@pytest.mark.parametrize(
    ("wire_capture", "gap"),
    [("unavailable", True), ("none-active", True), ("skipped-concurrent", True),
     ("installed", False), ("[not a string]", False)],
)
def test_coverage_names_the_gap_whoever_recorded_it(
    tmp_path: Path, wire_capture: str, gap: bool
) -> None:
    # `unavailable` is what the Kubernetes runner writes on the submitting host.
    (tmp_path / "capsule.yaml").write_text(f"metadata:\n  wire_capture: {wire_capture}\n")

    report = compute_coverage(tmp_path, "r")
    assert bool(report.not_captured) is gap
    assert {s.state for s in report.streams if s.stream == "model-calls.jsonl"} == {"unknown"}


def test_a_hook_install_that_fails_is_not_reported_as_active(tmp_path: Path) -> None:
    # What an image with a broken or missing NovaFabric does: the loader's import fails.
    broken = tmp_path / "site" / "novafabric"
    broken.mkdir(parents=True)
    (broken / "__init__.py").write_text("raise ImportError('not usable here')\n")
    # The loader's directory stays first on PYTHONPATH; the broken package follows it.
    shell = f'PYTHONPATH="${{PYTHONPATH%%:*}}:{broken.parent}" exec "{sys.executable}" -c pass'
    capsule, manifest = _capture(tmp_path, ["sh", "-c", shell])

    assert "hook install failed" in (capsule / "outputs" / "stderr.txt").read_text()
    assert (manifest["status"], manifest["metadata"]["wire_capture"]) == (
        "success", "not-reported",
    )


def test_a_killed_process_has_already_reported(tmp_path: Path) -> None:
    _, manifest = _capture(tmp_path, [sys.executable, "-c", "import os; os._exit(0)"])

    assert "httpx" in _hooks(manifest)


def test_fast_emit_lists_only_what_was_imported(tmp_path: Path) -> None:
    _, idle = _capture(tmp_path / "a", [sys.executable, "-c", "pass"], fast_emit=True)
    _, used = _capture(tmp_path / "b", [sys.executable, "-c", "import httpx"], fast_emit=True)

    assert idle["metadata"]["wire_capture"] == "none-active"
    assert "--fast-emit" in idle["metadata"]["wire_capture_reason"]
    assert "httpx" in _hooks(used) and "openai" not in _hooks(used)


def test_a_command_that_never_started_made_no_call(tmp_path: Path) -> None:
    _, manifest = _capture(tmp_path, [str(tmp_path / "no-such-program")])

    assert manifest["error"]["type"] == "WorkloadNotStarted"
    assert "wire_capture" not in manifest.get("metadata", {})


_WAITS = """
import os, sys, time
open(sys.argv[1], "w").write(str(os.getpid()))
time.sleep(300)
"""


def test_a_pod_restarted_half_way_leaves_no_claim_and_spoils_no_later_run(tmp_path: Path) -> None:
    """The container is killed while its workload runs; the next one shares the volume."""
    store, ready = tmp_path / "runs", tmp_path / "pid"
    nova = [sys.executable, "-m", "novafabric.cli.main", "capture", "-o", str(store), "--"]
    first = subprocess.Popen(  # noqa: S603
        [*nova, sys.executable, "-c", _WAITS, str(ready)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
    )
    workload = 0
    try:
        deadline = time.monotonic() + 60
        while not (ready.exists() and ready.read_text()):
            assert first.poll() is None and time.monotonic() < deadline
            time.sleep(0.05)
        workload = int(ready.read_text())
    finally:  # nothing in a killed container gets to clean up
        first.kill()
        if workload:
            os.kill(workload, signal.SIGKILL)
        first.wait(timeout=60)

    (killed,) = (d for d in store.iterdir() if d.is_dir())
    left = sorted(p.name for p in killed.iterdir())
    assert any(name.startswith(wh.HOOKS_PREFIX) for name in left)  # it had reported
    assert "capsule.yaml" not in left
    assert compute_coverage(killed, "r").capture_incomplete == "no-manifest"

    _, manifest = _capture(tmp_path, ["sh", "-c", "exit 0"])
    assert manifest["metadata"]["wire_capture"] == "not-reported"  # not the first run's hooks
    assert sorted(p.name for p in killed.iterdir()) == left


#: Cuts off the report of its own process, which is written before the program starts. A
#: normal exit writes it again, so the programs below end the way a killed one does.
_CORRUPTS = """
import glob, os
(report,) = glob.glob(os.environ["NOVAFABRIC_CAPSULE_DIR"] + "/.capture-hooks.workload.*")
open(report, "wb").write(b'{"hooks": ["openai"')
"""


def test_a_corrupt_report_is_not_a_claim_and_not_a_failure(tmp_path: Path) -> None:
    capsule, manifest = _capture(tmp_path, [sys.executable, "-c", _CORRUPTS + "os._exit(0)"])

    assert manifest["status"] == "success"
    assert manifest["metadata"]["wire_capture"] == "not-reported"
    assert "its report was not readable" in manifest["metadata"]["wire_capture_reason"]
    assert compute_completeness(capsule, "r").active_hooks == []


def test_a_corrupt_report_does_not_hide_a_good_one(tmp_path: Path) -> None:
    program = _CORRUPTS + (
        "import subprocess, sys\nsubprocess.run([sys.executable, '-c', 'pass'])\nos._exit(0)"
    )
    _, manifest = _capture(tmp_path, [sys.executable, "-c", program])

    assert "httpx" in _hooks(manifest)


# ── the report is input from the recorded process ────────────────────────────


@pytest.mark.parametrize(
    "content",
    [b"", b"[]", b'{"hooks": "openai"}', b'{"hooks": ["openai", "made-up"]}',
     b'{"hooks": [["openai"]]}', b'{"hooks": ["openai"]}' + b" " * wh.MAX_REPORT_BYTES],
    ids=["empty", "list", "string", "unknown-name", "nested", "too-large"],
)
def test_an_invalid_report_counts_as_none_and_is_removed(tmp_path: Path, content: bytes) -> None:
    report = tmp_path / f"{wh.HOOKS_PREFIX}1-aa.json"
    report.write_bytes(content)

    assert wh.collect_active_hooks(tmp_path) is None
    assert not report.exists()


def test_a_planted_link_is_removed_and_its_target_kept(tmp_path: Path) -> None:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    target = tmp_path / "target.json"
    target.write_text('{"hooks": ["openai"]}')
    (capsule / f"{wh.HOOKS_PREFIX}1-aa.json").symlink_to(target)

    assert wh.collect_active_hooks(capsule) is None
    assert target.exists() and not list(capsule.iterdir())


def test_reports_are_a_union_in_a_fixed_order(tmp_path: Path) -> None:
    assert wh.report_active_hooks(tmp_path, {"httpx", "not-a-hook"})
    assert wh.report_active_hooks(tmp_path, {"openai"})
    assert wh.report_active_hooks(tmp_path, set())

    assert wh.collect_active_hooks(tmp_path) == ("openai", "httpx")
    assert wh.collect_active_hooks(tmp_path) is None  # read once


def test_an_update_never_creates_a_file_in_a_finished_capsule(tmp_path: Path) -> None:
    report = wh.report_active_hooks(tmp_path, set())
    assert report is not None
    wh.update_report(report, {"mcp"})
    assert wh.collect_active_hooks(tmp_path) == ("mcp",)

    wh.update_report(report, {"mcp"})
    assert not list(tmp_path.iterdir())


def test_a_directory_that_cannot_be_written_does_not_stop_the_workload(tmp_path: Path) -> None:
    assert wh.report_active_hooks(tmp_path / "gone", {"mcp"}) is None
    assert wh.collect_active_hooks(tmp_path / "gone") is None


# ── host and workload with different NovaFabric versions ─────────────────────


def test_the_loader_of_an_older_host_leaves_no_report_behind(tmp_path: Path) -> None:
    # That host calls only `register_workload_flush`, and seals what is in the directory.
    program = (
        "import sys; from pathlib import Path\n"
        "from novafabric.capture.workload_health import register_workload_flush\n"
        "register_workload_flush(Path(sys.argv[1]))\n"
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("NOVAFABRIC_")}
    subprocess.run([sys.executable, "-c", program, str(tmp_path)], env=env, check=True)  # noqa: S603

    assert not list(tmp_path.iterdir())


def test_an_older_workload_that_cannot_report_still_has_its_hooks(tmp_path: Path) -> None:
    # An image whose NovaFabric has no `start_hooks_report`: the rest of the loader runs.
    program = (
        "import os, sys\n"
        "import novafabric.capture.workload_hooks as wh\n"
        "vars(wh).pop('start_hooks_report', None)\n"
        "os.environ['NOVAFABRIC_CAPSULE_DIR'] = sys.argv[1]\n"
        "exec(sys.argv[2])\n"
        "from novafabric.capture.hooks import active_hooks\n"
        "print(','.join(active_hooks()))\n"
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("NOVAFABRIC_")}
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", program, str(tmp_path), HOOK_LOADER],
        env=env, check=True, capture_output=True, text=True,
    )

    assert "httpx" in done.stdout
    assert "hook install failed" not in done.stderr
    assert not list(tmp_path.glob(".capture-hooks*"))


# ── calls that something recorded although no process reported its hooks ─────

_RECORDS = """
import os
open(os.environ["NOVAFABRIC_CAPSULE_DIR"] + "/tool-calls.jsonl", "a").write("{}\\n")
"""


def test_recorded_calls_without_a_known_hook_do_not_read_as_an_empty_stream(
    tmp_path: Path,
) -> None:
    # What `nova api-proxy` or an older NovaFabric in the image leaves.
    capsule, manifest = _capture(tmp_path, [sys.executable, "-I", "-c", _RECORDS])

    assert manifest["tool_call_count"] == 1
    assert manifest["metadata"]["wire_capture"] == "not-reported"
    reason = manifest["metadata"]["wire_capture_reason"]
    assert "calls were recorded" in reason and "may be missing" in reason
    assert "count of 0" not in reason
    [stated] = compute_coverage(capsule, "r").not_captured
    assert "calls were recorded" in stated and "others may be missing" in stated
    assert "empty stream" not in stated and "not-reported" in stated


@pytest.mark.parametrize("hooks", [None, ()], ids=["not-reported", "none-active"])
def test_the_reason_depends_on_whether_calls_were_recorded(hooks: tuple[str, ...] | None) -> None:
    none, some = (wh.wire_capture_metadata(hooks, calls_recorded=r) for r in (False, True))
    assert none["wire_capture"] == some["wire_capture"]
    assert "does not mean that no call was made" in none["wire_capture_reason"]
    assert "does not mean that no call was made" not in some["wire_capture_reason"]
    assert "calls were recorded" in some["wire_capture_reason"]


def test_every_built_in_hook_has_its_name() -> None:
    assert wh.HOOK_NAMES == (*(sdk for sdk, _, _ in _BUILT_IN_HOOKS), wh.PLUGIN)
