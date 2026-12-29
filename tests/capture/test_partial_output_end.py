"""A cut or stopped output stream loses its unfinished end, after every stage has run.

The stages see the stream as it was: only the stored bytes past the last whole value are
removed, so what the scanner, the maskers and ``--pii-subject`` decide does not change.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.capture import _output_tail, secrets
from novafabric.capture._output_tail import OutputWatch, _cut_point
from novafabric.capture.orchestrator import CaptureOrchestrator, CaptureResult
from novafabric.masking import load_project_pipeline
from novafabric.runners import _local, _poll
from novafabric.runners._poll import read_log_pair
from novafabric.runners._types import RunnerJobResult

# Fake values, built from two pieces so no scanner reads this file as holding one.
_TOKEN = "gh" + "p_" + "Ab12" * 9
_ADDRESS = "some.one" + "@" + "example.org"
_KEY_LINE = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC" * 2 + "\n"
_KEY = (
    "-----BEGIN " + "PRIVATE KEY-----\n" + _KEY_LINE * 6 + "-----END " + "PRIVATE KEY-----\n"
)
_LINES = "ok line\n" * 20


def _lower_the_cap(monkeypatch: pytest.MonkeyPatch, cap: int) -> None:
    # As at the real sizes: a capped stream plus its cap line is over the scan's bound.
    monkeypatch.setattr(_local, "OUTPUT_CAP_BYTES", cap)
    monkeypatch.setattr(secrets, "MAX_ARTIFACT_SCAN_BYTES", cap)


def _capture(
    tmp_path: Path, data: bytes, *, end: str = "", args: tuple[str, ...] = (), **kwargs: Any
) -> CaptureResult:
    (tmp_path / "in").write_bytes(data)
    script = f"cat {tmp_path / 'in'}; {end}"
    return CaptureOrchestrator(base_dir=tmp_path / "runs", **kwargs).run(
        ["sh", "-c", script, "sh", *args], timeout_s=3 if "sleep" in end else 30
    )


def _stored(result: CaptureResult, stream: str = "stdout") -> bytes:
    """The stored stream; its digests in the proof and the manifest are its own."""
    ref = f"outputs/{stream}.txt"
    data = (result.capsule_dir / ref).read_bytes()
    digest = "sha256:" + hashlib.sha256(data).hexdigest()
    proof = json.loads((result.capsule_dir / "redaction-proof.json").read_text())
    manifest = yaml.safe_load((result.capsule_dir / "capsule.yaml").read_text())
    assert [t["hash_after_redaction"] for t in proof["targets"] if t["ref"] == ref] == [digest]
    assert manifest["evidence_digests"][ref]["sha256"] == digest
    chain = proof.pop("chain_hash")
    assert secrets.recompute_chain_hash(proof)["chain_hash"] == chain
    return data


def _cap_line(dropped: int, cap: int) -> bytes:
    return (
        f"\n[novafabric] {dropped} byte(s) of stdout not kept (capture keeps the first {cap})\n"
    ).encode()


@pytest.mark.parametrize(
    "before", [_LINES, _LINES + "a b c "], ids=["own-line", "same-line"]
)
def test_the_cap_keeps_no_part_of_a_value_and_loses_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, before: str
) -> None:
    cap = len(before) + 10
    _lower_the_cap(monkeypatch, cap)
    data = (before + _TOKEN + " tail\n").encode()
    result = _capture(tmp_path, data)

    assert _stored(result) == before.encode() + _cap_line(len(data) - len(before), cap)
    assert result.output_incomplete


@pytest.mark.parametrize(
    "into", [0, 3, 4], ids=["after-a-line-break", "after-a-word", "after-a-space"]
)
def test_a_cap_between_words_removes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, into: int
) -> None:
    cap = len(_LINES) + into
    _lower_the_cap(monkeypatch, cap)
    data = (_LINES + "two word tail\n").encode()
    result = _capture(tmp_path, data)

    assert _stored(result) == data[:cap] + _cap_line(len(data) - cap, cap)


def test_a_private_key_across_the_cap_keeps_no_body_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _lower_the_cap(monkeypatch, len(_LINES) + 150)
    result = _capture(tmp_path, (_LINES + _KEY).encode())

    text = _stored(result)
    assert text.startswith((_LINES + "-----BEGIN " + "PRIVATE KEY-----\n\n[novafabric]").encode())
    proof = json.loads((result.capsule_dir / "redaction-proof.json").read_text())
    assert "private-key" in {f["rule_id"] for f in proof["findings"]}  # the scan still saw it


@pytest.mark.parametrize(
    "earlier", ["", "x y\n" + _KEY], ids=["unchanged-before", "a-key-redacted-before"]
)
def test_an_end_the_scan_rewrote_is_cut_to_the_line_break(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, earlier: str
) -> None:
    before = earlier + _LINES + "password="
    _lower_the_cap(monkeypatch, len(before) + 9)
    result = _capture(tmp_path, (before + "hunter2" + "longvalue99\n").encode())

    text = _stored(result)
    assert b"ok line\n\n[novafabric]" in text
    assert b"password" not in text


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("stop", ["kill -9 $$", "exec sleep 30", "cap"], ids=["killed", "timeout", "cap"])
def test_a_key_collapsed_to_one_marker_takes_no_earlier_line_with_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stop: str, newline: str
) -> None:
    # The unfinished end is many lines as written and one marker as redacted, and an
    # earlier secret means the file cannot be compared with what was written.
    key_id = "AK" + "IA" + "Q3EGDMVNHT7XKP2Z"
    long_record = '{"text": "' + "word " * 200 + '"}'
    records = [f"row {i} ok" for i in range(40)] + [long_record] * 30
    before = newline.join(
        [*records, "id " + key_id, *records, "-----BEGIN " + "PRIVATE KEY-----", ""]
    )
    body = "".join(f"MIIEvQIBADANBgkqhkiG9w0BAQEFAASC{i:032d}{newline}" for i in range(51))
    data = (before + body).encode()
    if stop == "cap":
        cap = len(before) + 40 * (len(body) // 51) + 20
        _lower_the_cap(monkeypatch, cap)
        result = _capture(tmp_path, data)
    else:
        result = _capture(tmp_path, data, end=stop)

    text = _stored(result)
    assert key_id.encode() not in text and b"MIIE" not in text
    lines = text.split(newline.encode())
    written = before.encode().split(newline.encode())[:-1]
    assert len([line for line in lines[: len(written)] if line in written]) == len(written) - 1
    note = _cap_line(len(data) - len(before), cap) if stop == "cap" else b""
    assert text.endswith(b"PRIVATE KEY-----" + newline.encode() + note)


@pytest.mark.parametrize("stop", ["kill -9 $$", "cap"], ids=["killed", "cap"])
@pytest.mark.parametrize(
    "last", ["api... ", "(api_key="], ids=["key-reaches-the-end", "key-stops-before-it"]
)
def test_a_line_the_key_rule_took_is_not_found_earlier_in_the_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stop: str, last: str
) -> None:
    # "Done" after an unclosed key is read as more of its body, so the redacted file
    # holds only the earlier "Done", far from the end.
    work = "Done\n" + "".join(f"work line {i} ok\n" for i in range(500))
    begin = "-----BEGIN " + "PRIVATE KEY-----\n"
    data = (work + begin + _KEY_LINE * 3 + "Done\n" + last + _TOKEN[:30]).encode()
    if stop == "cap":
        _lower_the_cap(monkeypatch, len(data))
        result = _capture(tmp_path, data + b"rest of it\n")
    else:
        result = _capture(tmp_path, data, end=stop)

    text = _stored(result)
    assert text.startswith(work.encode())
    assert _TOKEN[:12].encode() not in text and b"MIIE" not in text


@pytest.mark.timeout(10)
def test_many_taken_lines_do_not_stall_the_search_for_the_cut() -> None:
    # Each of the taken lines ends every line of a long output.
    filler = b"x a\n" * (1 << 20)
    begin = b"-----BEGIN " + b"PRIVATE KEY-----\n"
    last = b"api... " + _TOKEN[:30].encode()  # the rule takes "api", cut short
    stored = filler + begin + _KEY_LINE.encode() + b"a\n" * 64 + last
    kept = filler + begin + b"[REDACTED:private-key]... [REDACTED:x]"

    cut, removed = _cut_point(kept, len(kept), stored, len(stored), len(last))

    assert (cut, removed) == (len(filler + begin), len(stored) - len(filler + begin))


@pytest.mark.parametrize(
    ("args", "extra_env"),
    [(("--password", "my own phrase here"), {}), ((), {"X": "my own phrase here"})],
    ids=["secret-flag", "extra-env"],
)
def test_a_value_of_the_run_is_not_split(
    args: tuple[str, ...], extra_env: dict[str, str]
) -> None:
    watch = OutputWatch(["run", *args], extra_env, False)
    before = b"ok line\n"
    value = b"my own phrase here"

    assert watch.partial_length(before + value[:9], value[9:]) == 9
    assert watch.partial_length(before + value[:9]) == 9  # stopped while writing it


def test_a_key_still_being_written_is_part_of_the_end() -> None:
    watch = OutputWatch(["run"], {}, False)
    begin = "-----BEGIN " + "PRIVATE KEY-----\n"
    data = ("start\n" + begin + _KEY_LINE * 2).encode()

    assert watch.partial_length(data) == 2 * len(_KEY_LINE)


@pytest.mark.parametrize(
    "end", ["kill -9 $$", "exit 143", "exec sleep 30"], ids=["killed", "143", "timeout"]
)
def test_a_stopped_workload_loses_only_its_unfinished_end(tmp_path: Path, end: str) -> None:
    result = _capture(tmp_path, ("start\nvalue " + _TOKEN[:24]).encode(), end=end)

    assert _stored(result) == b"start\nvalue "
    assert result.incomplete_streams == ("stdout",)


@pytest.mark.parametrize("end", ["", "exit 1"], ids=["success", "failure"])
def test_a_workload_that_ended_by_itself_keeps_its_output(tmp_path: Path, end: str) -> None:
    result = _capture(tmp_path, b"start\nlast word", end=end)

    assert _stored(result) == b"start\nlast word"
    assert not result.output_incomplete


def test_with_maskers_the_whole_unfinished_line_goes(tmp_path: Path) -> None:
    result = _capture(
        tmp_path, ("start\nmail " + _ADDRESS[:9] + " x").encode(), end="kill -9 $$",
        masking_pipeline=load_project_pipeline(None, ("novafabric-email",)),
    )

    assert _stored(result) == b"start\n"


def test_maskers_still_handle_a_capped_stream_the_scan_shrank(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _LINES + _KEY + "to " + _ADDRESS + "\n"
    cap = len(before) + 6
    _lower_the_cap(monkeypatch, cap)
    data = (before + "Jane Doe tail\n").encode()
    result = _capture(
        tmp_path, data, masking_pipeline=load_project_pipeline(None, ("novafabric-email",))
    )

    text = _stored(result)
    assert _ADDRESS.encode() not in text
    assert b"Jane" not in text
    assert text.endswith(b"\n" + _cap_line(len(data) - len(before), cap))


def test_a_withheld_stream_is_left_as_the_stage_left_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.pii.capture_stage import SubjectEnvelopeStage

    # One line over the scan's bound: the stage cannot protect it, so it withholds the file.
    line = "ok word " * 20
    _lower_the_cap(monkeypatch, len(line) + 10)
    monkeypatch.setattr(secrets, "MAX_ARTIFACT_SCAN_BYTES", len(line) - 10)
    result = _capture(
        tmp_path, (line + _TOKEN + "\n").encode(),
        masking_pipeline=SubjectEnvelopeStage(_ADDRESS, pepper=b"p" * 16),
    )

    assert b"withheld" in (result.capsule_dir / "outputs/stdout.txt").read_bytes()


# ── a batch scheduler writes after the job's output ──────────────────────────

_LSF_REPORT = (
    "\n" + "-" * 60 + "\nSender: LSF System <lsfadmin@host>\n"
    "Subject: Job 1: <w> in cluster <c> Exited\n\nExited with exit code 143.\n\n"
    "The output (if any) is above this job summary.\n"
)
_SLURM_NOTE = (
    "slurmstepd: error: *** JOB 1 ON node01 CANCELLED AT 2026-01-01T00:00:00 ***\n"
)
_SLURM_NOTES = "srun: forcing job termination\n" + _SLURM_NOTE
_PBS_NOTE = "=>> PBS: job killed: walltime 2 exceeded limit 1\n"
_PART = _TOKEN[:20]


class _JobRunner:
    """Stands in for a batch runner: the job's log is on disk and was stopped."""

    name = "slurm"

    def __init__(self, log: Path, *, status: str = "killed", code: int = 143) -> None:
        self.log, self.status, self.code = log, status, code

    def run(self, spec: Any) -> RunnerJobResult:
        out, err = read_log_pair(self.log, self.log.with_suffix(".err"), metadata={})
        return RunnerJobResult(
            exit_code=self.code, runner_status=self.status, stdout=out, stderr=err,
            runner_metadata={},
        )


