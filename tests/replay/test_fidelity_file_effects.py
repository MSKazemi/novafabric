"""The ``file_effects`` fidelity check over synthetic capsules (corpus S6, ADR-0321 amendment).

Every recorded file the replay wrote again must hold, after the replay, the content it
held after the recording. A recorded file the replay never touched is not judged. A
record that is present but unusable (incomplete, redacted, rebound), or replay writes
that were not observed, make the check ``null`` and the verdict ``not_compared``; a
capsule with no record at all lists the check in ``unchecked``.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest
import yaml
from _observed_launch import OBSERVED_LAUNCH, root_events

from novafabric.capture.file_effects import OBSERVED_OPERATIONS, resolve_recorded_path
from novafabric.replay._contract import summarize
from novafabric.replay._fidelity import (
    compute_fidelity,
    file_effects_check,
    recorded_file_signatures,
)

#: "The replay wrote every recorded file again" (the default of the helpers below).
ALL = object()


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _entry(path: str, data: bytes | None) -> dict[str, Any]:
    if data is None:
        return {"path": path, "state": "absent"}
    return {"path": path, "state": "file", "sha256": _sha(data), "size_bytes": len(data)}


def _capsule(
    tmp_path: Path,
    files: list[dict[str, Any]] | None,
    *,
    complete: bool = True,
    reason: str | None = None,
    raw: bytes | None = None,
    bind: str | None = None,
    excluded: list[dict[str, str]] | None = None,
    operations: tuple[str, ...] | None = OBSERVED_OPERATIONS,
) -> tuple[Path, dict[str, Any]]:
    capsule = tmp_path / "capsule"
    (capsule / "outputs").mkdir(parents=True)
    (capsule / "outputs" / "stdout.txt").write_bytes(b"hi\n")
    manifest: dict[str, Any] = {
        "run_id": "R1", "capture_mode": "cli-wrapper", "exit_code": 0,
        "evidence_digests": {"outputs/stdout.txt": {"sha256": _sha(b"hi\n"), "size_bytes": 3}},
    }
    if files is not None or raw is not None:
        doc: dict[str, Any] = {
            "schema": "novafabric.file-effects/1", "observer": "python-open-audit-hook",
            "complete": complete, "files": files or [],
        }
        if reason:
            doc["reason"] = reason
        if operations is not None:
            doc["operations"] = list(operations)
        if excluded:
            doc["excluded"] = excluded
        data = raw if raw is not None else json.dumps(doc).encode()
        (capsule / "file-effects.json").write_bytes(data)
        manifest["evidence_digests"]["file-effects.json"] = {
            "sha256": bind or _sha(data), "size_bytes": len(data)
        }
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    return capsule, manifest


def _dirs(tmp_path: Path) -> tuple[Path, Path]:
    cwd, home = tmp_path / "work", tmp_path / "home"
    cwd.mkdir()
    home.mkdir()
    return cwd, home


def _recorded_abs(capsule: Path, cwd: Path, home: Path) -> set[str]:
    try:
        doc = json.loads((capsule / "file-effects.json").read_text())
        files = doc["files"]
    except (OSError, ValueError, KeyError, TypeError):
        return set()
    return {str(resolve_recorded_path(f["path"], cwd=cwd, home=home)) for f in files}


def _written(capsule: Path, cwd: Path, home: Path, written: Any) -> set[str]:
    return _recorded_abs(capsule, cwd, home) if written is ALL else set(written)


def _check(capsule: Path, manifest: dict[str, Any], cwd: Path, home: Path,
           proof: dict[str, Any] | None = None, written: Any = ALL) -> dict[str, Any]:
    return file_effects_check(
        capsule, manifest, proof, cwd=cwd, home=home,
        replay_writes=(_written(capsule, cwd, home, written), None),
    ).as_dict()


def _events(paths: set[str] | None, *, capped: bool = False) -> list[dict[str, Any]]:
    out = root_events()
    if paths is not None:
        out.append({"event": "file_observer_installed", "pid": 1})
        out.append({"event": "files_written", "pid": 1, "paths": sorted(paths),
                    "capped": capped})
    return out


def _verdict(capsule: Path, manifest: dict[str, Any], cwd: Path, home: Path,
             events: list[dict[str, Any]] | None = None) -> Any:
    if events is None:
        events = _events(_recorded_abs(capsule, cwd, home))
    report = summarize([], [], events, divergence_policy="fail", substitute_tools=True,
                       launched_program=OBSERVED_LAUNCH)
    return compute_fidelity(
        capsule_dir=capsule, manifest=manifest, model_calls=[], tool_calls=[],
        events=events, report=report, exit_code=0, run_error=None,
        stdout=b"hi\n", stderr=b"", replay_capsule=None, cwd=cwd, home=home,
    )


def test_files_left_as_the_recording_left_them_are_equal(tmp_path: Path) -> None:
    cwd, home = _dirs(tmp_path)
    outside = tmp_path / "outside" / "ledger.txt"
    outside.parent.mkdir()
    (cwd / "out.json").write_bytes(b'{"a": 1}')
    outside.write_bytes(b"row\n")
    (home / "notes.txt").write_bytes(b"n")
    capsule, manifest = _capsule(tmp_path, [
        _entry("out.json", b'{"a": 1}'),
        _entry(str(outside), b"row\n"),
        _entry("~/notes.txt", b"n"),
    ])
    check = _check(capsule, manifest, cwd, home)
    assert (check["equal"], check["recorded"], check["replayed"]) == (True, 3, 3), check
    assert check["finding"] == "matched"
    fidelity = _verdict(capsule, manifest, cwd, home)
    assert fidelity.verdict == "faithful", fidelity.as_dict()


def test_a_repeated_append_diverges_and_names_the_file(tmp_path: Path) -> None:
    """Corpus S6 in miniature: the replay appended to the ledger a second time."""
    cwd, home = _dirs(tmp_path)
    ledger = tmp_path / "outside" / "ledger.txt"
    ledger.parent.mkdir()
    ledger.write_bytes(b"row\nrow\n")
    capsule, manifest = _capsule(tmp_path, [_entry(str(ledger), b"row\n")])
    check = _check(capsule, manifest, cwd, home)
    assert check["equal"] is False
    assert check["differences"] == [{
        "path": str(ledger), "recorded": _sha(b"row\n"), "replayed": _sha(b"row\nrow\n"),
    }]
    assert str(ledger) in check["note"]
    fidelity = _verdict(capsule, manifest, cwd, home)
    assert fidelity.verdict == "diverged"
    assert fidelity.failing_checks == ["file_effects"]


@pytest.mark.parametrize("now,expected", [
    (None, "absent"),  # the replay did not produce the output, or deleted it
    (b"other", _sha(b"other")),
])
def test_a_missing_or_changed_output_diverges(
    tmp_path: Path, now: bytes | None, expected: str
) -> None:
    cwd, home = _dirs(tmp_path)
    if now is not None:
        (cwd / "out.json").write_bytes(now)
    capsule, manifest = _capsule(tmp_path, [_entry("out.json", b"recorded")])
    check = _check(capsule, manifest, cwd, home)
    assert check["equal"] is False
    assert check["differences"][0]["replayed"] == expected


def test_a_file_the_recording_removed_that_the_replay_left_diverges(tmp_path: Path) -> None:
    cwd, home = _dirs(tmp_path)
    (cwd / "tmp.part").write_bytes(b"x")
    capsule, manifest = _capsule(tmp_path, [_entry("tmp.part", None)])
    check = _check(capsule, manifest, cwd, home)
    assert check["equal"] is False
    assert check["differences"][0]["recorded"] == "absent"


def test_a_capsule_without_a_record_is_not_compared(tmp_path: Path) -> None:
    """A capsule from before file effects were recorded: nothing shows which files the
    run wrote, so the required comparison was not made."""
    cwd, home = _dirs(tmp_path)
    capsule, manifest = _capsule(tmp_path, None)
    check = _check(capsule, manifest, cwd, home)
    assert (check["equal"], check["finding"]) == (None, "not_observed")
    assert "no file-effects.json" in check["note"]
    fidelity = _verdict(capsule, manifest, cwd, home)
    assert fidelity.verdict == "not_compared"
    assert fidelity.uncompared_checks == ["file_effects"]
    assert "unchecked" not in fidelity.as_dict()


@pytest.mark.parametrize("mutate,needle", [
    ({"complete": False, "reason": "1 observed process(es) ended without handing off"},
     "incomplete"),
    ({"raw": b"not json"}, "not UTF-8 JSON"),
    ({"raw": b'{"schema": "other/9", "complete": true, "files": []}'}, "unknown schema"),
    ({"bind": "sha256:" + "0" * 64}, "does not match its evidence digest"),
])
def test_an_unusable_record_is_not_compared(
    tmp_path: Path, mutate: dict[str, Any], needle: str
) -> None:
    cwd, home = _dirs(tmp_path)
    capsule, manifest = _capsule(tmp_path, [], **mutate)
    check = _check(capsule, manifest, cwd, home)
    assert check["equal"] is None, check
    assert needle in check["note"]
    # Present but unusable is an inconsistency: fail closed, never "unchecked".
    fidelity = _verdict(capsule, manifest, cwd, home)
    assert fidelity.verdict == "not_compared"
    assert "unchecked" not in fidelity.as_dict()


def test_a_record_listed_but_missing_is_not_compared(tmp_path: Path) -> None:
    cwd, home = _dirs(tmp_path)
    capsule, manifest = _capsule(tmp_path, [])
    (capsule / "file-effects.json").unlink()
    check = _check(capsule, manifest, cwd, home)
    assert check["equal"] is None
    assert "listed in evidence_digests but missing" in check["note"]
    assert _verdict(capsule, manifest, cwd, home).verdict == "not_compared"


@pytest.mark.parametrize("key", ["findings", "masker_findings"])
def test_a_redacted_record_is_not_compared(tmp_path: Path, key: str) -> None:
    """A redacted path no longer names the file the workload wrote."""
    cwd, home = _dirs(tmp_path)
    capsule, manifest = _capsule(tmp_path, [_entry("out.json", b"x")])
    (cwd / "out.json").write_bytes(b"x")
    proof = {key: [{"target_ref": "file-effects.json"}]}
    check = _check(capsule, manifest, cwd, home, proof)
    assert check["equal"] is None
    assert "redaction" in check["note"]
    assert file_effects_check(
        capsule, manifest, proof, cwd=cwd, home=home, replay_writes=(set(), None)
    ).finding == "not_observed"


def test_a_capsule_from_another_capture_mode_is_not_compared(tmp_path: Path) -> None:
    cwd, home = _dirs(tmp_path)
    capsule, manifest = _capsule(tmp_path, [])
    manifest["capture_mode"] = "sdk-decorator"
    assert _check(capsule, manifest, cwd, home)["equal"] is None


def test_a_file_too_large_to_digest_is_not_compared_unless_another_differs(
    tmp_path: Path,
) -> None:
    cwd, home = _dirs(tmp_path)
    big = {"path": "model.bin", "state": "too_large", "size_bytes": 2**31}
    capsule, manifest = _capsule(tmp_path, [big])
    check = _check(capsule, manifest, cwd, home)
    assert check["equal"] is None
    assert "model.bin" in check["note"]
    # A definite difference elsewhere is the stronger, truthful statement.
    capsule2, manifest2 = _capsule(tmp_path / "b", [big, _entry("out.json", b"x")])
    assert _check(capsule2, manifest2, cwd, home)["equal"] is False


def test_a_fifo_at_a_recorded_path_is_never_read(tmp_path: Path) -> None:
    import os

    cwd, home = _dirs(tmp_path)
    os.mkfifo(cwd / "pipe")
    capsule, manifest = _capsule(tmp_path, [_entry("pipe", b"x")])
    check = _check(capsule, manifest, cwd, home)  # returns: O_NONBLOCK, never read
    assert check["equal"] is False
    assert check["differences"][0]["replayed"] == "not_regular"


def test_differences_are_listed_up_to_a_bound(tmp_path: Path) -> None:
    cwd, home = _dirs(tmp_path)
    capsule, manifest = _capsule(tmp_path, [_entry(f"f{i:03}", b"x") for i in range(60)])
    check = _check(capsule, manifest, cwd, home)
    assert check["equal"] is False
    assert len(check["differences"]) == 50
    assert "60 of 60" in check["note"] and "(+10 more)" in check["note"]


# ── only the files the replay wrote again are judged ─────────────────────────


def test_a_recorded_file_the_replay_did_not_touch_is_not_compared(tmp_path: Path) -> None:
    """A served tool wrote it at capture and is (rightly) not run again; it was then
    deleted -- or another run appended to it. Nothing differs that the replay did,
    and nothing was compared either."""
    cwd, home = _dirs(tmp_path)
    (cwd / "side.log").write_bytes(b"something else")
    capsule, manifest = _capsule(tmp_path, [_entry("side.log", b"tool ran\n"),
                                            _entry("out.json", b"x")])
    (cwd / "out.json").write_bytes(b"x")
    check = _check(capsule, manifest, cwd, home, written={str(cwd / "out.json")})
    assert (check["equal"], check["recorded"], check["replayed"]) == (None, 2, 1), check
    assert check["uncompared_files"] == 1 and "side.log" in check["note"]
    events = _events({str(cwd / "out.json")})
    assert _verdict(capsule, manifest, cwd, home, events).verdict == "not_compared"


def test_files_only_the_replay_wrote_are_counted_not_judged(tmp_path: Path) -> None:
    """The documented gap (fidelity control S6b): a new path each run."""
    cwd, home = _dirs(tmp_path)
    (cwd / "out.json").write_bytes(b"x")
    capsule, manifest = _capsule(tmp_path, [_entry("out.json", b"x")])
    check = _check(capsule, manifest, cwd, home,
                   written={str(cwd / "out.json"), str(cwd / "report-2.txt")})
    assert check["equal"] is True
    assert "1 file(s) written only by the replay (advisory)" in check["note"]


def _advisory(fidelity: Any) -> dict[str, Any]:
    (check,) = [c for c in fidelity.as_dict()["checks"]
                if c["name"] == "file_writes_not_recorded"]
    return check


def test_files_only_the_replay_wrote_are_listed_as_an_advisory_difference(
    tmp_path: Path,
) -> None:
    """S6b: reported with their paths, never in the verdict."""
    cwd, home = _dirs(tmp_path)
    (cwd / "out.json").write_bytes(b"x")
    (cwd / "report-2.txt").write_bytes(b"r")
    capsule, manifest = _capsule(tmp_path, [_entry("out.json", b"x")])
    events = _events({str(cwd / "out.json"), str(cwd / "report-2.txt"),
                      str(cwd / "__pycache__" / "m.pyc")})
    fidelity = _verdict(capsule, manifest, cwd, home, events)
    assert fidelity.verdict == "faithful", fidelity.as_dict()
    assert fidelity.advisory_differences == ["file_writes_not_recorded"]
    check = _advisory(fidelity)
    assert check["advisory"] is True and check["equal"] is False
    # Nothing is left out for its name: the observer alone drops the import cache.
    assert check["differences"] == [
        {"path": "__pycache__/m.pyc", "recorded": "not written", "replayed": "absent"},
        {"path": "report-2.txt", "recorded": "not written", "replayed": _sha(b"r")},
    ]
    assert "report-2.txt" in check["note"]


def test_replay_only_writes_are_bounded(tmp_path: Path) -> None:
    cwd, home = _dirs(tmp_path)
    capsule, manifest = _capsule(tmp_path, [])
    events = _events({str(cwd / f"r{i:03}") for i in range(60)})
    check = _advisory(_verdict(capsule, manifest, cwd, home, events))
    assert check["replayed"] == 60 and len(check["differences"]) == 50
    assert "(+10 more)" in check["note"]


@pytest.mark.parametrize("record", [True, False])
def test_replay_only_writes_unknown_is_null(tmp_path: Path, record: bool) -> None:
    """Unobserved replay writes, or no record to tell new paths from recorded ones."""
    cwd, home = _dirs(tmp_path)
    capsule, manifest = _capsule(tmp_path, [] if record else None)
    events = _events(None) if record else _events({str(cwd / "x")})
    check = _advisory(_verdict(capsule, manifest, cwd, home, events))
    assert check["equal"] is None and check["note"]


@pytest.mark.parametrize("events,needle", [
    (_events(None), "not observed"),
    ([*root_events(), {"event": "file_observer_installed", "pid": 7}],
     "ended without reporting"),
    (_events(set(), capped=True), "more files than the observer keeps"),
])
def test_unknown_replay_writes_are_not_compared(
    tmp_path: Path, events: list[dict[str, Any]], needle: str
) -> None:
    cwd, home = _dirs(tmp_path)
    capsule, manifest = _capsule(tmp_path, [_entry("out.json", b"x")])
    fidelity = _verdict(capsule, manifest, cwd, home, events)
    assert fidelity.verdict == "not_compared"
    check = next(c for c in fidelity.as_dict()["checks"] if c["name"] == "file_effects")
    assert check["equal"] is None and needle in check["note"]
    assert "unchecked" not in fidelity.as_dict()


def test_a_complete_record_listing_no_file_is_verified_absence(tmp_path: Path) -> None:
    cwd, home = _dirs(tmp_path)
    capsule, manifest = _capsule(tmp_path, [])
    fidelity = _verdict(capsule, manifest, cwd, home, _events(None))
    assert fidelity.verdict == "faithful", fidelity.as_dict()
    check = _named(fidelity, "file_effects")
    assert (check["equal"], check["finding"]) == (True, "no_file_effects")


# ── a comparison needs something observed to compare ─────────────────────────


def _named(fidelity: Any, name: str) -> dict[str, Any]:
    (check,) = [c for c in fidelity.as_dict()["checks"] if c["name"] == name]
    return check


@pytest.mark.parametrize("written", [ALL, ()])
def test_an_absent_file_with_no_observed_cause_is_not_compared(
    tmp_path: Path, written: Any
) -> None:
    """Neither removed nor renamed: unknown, not temporary -- whether or not the
    replay opens it again."""
    cwd, home = _dirs(tmp_path)
    capsule, manifest = _capsule(tmp_path, [_entry("gone.tmp", None)])
    names = _recorded_abs(capsule, cwd, home) if written is ALL else set()
    fidelity = _verdict(capsule, manifest, cwd, home, _events(names))
    check = _named(fidelity, "file_effects")
    assert (check["equal"], check["finding"]) == (None, "not_observed")
    assert "why it is absent is not known" in check["note"] or "not compared" in check["note"]
    assert fidelity.verdict == "not_compared"


_MOVED = [{"path": "out.tmp", "rule": "moved_to_compared_file", "to": "out.json"}]


def test_an_excluded_path_is_listed_with_its_rule(tmp_path: Path) -> None:
    cwd, home = _dirs(tmp_path)
    (cwd / "out.json").write_bytes(b"x")
    capsule, manifest = _capsule(tmp_path, [_entry("out.json", b"x")], excluded=_MOVED)
    fidelity = _verdict(capsule, manifest, cwd, home, _events({str(cwd / "out.json")}))
    check = _named(fidelity, "file_effects")
    assert (check["equal"], check["finding"]) == (True, "matched")
    assert check["excluded"] == _MOVED
    assert "moved_to_compared_file" in check["note"]
    assert fidelity.verdict == "faithful"


def test_a_moved_file_the_replay_leaves_behind_differs(tmp_path: Path) -> None:
    cwd, home = _dirs(tmp_path)
    (cwd / "out.tmp").write_bytes(b"left")
    (cwd / "out.json").write_bytes(b"x")
    capsule, manifest = _capsule(tmp_path, [_entry("out.json", b"x")], excluded=_MOVED)
    written = {str(cwd / "out.tmp"), str(cwd / "out.json")}
    fidelity = _verdict(capsule, manifest, cwd, home, _events(written))
    check = _named(fidelity, "file_effects")
    assert (check["equal"], check["finding"]) == (False, "differs")
    assert check["differences"][0]["replayed"] == _sha(b"left")
    assert fidelity.verdict == "diverged"


@pytest.mark.parametrize("rule", [
    "stdlib_tempdir_probe", "import_bytecode_cache", "kernel_or_device_interface",
])
def test_what_a_code_or_interface_rule_excluded_is_not_judged(
    tmp_path: Path, rule: str
) -> None:
    cwd, home = _dirs(tmp_path)
    (cwd / "there").write_bytes(b"x")
    excluded = [{"path": "there", "rule": rule}]
    capsule, manifest = _capsule(tmp_path, [], excluded=excluded)
    fidelity = _verdict(capsule, manifest, cwd, home, _events({str(cwd / "there")}))
    assert _named(fidelity, "file_effects")["finding"] == "no_file_effects"


@pytest.mark.parametrize("rule", ["removed_after_write", "renamed_after_write", "temporary"])
def test_a_record_excluding_by_an_unknown_rule_is_not_compared(
    tmp_path: Path, rule: str
) -> None:
    cwd, home = _dirs(tmp_path)
    capsule, manifest = _capsule(tmp_path, [], excluded=[{"path": "a", "rule": rule}])
    assert _verdict(capsule, manifest, cwd, home, _events(set())).verdict == "not_compared"


@pytest.mark.parametrize("written", [ALL, ()])
def test_a_file_written_and_discarded_is_not_compared(tmp_path: Path, written: Any) -> None:
    """Created then deleted: whatever it held, nothing can compare it."""
    cwd, home = _dirs(tmp_path)
    capsule, manifest = _capsule(
        tmp_path, [{"path": "tmpa1b2c3", "state": "absent", "via": "discarded"}]
    )
    names = _recorded_abs(capsule, cwd, home) if written is ALL else set()
    fidelity = _verdict(capsule, manifest, cwd, home, _events(names))
    check = _named(fidelity, "file_effects")
    assert (check["equal"], check["finding"], check["uncompared_files"]) == (
        None, "not_observed", 1,
    )
    assert "tmpa1b2c3" in check["note"]
    assert fidelity.verdict == "not_compared"
    (cwd / "tmpa1b2c3").write_bytes(b"left behind")
    left = _events({str(cwd / "tmpa1b2c3")})
    assert _verdict(capsule, manifest, cwd, home, left).verdict == "diverged"


def test_a_record_that_did_not_observe_every_operation_is_not_compared(
    tmp_path: Path
) -> None:
    """Records of earlier releases saw opens only: a deletion may be missing."""
    cwd, home = _dirs(tmp_path)
    (cwd / "out.json").write_bytes(b"x")
    for files, operations in (([], None), ([_entry("out.json", b"x")], ("open",))):
        capsule, manifest = _capsule(
            tmp_path / str(len(files)), files, operations=operations
        )
        fidelity = _verdict(capsule, manifest, cwd, home)
        assert fidelity.verdict == "not_compared", fidelity.as_dict()
        assert "earlier release" in _named(fidelity, "file_effects")["note"]


def test_a_file_the_replay_opened_and_left_alone_is_not_compared(tmp_path: Path) -> None:
    cwd, home = _dirs(tmp_path)
    target = cwd / "log.txt"
    target.write_bytes(b"row\n")
    capsule, manifest = _capsule(tmp_path, [_entry("log.txt", b"row\n")])
    before = recorded_file_signatures(capsule, manifest, cwd=cwd, home=home)
    writes = ({str(target)}, None)

    def check() -> dict[str, Any]:
        return file_effects_check(
            capsule, manifest, None, cwd=cwd, home=home, replay_writes=writes,
            files_before=before,
        ).as_dict()

    untouched = check()
    assert (untouched["equal"], untouched["finding"]) == (None, "not_observed")
    assert "opened but not written" in untouched["note"]
    os.utime(target, ns=(1, 1))  # as a write does: the signature moves
    assert check()["finding"] == "matched"


def test_a_database_is_compared_by_content_but_is_not_outcome_evidence(
    tmp_path: Path
) -> None:
    cwd, home = _dirs(tmp_path)
    (cwd / "rows.db").write_bytes(b"db")
    entry = {**_entry("rows.db", b"db"), "database": True}
    capsule, manifest = _capsule(tmp_path, [entry])
    result = _check(capsule, manifest, cwd, home)
    assert (result["equal"], result["finding"]) == (True, "matched")
    fidelity = _verdict(capsule, manifest, cwd, home)
    assert fidelity.verdict == "faithful"  # its stdout is the evidence
    (cwd / "rows.db-wal").write_bytes(b"rows not yet in the file")
    assert _check(capsule, manifest, cwd, home)["finding"] == "not_observed"


@pytest.mark.parametrize("via", ["removed", "renamed"])
def test_a_removal_the_replay_repeated_matches_one_it_did_not_is_not_compared(
    tmp_path: Path, via: str
) -> None:
    cwd, home = _dirs(tmp_path)
    capsule, manifest = _capsule(tmp_path, [{"path": "stale.cfg", "state": "absent", "via": via}])
    gone = str(cwd / "stale.cfg")
    repeated = [*_events(set())[:-1],
                {"event": "files_written", "pid": 1, "paths": [], "capped": False,
                 "remove_attempted": [gone]}]
    assert _verdict(capsule, manifest, cwd, home, repeated).verdict == "faithful"
    assert _verdict(capsule, manifest, cwd, home, _events(set())).verdict == "not_compared"
    (cwd / "stale.cfg").write_bytes(b"still here")
    assert _verdict(capsule, manifest, cwd, home, repeated).verdict == "diverged"


def test_a_program_that_may_not_report_its_writes_is_not_compared(tmp_path: Path) -> None:
    """Only the replayed run starts it, so the capsule's record cannot say so."""
    cwd, home = _dirs(tmp_path)
    capsule, manifest = _capsule(tmp_path, [{"path": "stale.cfg", "state": "absent",
                                             "via": "removed"}])
    events = [*_events(set())[:-1],
              {"event": "files_written", "pid": 1, "paths": [], "capped": False,
               "remove_attempted": [str(cwd / "stale.cfg")], "unobserved_child": True}]
    assert _verdict(capsule, manifest, cwd, home, events).verdict == "not_compared"


