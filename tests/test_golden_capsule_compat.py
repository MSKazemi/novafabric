"""#225: today's ``nova`` still reads, verifies and diffs evidence an earlier release sealed.

Every directory under ``tests/fixtures/golden-capsule/`` holds a sealed EvidenceLab capsule
pair that a past NovaFabric wrote, via ``scripts/gen_golden_capsule.sh``: ``v0.109.0-…`` is a
capsule pair written by released NovaFabric 0.109.0 from PyPI (``MANIFEST.json`` records the
wheel's SHA-256). ``expected/`` holds what TODAY's ``nova`` reported for those bytes when the
fixture was made, so a later change to that output fails here. These tests run the CURRENT ``nova`` on those
committed bytes; the golden-capsule CI job also runs them from the built wheel.

Git cannot store an empty directory, so every test runs ``nova`` on a :func:`materialise`-d copy:
the committed files plus the empty directories ``MANIFEST.json`` lists (``inputs/`` of each
capsule), i.e. the capsule exactly as the generating build wrote it.

Expected outputs are compared as supersets: a new optional field in ``nova verify --json`` or
``nova diff --json`` passes, a changed or removed one fails. Fixture directories are never
rewritten; a format change gets a new directory beside the old ones.
"""

from __future__ import annotations

import json
import shutil
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import _golden_capsule as gc
import pytest
import yaml
from _golden_capsule import (
    CA,
    FIXED_HOSTNAME,
    FIXTURE_ROOT,
    MANIFEST,
    OTHER_CA,
    RELEASE_LABEL,
    RUNS,
    GoldenFixtureError,
    diff,
    empty_dirs,
    expiry_notice_from,
    expiry_problem,
    file_digests,
    fixture_dirs,
    hostname_hash,
    leak_hits,
    materialise,
    pick_verify,
    run_nova,
    signing_chain_not_after,
    superset_mismatches,
    verify,
)

NOVA = Path(sys.executable).parent / "nova"
FIXTURES = fixture_dirs()
needs_nova = pytest.mark.skipif(not NOVA.is_file(), reason=f"no nova console script at {NOVA}")


def _ids(paths: list[Path]) -> list[str]:
    return [p.name for p in paths]


def _load(path: Path) -> Any:
    return json.loads(path.read_text())


def _golden(fixture: Path, tmp_path: Path) -> Path:
    return materialise(fixture, tmp_path / "golden" / fixture.name)


def test_at_least_one_golden_fixture_is_committed() -> None:
    assert FIXTURES, f"no fixture with a {MANIFEST} under {FIXTURE_ROOT}"


@pytest.mark.parametrize("fixture", FIXTURES, ids=_ids(FIXTURES))
def test_fixture_files_match_their_manifest(fixture: Path) -> None:
    """A hand edit to a committed capsule would silently change what 'golden' means."""
    manifest = _load(fixture / MANIFEST)
    assert file_digests(fixture) == manifest["files"]
    assert set(manifest["runs"]) == set(RUNS)
    # Git drops empty directories, so the committed tree must hold none of its own and every
    # listed one must be absent or empty (a local checkout may still have it).
    for rel in manifest["empty_dirs"]:
        path = fixture / rel
        assert not path.exists() or (path.is_dir() and not any(path.iterdir())), rel
    for run in RUNS:
        assert (fixture / run / "capsule.yaml").is_file()
        assert manifest["runs"][run] in (fixture / run / "capsule.yaml").read_text()


@pytest.mark.parametrize("fixture", FIXTURES, ids=_ids(FIXTURES))
def test_fixture_label_says_who_wrote_the_capsules(fixture: Path) -> None:
    """A ``vX.Y.Z`` directory must hold capsules a released X.Y.Z package wrote, nothing else."""
    manifest = _load(fixture / MANIFEST)
    label = manifest["label"]
    writer = manifest["source"]["capsules_written_by"]
    assert fixture.name == f"{label}-evidence-lab"
    for run in RUNS:
        capsule = yaml.safe_load((fixture / run / "capsule.yaml").read_text())
        assert capsule["novafabric_version"] == writer["novafabric"]
    if RELEASE_LABEL.match(label):
        assert writer["origin"] == "pypi", f"{label} is a release label but {writer}"
        assert label == f"v{writer['novafabric']}"