def _job(
    tmp_path: Path, log: str, *, orchestrator: dict[str, Any] | None = None, **runner: Any
) -> CaptureResult:
    path = tmp_path / "job.out"
    path.write_text(log)
    capture = CaptureOrchestrator(base_dir=tmp_path / "runs", **(orchestrator or {}))
    capture._runner = _JobRunner(path, **runner)
    return capture.run(["true"])


@pytest.mark.parametrize("after", [_LSF_REPORT, _SLURM_NOTE, _SLURM_NOTES, _PBS_NOTE],
                         ids=["lsf", "slurm", "slurm-srun", "pbs"])
@pytest.mark.parametrize("before", [_LINES, _LINES + "token is "], ids=["own", "same"])
def test_a_stopped_job_loses_the_unfinished_end_before_the_schedulers_text(
    tmp_path: Path, before: str, after: str
) -> None:
    result = _job(tmp_path, before + _PART + after)

    assert _stored(result).decode() == before + after
    assert result.output_incomplete


@pytest.mark.parametrize("after", [_LSF_REPORT, _SLURM_NOTE], ids=["lsf", "slurm"])
def test_a_stopped_job_that_ended_its_last_line_keeps_it(tmp_path: Path, after: str) -> None:
    result = _job(tmp_path, _LINES + after)

    assert _stored(result).decode() == _LINES + after


