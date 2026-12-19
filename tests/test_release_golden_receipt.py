# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Offline validation of the ``golden-capsule`` CI artifact as release evidence (#219).

Not part of the release verdict or the release gate. The records below are synthetic and
shaped like GitHub's run, job and artifact listings; no network, no publish. One test at
the end runs the real EvidenceLab walkthrough, so a change to what it writes fails here.
"""

from __future__ import annotations

import copy
import fnmatch
import hashlib
import importlib.util
import io
import json
import subprocess
import sys
import warnings
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location(
    "require_green_ci_golden", REPO / "scripts" / "require_green_ci.py"
)
assert _spec and _spec.loader
gate = importlib.util.module_from_spec(_spec)
sys.modules["require_green_ci_golden"] = gate
_spec.loader.exec_module(gate)

CANON = "MSKazemi/novafabric"
REPO_ID = 1280150726
SHA = "4451d21d53cac044baca4e54d4d07548c2384206"
OTHER_SHA = "f08ed3ce34b6e3e03481e40a7747d4bc16f64a45"
VERSION = "0.110.0"
TAG = f"v{VERSION}"
RUN_ID = 48144611124
NOW = datetime(2026, 12, 9, 12, 0, 0, tzinfo=UTC)
PROFILES = ("zero-key", "signed-offline")
VARIANTS = ("unsafe", "corrected")
REFUSED = ("tampered-member", "missing-member", "corrupt-signature", "wrong-ca")


# --- synthetic receipt ---------------------------------------------------------------


def report(profile: str) -> dict[str, Any]:
    signed = profile == "signed-offline"
    return {
        "schema_revision": 2,
        "profile": profile,
        "scenario_id": "service-incident-v1",
        "require_verified": signed,
        "proof_requirement_met": signed,
        "status": "ok",
        "error": None,
        "harness_verdict": "PASS",
        "missing_checks": [],
        "checks": [{"name": "policy_oracle_verdict", "as_expected": True}],
        "source_revision": {
            "git_head_sha": SHA,
            "lab_has_uncommitted_changes": False,
            "novafabric_version": VERSION,
        },
    }


def receipt_files() -> dict[str, Any]:
    files: dict[str, Any] = {}
    for profile in PROFILES:
        signed = profile == "signed-offline"
        files[f"{profile}/evidence-lab-report.json"] = report(profile)
        files[f"{profile}/diff.json"] = {"has_changes": True}
        for variant in VARIANTS:
            files[f"{profile}/{variant}/verify.json"] = {"sealed": signed, "valid": signed}
    files["signed-offline/negative/pristine-copy-verify.json"] = {"sealed": True, "valid": True}
    for case in REFUSED:
        files[f"signed-offline/negative/{case}-verify.json"] = {"sealed": True, "valid": False}
    return files


def zip_of(files: dict[str, Any]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, body in files.items():
            archive.writestr(name, body if isinstance(body, str | bytes) else json.dumps(body))
    return buffer.getvalue()


def artifact(archive: bytes, **over: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "id": 16206183665,
        "name": "golden-capsule",
        "digest": "sha256:" + hashlib.sha256(archive).hexdigest(),
        "expired": False,
        "created_at": "2026-12-08T19:43:25Z",
        "expires_at": "2026-12-15T19:43:24Z",
        "workflow_run": {
            "id": RUN_ID,
            "head_sha": SHA,
            "repository_id": REPO_ID,
            "head_repository_id": REPO_ID,
        },
    }
    record.update(over)
    return record


def listing(*artifacts: dict[str, Any]) -> dict[str, Any]:
    return {"total_count": len(artifacts), "artifacts": list(artifacts)}


def run_record(**over: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "id": RUN_ID,
        "status": "completed",
        "conclusion": "success",
        "created_at": "2026-12-08T19:39:20Z",
        "run_started_at": "2026-12-08T19:39:20Z",
        "head_sha": SHA,
        "head_branch": "main",
        "event": "push",
        "path": ".github/workflows/ci.yml",
        "head_repository": {"id": REPO_ID, "full_name": CANON},
    }
    record.update(over)
    return record


def job_record(**over: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "name": "golden-capsule",
        "status": "completed",
        "conclusion": "success",
        "started_at": "2026-12-08T19:39:25Z",
        "completed_at": "2026-12-08T19:43:30Z",
    }
    record.update(over)
    return record


def evidence(*runs: dict[str, Any], jobs: list[dict[str, Any]] | None = None) -> Any:
    chosen = [job_record()] if jobs is None else jobs
    return gate.Evidence(
        runs=gate.parse_runs({"total_count": len(runs), "workflow_runs": list(runs)}),
        jobs={r["id"]: gate.parse_jobs({"total_count": len(chosen), "jobs": chosen}) for r in runs},
    )


def request(**over: Any) -> Any:
    digest = gate.policy_digest(gate.RELEASE_POLICY_V1)
    base: dict[str, Any] = {
        "repository": CANON,
        "event_name": "push",
        "ref": f"refs/tags/{TAG}",
        "sha": SHA,
        "tag_target_sha": SHA,
        "main_vs_sha": "identical",
        "package_version": VERSION,
        "policy_digest": digest,
        "trusted_policy_digest": digest,
        "authorization": None,
        "promotion": "none",
    }
    base.update(over)
    return gate.ReleaseRequest(**base)


_DEFAULT: Any = object()


def check(
    *,
    req: Any = None,
    ev: Any = _DEFAULT,
    files: dict[str, Any] | None = None,
    archive: Any = _DEFAULT,
    arts: Any = _DEFAULT,
    now: datetime = NOW,
    **art: Any,
) -> tuple[str, str]:
    """The valid world, with whatever one test breaks."""
    body = zip_of(receipt_files() if files is None else files) if archive is _DEFAULT else archive
    return gate.check_golden_receipt(
        request() if req is None else req,
        evidence(run_record()) if ev is _DEFAULT else ev,
        listing(artifact(body or b"", **art)) if arts is _DEFAULT else arts,
        body,
        now=now,
    )


def edited(member: str, change: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    files = receipt_files()
    change(files[member])
    return files


# ============================ the valid receipt ======================================


def test_a_receipt_bound_to_the_commit_run_and_bytes_passes() -> None:
    state, reason = check()
    assert state == "PASS", reason
    assert str(RUN_ID) in reason and "sha256:" in reason


def test_a_job_kept_from_an_earlier_attempt_still_binds_its_artifact() -> None:
    # "Re-run failed jobs" (real runs 47648088418, 47627137069): the run restarts, but the
    # golden job and its artifact keep their first-attempt times.
    rerun = run_record(run_attempt=2, run_started_at="2026-12-08T20:10:00Z")
    assert check(ev=evidence(rerun))[0] == "PASS"


# ============================ missing evidence is never a pass =======================


@pytest.mark.parametrize("missing", ["ev", "arts", "archive"])
def test_a_missing_input_never_passes(missing: str) -> None:
    broken: dict[str, Any] = {missing: None}
    state, reason = check(**broken)
    assert state in ("PENDING", "BLOCK"), (state, reason)


def test_unfetchable_evidence_blocks() -> None:
    assert check(ev=gate.EvidenceError("HTTP 502"))[0] == "BLOCK"
    assert check(arts=gate.EvidenceError("HTTP 502"))[0] == "BLOCK"


def test_no_run_or_an_unfinished_run_is_pending() -> None:
    assert check(ev=evidence())[0] == "PENDING"
    running = run_record(status="in_progress", conclusion=None)
    assert check(ev=evidence(running))[0] == "PENDING"


# ============================ the workflow run behind the artifact ===================


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "skipped", "timed_out"])
def test_an_unsuccessful_run_blocks(conclusion: str) -> None:
    assert check(ev=evidence(run_record(conclusion=conclusion)))[0] == "BLOCK"


@pytest.mark.parametrize(
    "jobs",
    [[], [job_record(conclusion="failure")], [job_record(conclusion="skipped")]],
    ids=["no-job", "failed-job", "skipped-job"],
)
def test_a_green_run_without_a_successful_golden_job_blocks(jobs: list[dict[str, Any]]) -> None:
    assert check(ev=evidence(run_record(), jobs=jobs))[0] == "BLOCK"


@pytest.mark.parametrize("status", ["in_progress", "queued", ""])
def test_a_job_that_is_not_completed_never_passes(status: str) -> None:
    """``conclusion: success`` beside another status contradicts itself: not evidence."""
    state, reason = check(ev=evidence(run_record(), jobs=[job_record(status=status)]))
    assert state == "BLOCK", reason


def test_a_newer_failed_run_is_not_hidden_by_an_older_receipt() -> None:
    newer = run_record(id=RUN_ID + 1, created_at="2026-12-09T08:00:00Z", conclusion="failure")
    assert check(ev=evidence(run_record(), newer))[0] == "BLOCK"


@pytest.mark.parametrize(
    "over",
    [
        {"head_sha": OTHER_SHA},
        {"head_repository": {"id": 1, "full_name": "someone/novafabric"}},
        {"path": ".github/workflows/other.yml"},
    ],
    ids=["other-sha", "fork", "other-workflow"],
)
def test_a_run_of_another_commit_repository_or_workflow_is_invalid(over: dict[str, Any]) -> None:
    assert check(ev=evidence(run_record(**over)))[0] == "INVALID"


def test_a_dispatch_from_a_branch_is_not_a_receipt() -> None:
    dispatched = run_record(event="workflow_dispatch", head_branch="task/x")
    assert check(ev=evidence(dispatched))[0] == "PENDING"


def test_a_request_that_is_not_a_release_identity_is_invalid() -> None:
    assert check(req=request(tag_target_sha=OTHER_SHA))[0] == "INVALID"
    assert check(req=request(ref="refs/heads/main"))[0] == "INVALID"


# ============================ the artifact record ====================================


def test_no_golden_artifact_blocks() -> None:
    body = zip_of(receipt_files())
    state, reason = check(arts=listing(artifact(body, name="unit-shard-1")))
    assert state == "BLOCK" and "no 'golden-capsule' artifact" in reason


def test_two_artifacts_of_that_name_are_ambiguous() -> None:
    body = zip_of(receipt_files())
    assert check(arts=listing(artifact(body), artifact(body, id=2)), archive=body)[0] == "BLOCK"


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {},
        {"total_count": 2, "artifacts": []},
        {"total_count": 1, "artifacts": ["golden-capsule"]},
        {"total_count": 1, "artifacts": [{"name": "golden-capsule", "id": True}]},
        {"total_count": 1, "artifacts": [{"name": "golden-capsule", "id": 1}]},
    ],
    ids=["list", "empty", "truncated", "string", "bool-id", "no-workflow-run"],
)
def test_a_malformed_or_truncated_artifact_listing_blocks(payload: Any) -> None:
    assert check(arts=payload)[0] == "BLOCK"


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", RUN_ID + 1),
        ("head_sha", OTHER_SHA),
        ("repository_id", 1),
        ("head_repository_id", 1),
    ],
)
def test_an_artifact_from_another_run_commit_or_repository_is_invalid(
    field: str, value: Any
) -> None:
    provenance = {**artifact(b"")["workflow_run"], field: value}
    assert check(workflow_run=provenance)[0] == "INVALID"


def test_a_run_without_a_repository_id_cannot_prove_provenance() -> None:
    anonymous = run_record(head_repository={"full_name": CANON})
    assert check(ev=evidence(anonymous))[0] == "BLOCK"


@pytest.mark.parametrize(
    "art",
    [
        {"expired": True},
        {"expired": None},
        {"expires_at": "2026-12-09T11:59:59Z"},
        {"expires_at": None},
        {"created_at": "2026-12-08T19:00:00Z"},
        {"created_at": "2026-12-08T20:00:00Z"},
        {"created_at": "yesterday"},
    ],
    ids=["expired", "unknown", "past-expiry", "no-expiry", "before-job", "after-job", "garbage"],
)
def test_a_stale_or_superseded_artifact_blocks(art: dict[str, Any]) -> None:
    assert check(**art)[0] == "BLOCK"


@pytest.mark.parametrize("field", ["started_at", "completed_at"])
def test_a_job_without_its_times_cannot_bind_an_artifact(field: str) -> None:
    assert check(ev=evidence(run_record(), jobs=[job_record(**{field: None})]))[0] == "BLOCK"


@pytest.mark.parametrize("digest", [None, "", "sha256:abc", "md5:" + "0" * 32])
def test_an_artifact_without_a_sha256_digest_blocks(digest: Any) -> None:
    assert check(digest=digest)[0] == "BLOCK"


def test_bytes_other_than_the_recorded_artifact_are_invalid() -> None:
    recorded = zip_of(receipt_files())
    other = zip_of(edited("zero-key/diff.json", lambda d: d.update(has_changes=False)))
    state, reason = check(arts=listing(artifact(recorded)), archive=other)
    assert state == "INVALID" and "digest" in reason


# ============================ what the receipt says ==================================


@pytest.mark.parametrize("profile", PROFILES)
@pytest.mark.parametrize(
    "field,value",
    [("git_head_sha", OTHER_SHA), ("git_head_sha", None), ("novafabric_version", "0.109.0")],
)
def test_a_report_about_another_commit_or_version_is_invalid(
    profile: str, field: str, value: Any
) -> None:
    files = edited(
        f"{profile}/evidence-lab-report.json", lambda r: r["source_revision"].update({field: value})
    )
    assert check(files=files)[0] == "INVALID"


@pytest.mark.parametrize("profile", PROFILES)
@pytest.mark.parametrize(
    "field,value",
    [
        ("schema_revision", 1),
        ("profile", "other"),
        ("scenario_id", "other-v1"),
        ("status", "error"),
        ("error", {"code": "E_X"}),
        ("harness_verdict", "FAIL"),
        ("missing_checks", [["integrity", "x"]]),
        ("checks", []),
        ("checks", [{"as_expected": False}]),
        ("checks", ["ok"]),
    ],
)
def test_an_unsuccessful_report_blocks(profile: str, field: str, value: Any) -> None:
    files = edited(f"{profile}/evidence-lab-report.json", lambda r: r.update({field: value}))
    assert check(files=files)[0] == "BLOCK"


@pytest.mark.parametrize("field", sorted(report("signed-offline")))
def test_a_report_missing_any_field_does_not_pass(field: str) -> None:
    files = edited("signed-offline/evidence-lab-report.json", lambda r: r.pop(field))
    assert check(files=files)[0] in ("BLOCK", "INVALID")


def test_a_report_from_a_modified_tree_blocks() -> None:
    files = edited(
        "zero-key/evidence-lab-report.json",
        lambda r: r["source_revision"].update(lab_has_uncommitted_changes=True),
    )
    assert check(files=files)[0] == "BLOCK"


@pytest.mark.parametrize("field", ["require_verified", "proof_requirement_met"])
def test_the_signed_profile_must_have_proved_its_seals(field: str) -> None:
    files = edited("signed-offline/evidence-lab-report.json", lambda r: r.update({field: False}))
    assert check(files=files)[0] == "BLOCK"


@pytest.mark.parametrize(
    "member,outcome",
    [
        ("signed-offline/corrected/verify.json", {"valid": False}),
        ("signed-offline/unsafe/verify.json", {"sealed": False}),
        ("signed-offline/negative/pristine-copy-verify.json", {"valid": False}),
        ("signed-offline/negative/tampered-member-verify.json", {"valid": True}),
        ("signed-offline/negative/wrong-ca-verify.json", {"valid": True}),
        ("zero-key/corrected/verify.json", {"valid": True}),
        ("zero-key/unsafe/verify.json", {"valid": "false"}),
    ],
)
def test_an_unexpected_verifier_outcome_blocks(member: str, outcome: dict[str, Any]) -> None:
    state, reason = check(files=edited(member, lambda d: d.update(outcome)))
    assert state == "BLOCK" and member in reason


@pytest.mark.parametrize("member", sorted(receipt_files()))
def test_every_member_is_required(member: str) -> None:
    files = receipt_files()
    del files[member]
    assert check(files=files)[0] == "BLOCK"


def test_an_extra_member_blocks() -> None:
    assert check(files={**receipt_files(), "signed-offline/key.pem": "x"})[0] == "BLOCK"


def test_a_duplicated_member_blocks() -> None:
    buffer = io.BytesIO(zip_of(receipt_files()))
    with warnings.catch_warnings(), zipfile.ZipFile(buffer, "a") as archive:
        warnings.simplefilter("ignore")
        archive.writestr("zero-key/diff.json", "{}")
    assert check(archive=buffer.getvalue())[0] == "BLOCK"


@pytest.mark.parametrize("body", ["not json", "[]", "[" * 100_000], ids=["text", "array", "deep"])
def test_an_unreadable_member_blocks(body: str) -> None:
    assert check(files={**receipt_files(), "zero-key/diff.json": body})[0] == "BLOCK"


@pytest.mark.parametrize("archive", [b"", b"not a zip"], ids=["empty", "text"])
def test_something_that_is_not_a_zip_blocks(archive: bytes) -> None:
    assert check(archive=archive)[0] == "BLOCK"


def test_the_member_and_archive_sizes_are_bounded() -> None:
    # The reason is asserted: without the bound these still block, for a later reason.
    big = {**receipt_files(), "zero-key/diff.json": " " * (1024 * 1024) + "{}"}
    state, reason = check(files=big)
    assert state == "BLOCK" and "zero-key/diff.json is larger than" in reason
    state, reason = check(archive=b"0" * (5 * 1024 * 1024 + 1))
    assert state == "BLOCK" and "archive is larger than" in reason


def test_a_corrupted_archive_never_raises() -> None:
    clean = zip_of(receipt_files())
    for offset in range(len(clean)):
        damaged = bytearray(clean)
        damaged[offset] ^= 0xFF
        state, _ = check(archive=bytes(damaged))
        assert state in ("PASS", "BLOCK", "INVALID"), offset


# ============================ found in adversarial review ============================


def test_a_rerun_golden_job_is_not_blocked_by_the_earlier_attempts_artifact() -> None:
    # Real run 47648088418 lists one artifact name twice, one upload per attempt of a job.
    body = zip_of(receipt_files())
    earlier = artifact(body, id=1, created_at="2026-12-08T19:00:00Z", digest="sha256:" + "0" * 64)
    state, reason = check(arts=listing(earlier, artifact(body)), archive=body)
    assert state == "PASS", reason
    assert "16206183665" in reason


@pytest.mark.parametrize("compression", [zipfile.ZIP_LZMA, zipfile.ZIP_BZIP2])
def test_only_stored_or_deflated_members_are_read(compression: int) -> None:
    # A damaged LZMA stream raises lzma.LZMAError, which is none of zipfile's own errors.
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression) as archive:
        for name, body in receipt_files().items():
            archive.writestr(name, json.dumps(body))
    state, reason = check(archive=buffer.getvalue())
    assert state == "BLOCK" and "compression" in reason
    clean = buffer.getvalue()
    for offset in range(0, 600):
        damaged = bytearray(clean)
        damaged[offset] ^= 0xFF
        assert check(archive=bytes(damaged))[0] in ("PASS", "BLOCK", "INVALID"), offset


def test_a_request_for_another_policy_is_invalid() -> None:
    # Self-consistent but not this manifest: decide_release refuses it, so this does too.
    assert check(req=request(policy_digest="x", trusted_policy_digest="x"))[0] == "INVALID"


def test_two_golden_jobs_in_one_listing_block() -> None:
    # What ``filter=all`` returns: the verdict's by-name view would keep only the last.
    both = [job_record(conclusion="failure"), job_record()]
    assert check(ev=evidence(run_record(), jobs=both))[0] == "BLOCK"


# ============================ it stays out of the verdict ============================


def test_the_release_policy_requires_the_golden_job() -> None:
    spec = next(s for s in gate.RELEASE_POLICY_V1 if s.key == "golden-capsule")
    assert spec.implemented and spec.required_jobs == ("golden-capsule",)


def test_no_workflow_calls_the_receipt_check() -> None:
    for wf in sorted((REPO / ".github" / "workflows").glob("*.yml")):
        assert "check_golden_receipt" not in wf.read_text(encoding="utf-8"), wf.name


def test_the_expected_members_are_the_ones_ci_uploads() -> None:
    ci = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    upload = next(
        s for s in ci["jobs"]["golden-capsule"]["steps"]
        if str(s.get("with", {}).get("name")) == gate.GOLDEN_ARTIFACT
    )  # fmt: skip
    prefix = "${{ runner.temp }}/golden/"
    patterns = [
        line.strip().removeprefix(prefix) + ("*" if line.strip().endswith("/") else "")
        for line in str(upload["with"]["path"]).splitlines()
        if line.strip()
    ]
    members = receipt_files()
    for member in members:
        assert any(fnmatch.fnmatchcase(member, p) for p in patterns), member
    for pattern in patterns:
        assert any(fnmatch.fnmatchcase(m, pattern) for m in members), pattern


# ============================ the real producer ======================================

LAB = REPO / "examples" / "evidence_lab" / "run.py"
BIN_DIR = Path(sys.executable).parent


@pytest.mark.skipif(
    not (BIN_DIR / "nova").is_file(), reason="needs the installed nova console script"
)
def test_what_the_walkthrough_writes_is_a_receipt_this_check_accepts(tmp_path: Path) -> None:
    pytest.importorskip("openai")
    uploaded: dict[str, Any] = {}
    for profile in PROFILES:
        home, out = tmp_path / f"{profile}-home", tmp_path / profile
        home.mkdir()
        extra = ["--require-verified"] if profile == "signed-offline" else []
        done = subprocess.run(
            [sys.executable, str(LAB), "--scenario", "service-incident-v1",
             "--profile", profile, *extra, "--output-dir", str(out)],
            env={"PATH": f"{BIN_DIR}:/usr/bin:/bin", "HOME": str(home)},
            cwd=tmp_path, capture_output=True, text=True, timeout=600,
        )  # fmt: skip
        assert done.returncode == 0, done.stderr[-2000:]
        for member in receipt_files():
            if member.startswith(f"{profile}/"):
                uploaded[member] = (tmp_path / member).read_bytes()
        negatives = sorted(p.name for p in (out / "negative").glob("*"))
        assert negatives == sorted(
            Path(m).name for m in uploaded if m.startswith(f"{profile}/negative/")
        )

    reports = {p: json.loads(uploaded[f"{p}/evidence-lab-report.json"]) for p in PROFILES}
    source = copy.deepcopy(reports["zero-key"]["source_revision"])
    for profile, written in reports.items():
        # A developer's checkout may be dirty; CI's is not. Nothing else is rewritten.
        written["source_revision"]["lab_has_uncommitted_changes"] = False
        uploaded[f"{profile}/evidence-lab-report.json"] = json.dumps(written).encode()
    sha, version = source["git_head_sha"], source["novafabric_version"]
    body = zip_of(uploaded)
    state, reason = check(
        req=request(sha=sha, tag_target_sha=sha, package_version=version, ref=f"refs/tags/v{version}"),
        ev=evidence(run_record(head_sha=sha)),
        archive=body,
        workflow_run={**artifact(body)["workflow_run"], "head_sha": sha},
    )  # fmt: skip
    assert state == "PASS", reason


# --- gaps found by independent review of the draft ------------------------------------


@pytest.mark.parametrize("total", [None, "999", 999.0, True, "absent"])
def test_a_listing_that_cannot_show_it_is_complete_blocks(total: Any) -> None:
    payload = listing(artifact(zip_of(receipt_files())))
    if total == "absent":
        del payload["total_count"]
    else:
        payload["total_count"] = total
    state, reason = check(arts=payload)
    assert state == "BLOCK" and "total_count" in reason


def test_a_clock_without_a_timezone_is_invalid_not_a_crash() -> None:
    state, reason = check(now=NOW.replace(tzinfo=None))
    assert state == "INVALID" and "timezone" in reason


def test_an_archive_that_is_not_bytes_blocks_not_crashes() -> None:
    files = receipt_files()
    state, reason = check(archive="PK", arts=listing(artifact(zip_of(files))))
    assert state == "BLOCK" and "not bytes" in reason


@pytest.mark.parametrize("value", [None, "absent"])
def test_an_unstated_lab_tree_state_does_not_pass(value: Any) -> None:
    files = receipt_files()
    source = files["zero-key/evidence-lab-report.json"]["source_revision"]
    if value == "absent":
        del source["lab_has_uncommitted_changes"]
    else:
        source["lab_has_uncommitted_changes"] = value
    assert check(files=files)[0] == "BLOCK"


@pytest.mark.parametrize("value", ["yes", 1])
def test_a_truthy_check_outcome_is_not_as_expected(value: Any) -> None:
    files = receipt_files()
    files["zero-key/evidence-lab-report.json"]["checks"][0]["as_expected"] = value
    assert check(files=files)[0] == "BLOCK"


@pytest.mark.parametrize(
    ("member", "outcome"),
    [
        ("signed-offline/unsafe/verify.json", {"sealed": 1, "valid": 1}),
        ("signed-offline/negative/wrong-ca-verify.json", {"sealed": True, "valid": 0}),
    ],
)
def test_numbers_are_not_verifier_booleans(member: str, outcome: dict[str, Any]) -> None:
    files = receipt_files()
    files[member] = outcome
    assert check(files=files)[0] == "BLOCK"


def test_an_artifact_has_expired_at_the_instant_it_expires() -> None:
    art = artifact(zip_of(receipt_files()), expires_at="2026-12-09T12:00:00Z")
    state, reason = check(arts=listing(art))
    assert state == "BLOCK" and "expired" in reason


def test_a_member_is_never_read_without_a_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    sizes: list[int] = []
    real = zipfile.ZipExtFile.read

    def spy(self: zipfile.ZipExtFile, n: int = -1) -> bytes:
        sizes.append(n)
        return real(self, n)

    monkeypatch.setattr(zipfile.ZipExtFile, "read", spy)
    assert check()[0] == "PASS"
    assert sizes and all(0 < n <= gate._MAX_MEMBER_BYTES + 1 for n in sizes)