def test_a_recorded_file_the_replay_removed_differs(tmp_path: Path) -> None:
    cwd, home = _dirs(tmp_path)
    capsule, manifest = _capsule(tmp_path, [_entry("out.json", b"x")])
    events = [*_events(set())[:-1],
              {"event": "files_written", "pid": 1, "paths": [], "capped": False,
               "removed": [str(cwd / "out.json")]}]
    fidelity = _verdict(capsule, manifest, cwd, home, events)
    assert fidelity.verdict == "diverged", fidelity.as_dict()


def test_a_path_that_is_not_a_regular_file_is_not_compared(tmp_path: Path) -> None:
    cwd, home = _dirs(tmp_path)
    (cwd / "pipe").mkdir()
    capsule, manifest = _capsule(tmp_path, [{"path": "pipe", "state": "not_regular"}])
    fidelity = _verdict(capsule, manifest, cwd, home)
    assert _named(fidelity, "file_effects")["equal"] is None
    assert fidelity.verdict == "not_compared"


def test_a_file_too_large_to_digest_still_holds_content(tmp_path: Path) -> None:
    """No digest is not no content: never written again, it was not compared."""
    cwd, home = _dirs(tmp_path)
    capsule, manifest = _capsule(
        tmp_path, [{"path": "big.bin", "state": "too_large", "size_bytes": 2**31}]
    )
    fidelity = _verdict(capsule, manifest, cwd, home, _events(set()))
    assert fidelity.verdict == "not_compared"
    assert fidelity.uncompared_checks == ["file_effects"]