def test_a_jobs_own_line_that_starts_like_a_note_is_still_its_output(tmp_path: Path) -> None:
    result = _job(tmp_path, _LINES + "srun: token is " + _PART)

    assert _stored(result).decode() == _LINES + "srun: token is "


def test_a_job_that_ended_by_itself_keeps_its_end_before_the_report(tmp_path: Path) -> None:
    result = _job(tmp_path, _LINES + _PART + _LSF_REPORT, status="completed", code=1)

    assert _stored(result).decode() == _LINES + _PART + _LSF_REPORT


def test_a_report_the_scan_rewrote_is_still_found(tmp_path: Path) -> None:
    report = _LSF_REPORT.replace("Exited with", f"token {_TOKEN}\nExited with")
    result = _job(tmp_path, _LINES + _PART + report)

    text = _stored(result).decode()
    assert _PART not in text and _TOKEN not in text
    assert text.startswith(_LINES + "\n" + "-" * 60)
    assert text.endswith("is above this job summary.\n")


def test_a_report_a_masker_rewrote_beyond_recognition_goes_with_the_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_output_tail, "_own_lines_start", lambda *a: None)
    result = _job(tmp_path, _LINES + _PART + _SLURM_NOTE)

    assert _stored(result).decode() == _LINES


@pytest.mark.parametrize("extra", [0, 40], ids=["cap-in-the-report", "report-past-the-cap"])
def test_a_cap_inside_the_report_still_cuts_the_jobs_unfinished_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: int
) -> None:
    log = _LINES + _PART + _LSF_REPORT
    cap = len(_LINES + _PART) + 70 + extra
    _lower_the_cap(monkeypatch, cap)
    result = _job(tmp_path, log)

    text = _stored(result).decode()
    assert _PART not in text
    assert text.startswith(_LINES + "\n" + "-" * 60)


def test_a_workload_line_like_a_scheduler_note_does_not_hide_a_cap_cut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _LINES + "srun: "
    cap = len(before) + 10
    _lower_the_cap(monkeypatch, cap)
    monkeypatch.setattr(_poll, "LOOKAHEAD_BYTES", 8)
    data = before + _TOKEN + " tail\n"
    result = _job(tmp_path, data)

    assert _stored(result).startswith(before.encode() + b"\n[novafabric] ")