@pytest.mark.parametrize("fixture", FIXTURES, ids=_ids(FIXTURES))
def test_fixture_signing_cert_is_not_within_a_year_of_expiry(fixture: Path) -> None:
    """``nova verify --ca-bundle`` checks the chain now, so an expired leaf fails 7 tests.

    This fails a year earlier, with the fix in the message.
    """
    manifest = _load(fixture / MANIFEST)
    not_after = signing_chain_not_after(fixture)
    assert manifest["signing_cert_not_after"] == not_after.isoformat()
    assert manifest["expiry_notice_from"] == expiry_notice_from(not_after).isoformat()
    problem = gc.fixture_expiry_problem(fixture)
    assert problem is None, problem


@pytest.mark.parametrize("fixture", FIXTURES, ids=_ids(FIXTURES))
def test_expiry_check_fires_on_the_fixture_once_the_clock_reaches_the_notice(
    fixture: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    not_after = signing_chain_not_after(fixture)
    notice = expiry_notice_from(not_after)
    monkeypatch.setattr(gc, "utcnow", lambda: notice - timedelta(seconds=1))
    assert gc.fixture_expiry_problem(fixture) is None
    monkeypatch.setattr(gc, "utcnow", lambda: notice)
    assert gc.fixture_expiry_problem(fixture) == (
        f"golden fixture {fixture.name} signing cert expires {not_after.date().isoformat()}: "
        "add a new fixture directory (never rewrite this one)"
    )


def test_expiry_warning_starts_one_year_before_not_after() -> None:
    not_after = datetime(2031, 11, 26, 0, 3, 26, tzinfo=UTC)
    message = (
        "golden fixture vX-evidence-lab signing cert expires 2031-11-26: "
        "add a new fixture directory (never rewrite this one)"
    )
    assert expiry_notice_from(not_after) == datetime(2030, 11, 26, 0, 3, 26, tzinfo=UTC)
    assert expiry_problem("vX-evidence-lab", not_after, datetime(2030, 11, 25, tzinfo=UTC)) is None
    assert (
        expiry_problem("vX-evidence-lab", not_after, datetime(2030, 11, 26, 0, 3, 26, tzinfo=UTC))
        == message
    )
    assert expiry_problem("vX-evidence-lab", not_after, datetime(2031, 6, 1, tzinfo=UTC)) == message
    assert expiry_problem("vX-evidence-lab", not_after, not_after + timedelta(days=30)) == message


def test_utcnow_is_an_aware_current_time() -> None:
    before = datetime.now(UTC)
    now = gc.utcnow()
    assert now.tzinfo is not None
    assert before <= now <= datetime.now(UTC)


@pytest.mark.parametrize("fixture", FIXTURES, ids=_ids(FIXTURES))
def test_fixture_carries_no_machine_details(fixture: Path) -> None:
    """Generated under a fixed /tmp layout, env -i and a namespace hostname, not a real machine."""
    assert leak_hits(fixture, ["/home/", "/Users/", "/root/"]) == []
    for run in RUNS:
        env_lock = (fixture / run / "env.lock").read_text()
        assert f"hostname: {hostname_hash(FIXED_HOSTNAME)}" in env_lock


@needs_nova
@pytest.mark.parametrize("fixture", FIXTURES, ids=_ids(FIXTURES))
@pytest.mark.parametrize("run", RUNS)
def test_validate_accepts_the_committed_capsule(fixture: Path, run: str, tmp_path: Path) -> None:
    golden = _golden(fixture, tmp_path)
    done = run_nova(NOVA, ["validate", str(golden / run)], tmp_path / "home")
    assert done.returncode == 0, done.stdout[-1500:] + done.stderr[-1500:]
    assert _load(fixture / MANIFEST)["runs"][run] in done.stdout


@needs_nova
@pytest.mark.parametrize("fixture", FIXTURES, ids=_ids(FIXTURES))
@pytest.mark.parametrize("run", RUNS)
def test_verify_with_the_pinned_ca_matches_golden(fixture: Path, run: str, tmp_path: Path) -> None:
    """Offline, in a fresh home with no seal log: the proof the capsule carries is enough."""
    golden = _golden(fixture, tmp_path)
    code, report = verify(NOVA, golden / run, tmp_path / "home", golden / CA)
    assert code == 0, report
    expected = _load(fixture / "expected" / f"verify-{run}.json")
    assert superset_mismatches(expected, report) == []
    assert report["valid"] is True
    assert report["identity_trust"] == "local-ca-pinned"


@needs_nova
@pytest.mark.parametrize("fixture", FIXTURES, ids=_ids(FIXTURES))
def test_verify_without_a_ca_is_only_self_asserted(fixture: Path, tmp_path: Path) -> None:
    """No pinned CA: the signature still checks, the identity must not be called trusted."""
    code, report = verify(NOVA, _golden(fixture, tmp_path) / "unsafe", tmp_path / "home", None)
    assert code == 0, report
    assert report["signature_ok"] is True
    assert report["ca_chain_ok"] is None
    assert report["identity_trust"] == "self-asserted"


@needs_nova
@pytest.mark.parametrize("fixture", FIXTURES, ids=_ids(FIXTURES))
def test_diff_of_the_committed_pair_matches_golden(fixture: Path, tmp_path: Path) -> None:
    golden = _golden(fixture, tmp_path)
    code, report = diff(NOVA, golden / "unsafe", golden / "corrected", tmp_path / "home")
    assert code == 0, report
    assert superset_mismatches(_load(fixture / "expected" / "diff.json"), report) == []
    model = report["sections"]["model_calls"]
    tools = report["sections"]["tool_calls"]
    assert (model["aligned"], model["changed"]) == (1, 1)
    assert (tools["aligned"], tools["changed"]) == (2, 0)


@needs_nova
@pytest.mark.parametrize("fixture", FIXTURES, ids=_ids(FIXTURES))
def test_forensic_replay_of_the_committed_capsule_runs_nothing(
    fixture: Path, tmp_path: Path
) -> None:
    """Forensic replay is read-only inspection: it succeeds and re-executes no tool.

    It is not a fidelity claim; ``model_calls_mocked`` is deliberately not asserted here.
    """
    out = tmp_path / "replays"
    done = run_nova(
        NOVA,
        [
            "replay",
            str(_golden(fixture, tmp_path) / "unsafe"),
            "--mode",
            "forensic",
            "--output-dir",
            str(out),
        ],
        tmp_path / "home",
    )
    assert done.returncode == 0, done.stdout[-1500:] + done.stderr[-1500:]
    (result_path,) = out.glob("*/replay_result.yaml")
    result = yaml.safe_load(result_path.read_text())
    assert (result["mode"], result["status"]) == ("forensic", "success")
    assert result["tool_calls_mocked"] == 0
    assert result["replay_of_run_id"] == _load(fixture / MANIFEST)["runs"]["unsafe"]


# --- tamper matrix ----------------------------------------------------------------------------
# Each case edits a COPY and names the one property it breaks. The others must stay true, so a
# copy refused for an unrelated reason does not count as detection.


def _flip_byte(path: Path) -> None:
    data = bytearray(path.read_bytes())
    data[len(data) // 2] ^= 0x01
    path.write_bytes(bytes(data))


def _event_byte(c: Path) -> None:
    _flip_byte(c / "model-calls.jsonl")


def _appended_event(c: Path) -> None:
    with (c / "tool-calls.jsonl").open("a") as fh:
        fh.write(json.dumps({"tool_name": "write_config", "status": "success"}) + "\n")


def _deleted_stream(c: Path) -> None:
    (c / "tool-calls.jsonl").unlink()


def _edited_manifest(c: Path) -> None:
    path = c / "capsule.yaml"
    text = path.read_text()
    assert "\nexit_code: 0\n" in text
    path.write_text(text.replace("\nexit_code: 0\n", "\nexit_code: 1\n"))


def _corrupt_signature(c: Path) -> None:
    path = c / ".seal" / "manifest.dsse"
    envelope = json.loads(path.read_text())
    sig = envelope["signatures"][0]["sig"]
    envelope["signatures"][0]["sig"] = ("A" if sig[0] != "A" else "B") + sig[1:]
    path.write_text(json.dumps(envelope))


def _log_root(c: Path) -> None:
    path = c / ".seal" / "log-entry.json"
    entry = json.loads(path.read_text())
    root = entry["root_hash"]
    entry["root_hash"] = ("0" if root[0] != "0" else "1") + root[1:]
    path.write_text(json.dumps(entry))


def _removed_seal(c: Path) -> None:
    shutil.rmtree(c / ".seal")


Case = tuple[str, Callable[[Path], None], str, dict[str, Any]]
_INTACT = {
    "signature_ok": True,
    "capsule_binding_ok": True,
    "ca_chain_ok": True,
    "log_integrity_ok": True,
}
TAMPER: list[Case] = [
    ("event-byte", _event_byte, CA, {**_INTACT, "capsule_binding_ok": False}),
    ("appended-event", _appended_event, CA, {**_INTACT, "capsule_binding_ok": False}),
    ("deleted-stream", _deleted_stream, CA, {**_INTACT, "capsule_binding_ok": False}),
    ("edited-manifest", _edited_manifest, CA, {**_INTACT, "capsule_binding_ok": False}),
    # A broken signature also leaves the chain unproven, so the chain is not required intact.
    (
        "corrupt-signature",
        _corrupt_signature,
        CA,
        {"signature_ok": False, "capsule_binding_ok": True},
    ),
    ("log-root", _log_root, CA, {**_INTACT, "log_integrity_ok": False}),
    ("removed-seal", _removed_seal, CA, {"sealed": False}),
    ("wrong-ca", lambda c: None, OTHER_CA, {**_INTACT, "ca_chain_ok": False}),
]


@needs_nova
@pytest.mark.parametrize("fixture", FIXTURES, ids=_ids(FIXTURES))
@pytest.mark.parametrize(("name", "mutate", "ca", "want"), TAMPER, ids=[c[0] for c in TAMPER])
def test_an_altered_copy_is_refused_for_its_own_reason(
    fixture: Path,
    name: str,
    mutate: Callable[[Path], None],
    ca: str,
    want: dict[str, Any],
    tmp_path: Path,
) -> None:
    golden = _golden(fixture, tmp_path)
    copy = tmp_path / "capsule"
    shutil.copytree(golden / "unsafe", copy, symlinks=True)
    mutate(copy)
    code, report = verify(NOVA, copy, tmp_path / "home", golden / ca)
    assert code != 0, f"{name}: altered copy verified (exit 0): {report}"
    assert report["valid"] is False
    got = {k: report.get(k) for k in want}
    assert got == want, f"{name}: refused, but not for its own reason: {got}"


@needs_nova
@pytest.mark.parametrize("fixture", FIXTURES, ids=_ids(FIXTURES))
def test_an_extra_unsigned_file_still_verifies_current_contract(
    fixture: Path, tmp_path: Path
) -> None:
    """Current verifier contract, pinned so a change to it is a visible decision.

    A file added after sealing is not in ``evidence_digests`` and is not reported as tampering.
    """
    golden = _golden(fixture, tmp_path)
    copy = tmp_path / "capsule"
    shutil.copytree(golden / "unsafe", copy, symlinks=True)
    (copy / "outputs" / "added-after-sealing.txt").write_text("not part of the sealed evidence\n")
    code, report = verify(NOVA, copy, tmp_path / "home", golden / CA)
    assert code == 0, report
    assert pick_verify(report)["valid"] is True


def test_materialise_restores_only_the_listed_empty_dirs(tmp_path: Path) -> None:
    """The empty dirs git dropped come back; nothing else is invented."""
    src = tmp_path / "src"
    (src / "run" / "outputs").mkdir(parents=True)
    (src / "run" / "outputs" / "stdout.txt").write_text("x\n")
    (src / MANIFEST).write_text(json.dumps({"empty_dirs": ["run/inputs"]}))
    out = materialise(src, tmp_path / "out")
    assert (out / "run" / "inputs").is_dir()
    assert empty_dirs(out) == ["run/inputs"]
    assert file_digests(out) == file_digests(src)

    (src / MANIFEST).write_text(json.dumps({"empty_dirs": ["run/outputs/stdout.txt"]}))
    with pytest.raises(GoldenFixtureError, match="is a file"):
        materialise(src, tmp_path / "out2")


def test_superset_rule_allows_additions_and_rejects_changes() -> None:
    expected = {"a": 1, "b": [{"c": True}], "d": None}
    assert (
        superset_mismatches(expected, {"a": 1, "b": [{"c": True, "new": 2}], "d": None, "e": 0})
        == []
    )
    assert superset_mismatches(expected, {"a": 1, "b": [{"c": True}]}) == ["$.d: missing"]
    assert superset_mismatches(expected, {"a": True, "b": [{"c": True}], "d": None}) == [
        "$.a: expected 1, got True"
    ]
    assert superset_mismatches(expected, {"a": 1, "b": [], "d": None}) == [
        "$.b: expected [{'c': True}], got []"
    ]