def test_an_empty_file_written_again_matches_but_is_not_outcome_evidence(
    tmp_path: Path
) -> None:
    """A lock file left behind is a verified output; like empty stdout, it shows
    nothing was produced."""
    cwd, home = _dirs(tmp_path)
    (cwd / "run.lock").write_bytes(b"")
    capsule, manifest = _capsule(tmp_path, [_entry("run.lock", b"")])
    fidelity = _verdict(capsule, manifest, cwd, home)
    assert _named(fidelity, "file_effects")["finding"] == "matched"
    assert "file(s) written again" not in _named(fidelity, "outcome_evidence")["note"]
    assert fidelity.verdict == "faithful"  # on stdout; see the next test
    assert "recorded stdout" in _named(fidelity, "outcome_evidence")["note"]


@pytest.mark.parametrize("files", [
    [_entry("out.json", b"x"), _entry("report.txt", b"result")],
    [_entry("run.lock", b""), _entry("report.txt", b"result")],
])
def test_a_partial_comparison_is_not_compared(
    tmp_path: Path, files: list[dict[str, Any]]
) -> None:
    cwd, home = _dirs(tmp_path)
    first = files[0]["path"]
    (cwd / first).write_bytes(b"x" if first == "out.json" else b"")
    capsule, manifest = _capsule(tmp_path, files)
    fidelity = _verdict(capsule, manifest, cwd, home, _events({str(cwd / first)}))
    check = _named(fidelity, "file_effects")
    assert (check["equal"], check["finding"], check["uncompared_files"]) == (
        None, "not_observed", 1,
    )
    assert "report.txt" in check["note"]
    assert fidelity.verdict == "not_compared"


def test_a_missing_output_is_not_compared_however_the_file_looks(tmp_path: Path) -> None:
    """The leftover of the recorded run is on disk; the replay never wrote it."""
    cwd, home = _dirs(tmp_path)
    (cwd / "out.json").write_bytes(b"x")
    capsule, manifest = _capsule(tmp_path, [_entry("out.json", b"x")])
    fidelity = _verdict(capsule, manifest, cwd, home, _events(set()))
    assert _named(fidelity, "file_effects")["uncompared_files"] == 1
    assert fidelity.verdict == "not_compared"


@pytest.mark.parametrize("event", ["tool_mocked", "tool_covered"])
def test_a_served_tool_call_does_not_make_uncompared_files_equal(
    tmp_path: Path, event: str
) -> None:
    """A served call may explain a missing write; it does not compare a file."""
    cwd, home = _dirs(tmp_path)
    (cwd / "out.json").write_bytes(b"corrupted since")
    capsule, manifest = _capsule(tmp_path, [_entry("out.json", b"x")])
    events = [*_events(set()), {"event": event, "record_id": "t1"}]
    fidelity = _verdict(capsule, manifest, cwd, home, events)
    check = _named(fidelity, "file_effects")
    assert check["equal"] is None and "served tool result" in check["note"]
    # (a served event with no recorded call also differs on tool_call_sequence)
    assert fidelity.verdict != "faithful"
    assert "file_effects" in fidelity.uncompared_checks


_PII_TOKEN = (
    "[NFPII:v1:EMAIL:sha256:" + "a" * 64 + ":" + "b" * 24 + ":" + "c" * 16 + "." + "d" * 16 + "]"
)


@pytest.mark.parametrize("marker", [_PII_TOKEN, "[REDACTED:sha256:" + "a" * 64 + ":EMAIL]"],
                         ids=["envelope", "mask"])
def test_a_replaced_path_is_not_compared(tmp_path: Path, marker: str) -> None:
    """A replaced path can match no replay write, so the file was never compared."""
    cwd, home = _dirs(tmp_path)
    capsule, manifest = _capsule(tmp_path, [_entry(f"report-{marker}.txt", b"x")])
    written = {str(cwd / "report-someone.txt")}
    check = _check(capsule, manifest, cwd, home, written=written)
    assert check["equal"] is None, check
    assert "redaction changed file-effects.json" in check["note"]
    fidelity = _verdict(capsule, manifest, cwd, home, events=_events(written))
    assert fidelity.verdict == "not_compared", fidelity.as_dict()


@pytest.mark.parametrize("source", ["redaction_manifest", "masker_finding", "masker_error"])
def test_a_replaced_field_named_by_its_locator_is_not_compared(
    tmp_path: Path, source: str
) -> None:
    """Both name the replaced field as ``file-effects.json <path>``, not the file alone."""
    cwd, home = _dirs(tmp_path)
    (cwd / "out.json").write_bytes(b"x")
    capsule, manifest = _capsule(tmp_path, [_entry("out.json", b"x")])
    locator = "file-effects.json files[0].path"
    proof = None
    if source == "redaction_manifest":
        (capsule / "redaction_manifest.json").write_text(
            json.dumps({"capsule_id": "R1", "entries": [{"field_path": locator}]})
        )
    else:
        proof = {source + "s": [{"target_ref": locator}]}
    check = _check(capsule, manifest, cwd, home, proof=proof)
    assert check["equal"] is None, check
    assert "redaction changed file-effects.json" in check["note"]


def test_a_redaction_elsewhere_leaves_file_effects_compared(tmp_path: Path) -> None:
    cwd, home = _dirs(tmp_path)
    (cwd / "out.json").write_bytes(b"x")
    capsule, manifest = _capsule(tmp_path, [_entry("out.json", b"x")])
    (capsule / "redaction_manifest.json").write_text(json.dumps(
        {"capsule_id": "R1", "entries": [{"field_path": "model-calls.jsonl#L1 request"}]}
    ))
    proof = {"masker_findings": [{"target_ref": "capsule.yaml command[0]"}]}
    check = _check(capsule, manifest, cwd, home, proof=proof)
    assert check["equal"] is True, check
