"""Synthetic Q1 -> Q2 cycle comparison over real, signed Evidence Bundles (experimental).

Q2 adds a tool, revokes a permission, introduces a regression and records a
remediation. Every ID and standard name here is made up. No network.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import random
import struct
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
import yaml
from seal.test_verify_unreadable_members import DAMAGE

from novafabric.capture import orchestrator
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.evidence import assessment_cycle
from novafabric.evidence.assessment_cycle import (
    AssessmentCycleError,
    CycleDiff,
    CycleManifest,
    diff_cycles,
    sign_cycle,
)
from novafabric.evidence.bundle import CapsuleSetBundleBuilder, EvidenceBundleBuilder
from novafabric.evidence.bundle_verify import (
    ARCHIVE_OPEN_ERRORS,
    BundleArchiveError,
    verify_bundle_archive,
)
from novafabric.evidence.intoto import (
    DSSE_PAYLOAD_TYPE,
    dsse_sign,
    dsse_sign_payload,
)
from novafabric.evidence.signing import LocalSigner, generate_keypair


def _digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def _bundle(
    root: Path,
    name: str,
    signer: LocalSigner,
    started: str = "2026-02-01T10:00:00Z",
    finished: str | None = None,
    system_id: str | None = "demo-support-agent",
    recorded: dict[str, Any] | None = None,
) -> tuple[Path, str, str]:
    """A signed bundle of one captured run, whose recorded times are the ones given.

    *recorded* is written over the capsule's manifest before the bundle signs it.
    """
    times = iter([started])
    with pytest.MonkeyPatch.context() as clock:
        clock.setattr(orchestrator, "_now", lambda: next(times, finished or started))
        capsule = (
            CaptureOrchestrator(base_dir=root / f"runs-{name}")
            .run(command=[sys.executable, "-c", "print('hi')"], system_id=system_id)
            .capsule_dir
        )
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    if recorded:
        manifest.update(recorded)
        (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    run_id = manifest["run_id"]
    path = EvidenceBundleBuilder(capsule, signer, root / f"{name}.zip").build()
    return path, "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest(), run_id


class _World:
    def __init__(self, root: Path) -> None:
        key, _ = generate_keypair(root / "key")
        self.signer = LocalSigner(key)
        self.q1_path, self.q1_digest, self.q1_run = _bundle(root, "q1", self.signer)
        self.q2_path, self.q2_digest, self.q2_run = _bundle(
            root, "q2", self.signer, "2026-05-01T10:00:00Z"
        )

    def q1(self, **changes: Any) -> CycleManifest:
        data: dict[str, Any] = {
            "cycle_id": "2026-Q1",
            "system_id": "demo-support-agent",
            "period_start": datetime(2026, 1, 1, tzinfo=timezone.utc),
            "period_end": datetime(2026, 3, 31, 23, 59, 59, 999999, tzinfo=timezone.utc),
            "standard_id": "DEMO-STD",
            "standard_version": "1.0",
            "control_map_revision": "r1",
            "bundles": (self.q1_digest,),
            "agents": {
                "planner": {
                    "permissions": ("read", "refund"),
                    "model": "m-1",
                    "deployment_digest": _digest("d1"),
                }
            },
            "tools": {"search": _digest("search")},
            "policies": {"refunds": _digest("p1")},
            "approvals": {},
            "third_party_reports": {},
            "remediations": {},
            "controls": {"D-001": "covered"},
            "evaluations": {
                "case-1": {"suite_revision": "s1", "outcome": "pass", "run_id": self.q1_run}
            },
        }
        data.update(changes)
        return CycleManifest.model_validate(data)

    def q2(self, **changes: Any) -> CycleManifest:
        data = self.q1().model_dump()
        data.update(
            cycle_id="2026-Q2",
            period_start=datetime(2026, 4, 1, tzinfo=timezone.utc),
            period_end=datetime(2026, 6, 30, tzinfo=timezone.utc),
            bundles=(self.q2_digest,),
            tools={"search": _digest("search"), "send_email": _digest("email")},
            remediations={"rem-1": {"case_id": "case-1", "status": "open"}},
            evaluations={
                "case-1": {"suite_revision": "s1", "outcome": "fail", "run_id": self.q2_run}
            },
        )
        data["agents"]["planner"]["permissions"] = ("read",)
        data.update(changes)
        return CycleManifest.model_validate(data)

    def diff(
        self, old: CycleManifest, new: CycleManifest, **overrides: Any
    ) -> CycleDiff:
        args: dict[str, Any] = {
            "previous": sign_cycle(old, self.signer),
            "previous_bundles": [self.q1_path],
            "current": sign_cycle(new, self.signer),
            "current_bundles": [self.q2_path],
            "trusted_cycle_signers": [self.signer.public_pem],
            "trusted_bundle_signers": [self.signer.public_pem],
        }
        args.update(overrides)
        return diff_cycles(**args)


@pytest.fixture
def world(tmp_path: Path) -> _World:
    return _World(tmp_path)


def _kinds(found: Any) -> set[tuple[str, str, str]]:
    return {(f.section, f.item, f.kind) for f in found}


def test_every_intentional_change_is_detected(world: _World) -> None:
    diff = world.diff(world.q1(), world.q2())
    assert _kinds(diff.changes) == {
        ("agents", "planner", "permission_removed"),
        ("tools", "send_email", "added"),
        ("evaluations", "case-1", "new_failure"),
        ("remediations", "rem-1", "added"),
    }
    assert not diff.gaps
    assert not diff.uncertainties
    assert not diff.equivalent
    assert diff.external_assurance == "none"
    assert "Not an audit result" in diff.render_text()


def test_version_mismatch_is_exposed_not_mapped(world: _World) -> None:
    diff = world.diff(
        world.q1(), world.q2(standard_version="2.0", controls={"D-001": "missing"})
    )
    assert ("controls", "*", "standard_or_control_map_version_mismatch") in _kinds(
        diff.uncertainties
    )
    assert ("controls", "D-001", "coverage_missing") in _kinds(diff.gaps)
    assert not any(f.section == "controls" for f in diff.changes)


@pytest.mark.parametrize(
    ("previous", "current", "absent_from"),
    [
        ({"D-001": "covered", "D-002": "covered"}, {"D-001": "covered"}, "current"),
        ({"D-001": "covered"}, {"D-001": "covered", "D-002": "covered"}, "previous"),
        ({"D-002": "covered"}, None, "current"),
        (None, {"D-002": "covered"}, "previous"),
    ],
)
def test_a_control_on_one_side_only_is_not_comparable(
    world: _World,
    previous: dict[str, str] | None,
    current: dict[str, str] | None,
    absent_from: str,
) -> None:
    diff = world.diff(world.q1(controls=previous), world.q2(controls=current))
    assert ("controls", "D-002", "not_comparable") in _kinds(diff.uncertainties)
    assert f"controls D-002: not_comparable (absent from the {absent_from} cycle)" in (
        diff.render_text()
    )
    assert not any(f.section == "controls" for f in diff.changes)
    assert not diff.equivalent


def test_controls_on_both_sides_are_compared(world: _World) -> None:
    diff = world.diff(world.q1(), world.q2(controls={"D-001": "unknown"}))
    assert ("controls", "D-001", "coverage_changed") in _kinds(diff.changes)
    assert not any(f.kind == "not_comparable" for f in diff.uncertainties)


def test_unknowns_and_missing_reports_are_listed(world: _World) -> None:
    diff = world.diff(
        world.q1(),
        world.q2(
            tools=None,
            expected_third_party_reports=("pentest",),
            declared_unknown=("shadow agents",),
            evaluations={"case-2": {"suite_revision": "s1", "outcome": "not_run"}},
        ),
    )
    assert ("tools", "*", "not_inventoried") in _kinds(diff.uncertainties)
    assert ("evaluations", "case-2", "not_run") in _kinds(diff.uncertainties)
    assert ("evaluations", "case-2", "current_result_not_backed_by_a_bundle") in _kinds(
        diff.uncertainties
    )
    assert ("declared", "shadow agents", "current_declared_unknown") in _kinds(
        diff.uncertainties
    )
    assert ("third_party_reports", "pentest", "missing_report") in _kinds(diff.gaps)


def test_current_failures_show_without_earlier_evaluations(world: _World) -> None:
    current = {
        "case-1": {"suite_revision": "s1", "outcome": "fail", "run_id": world.q2_run},
        "case-2": {"suite_revision": "s1", "outcome": "not_run"},
    }
    diff = world.diff(
        world.q1(evaluations=None), world.q2(evaluations=current, remediations={})
    )
    assert ("evaluations", "case-1", "failure_without_open_remediation") in _kinds(diff.gaps)
    assert ("evaluations", "case-2", "not_run") in _kinds(diff.uncertainties)
    assert ("evaluations", "*", "not_inventoried") in _kinds(diff.uncertainties)
    # Without an earlier result, nothing is known to be new.
    assert not any(f.section == "evaluations" for f in diff.changes)


@pytest.mark.parametrize("side", ["previous_bundles", "current_bundles"])
def test_a_tampered_or_absent_bundle_stops_the_comparison(world: _World, side: str) -> None:
    with pytest.raises(AssessmentCycleError):
        world.diff(world.q1(), world.q2(), **{side: []})
    path = world.q1_path if side == "previous_bundles" else world.q2_path
    path.write_bytes(path.read_bytes() + b"x")
    with pytest.raises(AssessmentCycleError, match="altered"):
        world.diff(world.q1(), world.q2())


@pytest.mark.parametrize("damage", DAMAGE)
@pytest.mark.parametrize("member", ["manifest.json", "README.md"])
def test_a_listed_bundle_with_an_unreadable_member_stops_the_comparison(
    world: _World, member: str, damage: str
) -> None:
    raw = DAMAGE[damage](world.q1_path.read_bytes(), member)
    world.q1_path.write_bytes(raw)
    # List the damaged file itself, so it is opened rather than refused as altered.
    listed = "sha256:" + hashlib.sha256(raw).hexdigest()

    with pytest.raises(AssessmentCycleError, match="(cannot verify|failed verification)"):
        world.diff(world.q1(bundles=(listed,)), world.q2())


def test_an_edited_or_unsigned_manifest_is_refused(world: _World) -> None:
    envelope = sign_cycle(world.q2(), world.signer)
    forged = dict(envelope, payload=sign_cycle(world.q2(tools=None), world.signer)["payload"])
    with pytest.raises(AssessmentCycleError):
        world.diff(world.q1(), world.q2(), current=forged)
    with pytest.raises(AssessmentCycleError):
        world.diff(world.q1(), world.q2(), current=dict(envelope, signatures=[]))


def test_untrusted_signers_are_refused(world: _World, tmp_path: Path) -> None:
    key, _ = generate_keypair(tmp_path / "other")
    other = LocalSigner(key).public_pem
    for name in ("trusted_cycle_signers", "trusted_bundle_signers"):
        with pytest.raises(AssessmentCycleError):
            world.diff(world.q1(), world.q2(), **{name: [other]})
        with pytest.raises(AssessmentCycleError):
            world.diff(world.q1(), world.q2(), **{name: []})
        # A generator is read once, and an empty one is not a trust list.
        for keys in ([], [other]):
            with pytest.raises(AssessmentCycleError):
                world.diff(world.q1(), world.q2(), **{name: (k for k in keys)})


@pytest.mark.parametrize("trust", ["cycle", "bundle"])
@pytest.mark.parametrize("bad", [b"not a key", b"", "a str"])
def test_a_trust_list_with_one_unusable_key_is_refused(
    world: _World, trust: str, bad: Any
) -> None:
    keys = [world.signer.public_pem, bad]  # the first one would verify everything
    with pytest.raises(AssessmentCycleError, match=f"trusted {trust} signer 2 is not"):
        world.diff(world.q1(), world.q2(), **{f"trusted_{trust}_signers": keys})


def test_one_cycle_id_for_both_cycles_is_an_uncertainty(world: _World) -> None:
    found = ("cycle", "2026-Q1", "same_cycle_id_in_both")
    diff = world.diff(world.q1(), world.q2(cycle_id="2026-Q1"))
    assert found in _kinds(diff.uncertainties)
    assert not world.diff(world.q1(), world.q2()).uncertainties


def _bytes_without_content(raw: bytes) -> tuple[set[int], set[int], list[int]]:
    """Offsets no signature covers and that hold no content, those of the compressed
    streams, and those of one entry.

    In a central directory record: version made by, disk number, internal and external
    attributes. In a deflated member: the last byte, whose unused high bits are padding.
    """
    free: set[int] = set()
    streams: set[int] = set()
    one_entry: list[int] = []
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        at = zf.start_dir
        for info in zf.infolist():
            name, extra, comment = struct.unpack_from("<HHH", raw, at + 28)
            free.update((at + 4, at + 5), range(at + 34, at + 42))
            local = info.header_offset
            data = local + 30 + sum(struct.unpack_from("<HH", raw, local + 26))
            if info.compress_type == zipfile.ZIP_DEFLATED:
                free.add(data + info.compress_size - 1)
                streams.update(range(data, data + info.compress_size))
            one_entry = [*range(at, at + 46 + name), *range(local, data)]
            one_entry += [data + info.compress_size - 1] * 8
            at += 46 + name + extra + comment
    return free, streams, one_entry


def _contents(raw: bytes) -> list[tuple[str, bytes]]:
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        return [(info.orig_filename, zf.read(info)) for info in zf.infolist()]


def test_a_changed_bundle_verifies_only_if_no_content_changed(tmp_path: Path) -> None:
    key, _ = generate_keypair(tmp_path / "key")
    signer = LocalSigner(key)
    raw = _bundle(tmp_path, "one", signer)[0].read_bytes()
    free, streams, one_entry = _bytes_without_content(raw)
    pick = random.Random(110)
    offsets = one_entry + [pick.randrange(len(raw)) for _ in range(60)]
    refused = 0
    for number, offset in enumerate(offsets):
        changed = bytearray(raw)
        changed[offset] ^= 1 << number % 8
        try:
            with zipfile.ZipFile(io.BytesIO(changed)) as zf:
                accepted = verify_bundle_archive(
                    zf, trusted_public_pems=[signer.public_pem]
                ).fully_verified
        except (*ARCHIVE_OPEN_ERRORS, BundleArchiveError):
            accepted = False
        if accepted:
            # What is signed is what each member unpacks to, and deflate can write the
            # same bytes in more than one way, so a byte of a compressed stream may
            # verify. Which ones do differs with each build's key and times. A header,
            # name or directory byte may only if it is one of the free ones.
            assert offset in free | streams, offset
            assert _contents(bytes(changed)) == _contents(raw), offset
        refused += not accepted
    assert refused > len(offsets) // 2


def test_a_bundle_changed_where_nothing_is_signed_is_still_refused(world: _World) -> None:
    raw = bytearray(world.q1_path.read_bytes())
    raw[min(_bytes_without_content(bytes(raw))[0])] ^= 0x80
    world.q1_path.write_bytes(raw)
    with pytest.raises(AssessmentCycleError, match="altered"):
        world.diff(world.q1(), world.q2())


def test_other_system_and_reversed_order_are_refused(world: _World, tmp_path: Path) -> None:
    path, digest, _ = _bundle(
        tmp_path, "theirs", world.signer, "2026-05-01T10:00:00Z", system_id="other"
    )
    with pytest.raises(AssessmentCycleError, match="different systems"):
        world.diff(
            world.q1(), world.q2(system_id="other", bundles=(digest,)), current_bundles=[path]
        )
    with pytest.raises(AssessmentCycleError, match="does not end after"):
        world.diff(
            world.q1(),
            world.q2(),
            previous=sign_cycle(world.q2(), world.signer),
            previous_bundles=[world.q2_path],
            current=sign_cycle(world.q1(), world.signer),
            current_bundles=[world.q1_path],
        )


def test_prose_is_not_accepted_as_a_control_id(world: _World) -> None:
    with pytest.raises(ValueError):
        world.q1(controls={"a sentence of criteria text": "covered"})


def test_an_expected_report_without_a_digest_is_missing(world: _World) -> None:
    missing = ("third_party_reports", "pentest", "missing_report")
    for digest, is_missing in ((None, True), (_digest("report"), False)):
        diff = world.diff(
            world.q1(),
            world.q2(
                third_party_reports={"pentest": digest},
                expected_third_party_reports=("pentest",),
            ),
        )
        assert (missing in _kinds(diff.gaps)) is is_missing


@pytest.mark.parametrize(
    ("started", "finished"),
    [
        ("2025-12-31T23:59:59Z", None),
        ("2026-04-01T00:00:00Z", None),
        ("2026-03-30T00:00:00Z", "2026-04-01T00:00:00Z"),
        ("2026-02-01T10:00:00", None),  # no time zone, so not a moment in the period
    ],
)
def test_a_bundle_of_a_run_outside_the_period_is_refused(
    world: _World, tmp_path: Path, started: str, finished: str | None
) -> None:
    path, digest, _ = _bundle(tmp_path, "other", world.signer, started, finished)
    with pytest.raises(AssessmentCycleError, match="previous cycle: other.zip .* period"):
        world.diff(world.q1(bundles=(digest,)), world.q2(), previous_bundles=[path])


def test_a_run_on_the_edges_of_the_period_is_inside_it(world: _World, tmp_path: Path) -> None:
    path, digest, _ = _bundle(
        tmp_path, "edges", world.signer, "2026-01-01T00:00:00Z", "2026-03-31T23:59:59.999999Z"
    )
    assert world.diff(world.q1(bundles=(digest,)), world.q2(), previous_bundles=[path])


def test_no_control_character_leaves_render_text(world: _World) -> None:
    name = "x\u0085\u009b2J\u2028\u202e"
    diff = world.diff(world.q1(), world.q2(tools={"search": None, name: None}))
    text = diff.render_text()
    assert "  tools x\\x85\\x9b2J\\u2028\\u202e: added\n" in text
    assert all(ch == "\n" or ch.isprintable() for ch in text)


def test_every_signature_is_checked(world: _World, tmp_path: Path) -> None:
    envelope = sign_cycle(world.q2(), world.signer)
    good = envelope["signatures"][0]
    key, _ = generate_keypair(tmp_path / "second")
    second = LocalSigner(key)
    payload = base64.b64decode(envelope["payload"])
    cosigned = dsse_sign_payload(payload, DSSE_PAYLOAD_TYPE, second)["signatures"][0]
    zeros = {"sig": base64.b64encode(bytes(64)).decode()}
    for signatures in (
        [good, zeros], [good, {}], [good, "x"], [good, cosigned], [good] * 17, [], "x", None,
    ):
        with pytest.raises(AssessmentCycleError):
            world.diff(world.q1(), world.q2(), current=dict(envelope, signatures=signatures))
    assert world.diff(
        world.q1(),
        world.q2(),
        current=dict(envelope, signatures=[good, cosigned]),
        trusted_cycle_signers=[world.signer.public_pem, second.public_pem],
    )


@pytest.mark.parametrize("kind", ["https://in-toto.io/Statement/v0.1", None])
def test_a_statement_of_another_type_is_refused(world: _World, kind: str | None) -> None:
    signed = sign_cycle(world.q2(), world.signer)
    statement = json.loads(base64.b64decode(signed["payload"]))
    other = dsse_sign(dict(statement, _type=kind), world.signer)
    with pytest.raises(AssessmentCycleError, match="statement type"):
        world.diff(world.q1(), world.q2(), current=other)


def test_sign_cycle_writes_no_null_for_an_unset_field(world: _World) -> None:
    manifest = world.q2(
        agents={"planner": {}},
        tools={"search": None},
        policies=None,
        evaluations={"case-1": {"suite_revision": "s1", "outcome": "pass"}},
    )
    signed = sign_cycle(manifest, world.signer)
    predicate = json.loads(base64.b64decode(signed["payload"]))["predicate"]
    assert "policies" not in predicate
    assert predicate["agents"] == {"planner": {}}
    assert predicate["evaluations"]["case-1"] == {
        "suite_revision": "s1", "outcome": "pass", "source": "internal"
    }
    # A null inside a mapping is a value, "digest not known", and has to stay.
    assert predicate["tools"] == {"search": None}
    assert CycleManifest.model_validate(predicate) == manifest


def test_sign_cycle_refuses_what_no_reader_would_open(world: _World) -> None:
    names = tuple(f"{number:0200d}" for number in range(65_000))
    with pytest.raises(AssessmentCycleError, match="too large"):
        sign_cycle(world.q2(declared_unknown=names), world.signer)


def _unchanged(world: _World, **changes: Any) -> CycleManifest:
    """A second quarter that declares what the first one declared."""
    q1 = world.q1().model_dump()
    passed = {"suite_revision": "s1", "outcome": "pass", "run_id": world.q2_run}
    data = {k: q1[k] for k in ("agents", "tools", "remediations")}
    return world.q2(**{**data, "evaluations": {"case-1": passed}, **changes})


@pytest.mark.parametrize(
    ("left_out", "curation", "note"),
    [
        (["run-left-out"], None, "1 of the 2 runs"),
        (None, {"items": []}, "an operator picked these runs"),
        ([], {"items": []}, "an operator picked these runs"),
        # It holds every run it lists: saying so counts no more than saying nothing.
        ([], None, None),
    ],
)
def test_a_partial_or_curated_bundle_is_an_uncertainty(
    world: _World,
    tmp_path: Path,
    left_out: list[str] | None,
    curation: dict[str, Any] | None,
    note: str | None,
) -> None:
    (capsule,) = (m.parent for m in tmp_path.glob("runs-q1/**/capsule.yaml"))
    path = CapsuleSetBundleBuilder(
        [capsule],
        world.signer,
        tmp_path / "set.zip",
        curation=curation,
        population=None if left_out is None else [world.q1_run, *left_out],
    ).build()
    digest = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    diff = world.diff(
        world.q1(bundles=(digest,)), _unchanged(world), previous_bundles=[path]
    )
    assert diff.equivalent is (note is None)
    if note is not None:
        (found,) = diff.uncertainties
        assert (found.section, found.item, found.kind) == (
            "cycle", digest, "previous_bundle_scope_limited"
        )
        assert note in found.detail


@pytest.mark.parametrize("label", ["previous", "current"])
def test_what_a_seal_does_not_cover_is_an_uncertainty(
    world: _World, monkeypatch: pytest.MonkeyPatch, label: str
) -> None:
    note = "run r: not exported, not covered by the seal x\u202e"
    noted = world.q1_run if label == "previous" else world.q2_run

    def verify(*args: Any, **kwargs: Any) -> Any:
        result = verify_bundle_archive(*args, **kwargs)
        if noted in result.signatures.signed_run_ids:
            result.signatures.seal_notes.append(note)
        return result

    monkeypatch.setattr(assessment_cycle, "verify_bundle_archive", verify)
    diff = world.diff(world.q1(), _unchanged(world))
    digest = world.q1_digest if label == "previous" else world.q2_digest
    (found,) = diff.uncertainties
    assert (found.item, found.kind, found.detail) == (
        digest, f"{label}_seal_does_not_cover_everything", note
    )
    assert "\u202e" not in diff.render_text()


def test_an_expected_report_that_is_no_longer_expected_is_a_gap(world: _World) -> None:
    dropped = ("third_party_reports", "pentest", "expected_report_dropped")
    q1 = world.q1(expected_third_party_reports=("pentest",))
    diff = world.diff(q1, _unchanged(world))
    assert _kinds(diff.gaps) == {dropped}
    # Named without a digest is not supplied; with one, nothing is missing.
    named = {"pentest": None}
    assert dropped in _kinds(world.diff(q1, _unchanged(world, third_party_reports=named)).gaps)
    supplied = {"pentest": _digest("report")}
    assert not world.diff(q1, _unchanged(world, third_party_reports=supplied)).gaps
    # Still expected and not there: one gap, not two.
    kept = _unchanged(world, expected_third_party_reports=("pentest",))
    assert _kinds(world.diff(q1, kept).gaps) == {
        ("third_party_reports", "pentest", "missing_report")
    }


@pytest.mark.parametrize("name", ["pentest", "pentest-2026"])
def test_the_report_of_the_earlier_cycle_is_an_uncertainty(world: _World, name: str) -> None:
    diff = world.diff(
        world.q1(third_party_reports={"pentest": _digest("report")}),
        _unchanged(world, third_party_reports={name: _digest("report")}),
    )
    reused = ("third_party_reports", name, "report_reused_from_previous_cycle")
    assert _kinds(diff.uncertainties) == {reused}
    fresh = world.diff(
        world.q1(third_party_reports={"pentest": _digest("report")}),
        _unchanged(world, third_party_reports={name: _digest("new report")}),
    )
    assert not fresh.uncertainties


@pytest.mark.parametrize(
    ("start", "uncovered"),
    [
        (datetime(2026, 4, 1, tzinfo=timezone.utc), False),
        (datetime(2026, 4, 1, 0, 0, 0, 999999, tzinfo=timezone.utc), False),  # one second
        (datetime(2026, 4, 1, 0, 0, 1, tzinfo=timezone.utc), True),
        (datetime(2026, 5, 1, tzinfo=timezone.utc), True),
    ],
)
def test_time_that_neither_period_covers_is_an_uncertainty(
    world: _World, start: datetime, uncovered: bool
) -> None:
    diff = world.diff(world.q1(), _unchanged(world, period_start=start))
    found = ("cycle", "2026-Q2", "time_between_periods_not_covered")
    assert _kinds(diff.uncertainties) == ({found} if uncovered else set())
    assert diff.equivalent is not uncovered


def _case(outcome: str, run_id: str) -> dict[str, Any]:
    return {"case-1": {"suite_revision": "s1", "outcome": outcome, "run_id": run_id}}


@pytest.mark.parametrize(
    ("before", "after"), [("fail", "fail"), ("fail", "error"), ("error", "fail")]
)
def test_a_case_that_keeps_failing_is_a_gap(world: _World, before: str, after: str) -> None:
    diff = world.diff(
        world.q1(evaluations=_case(before, world.q1_run)),
        world.q2(evaluations=_case(after, world.q2_run)),
    )
    assert _kinds(diff.gaps) == {("evaluations", "case-1", "still_failing")}


@pytest.mark.parametrize("before", ["fail", "error"])
def test_a_failing_case_that_was_not_run_again_is_a_gap(world: _World, before: str) -> None:
    diff = world.diff(
        world.q1(evaluations=_case(before, world.q1_run)),
        world.q2(evaluations=_case("not_run", world.q2_run)),
    )
    assert _kinds(diff.gaps) == {("evaluations", "case-1", "failing_case_not_rerun")}
    assert ("evaluations", "case-1", "not_run") in _kinds(diff.uncertainties)


def test_leaving_out_every_result_does_not_hide_the_failing_cases(world: _World) -> None:
    earlier = {
        **_case("fail", world.q1_run),
        "case-2": {"suite_revision": "s1", "outcome": "pass", "run_id": world.q1_run},
    }
    diff = world.diff(world.q1(evaluations=earlier), world.q2(evaluations=None))
    assert _kinds(diff.gaps) == {("evaluations", "case-1", "failing_case_dropped")}
    assert ("evaluations", "*", "not_inventoried") in _kinds(diff.uncertainties)


@pytest.mark.parametrize(
    "change", [{"schema_version": "assessment-cycle/0.2"}, {"added_later": ["x"]}]
)
def test_a_manifest_this_reader_does_not_know_is_refused(
    world: _World, change: dict[str, Any]
) -> None:
    signed = sign_cycle(world.q2(), world.signer)
    statement = json.loads(base64.b64decode(signed["payload"]))
    statement["predicate"].update(change)
    newer = dsse_sign(statement, world.signer)
    # Refused, not read without the part it does not know.
    with pytest.raises(AssessmentCycleError, match="current cycle: invalid manifest"):
        world.diff(world.q1(), world.q2(), current=newer)


@pytest.mark.parametrize(
    ("label", "started"),
    [("previous", "2026-02-01T10:00:00Z"), ("current", "2026-05-01T10:00:00Z")],
)
def test_a_bundle_of_another_system_is_refused(
    world: _World, tmp_path: Path, label: str, started: str
) -> None:
    path, digest, _ = _bundle(
        tmp_path, "theirs", world.signer, started, system_id="their-billing-agent"
    )
    cycle = {"previous": world.q1, "current": world.q2}[label](bundles=(digest,))
    cycles = (cycle, world.q2()) if label == "previous" else (world.q1(), cycle)
    with pytest.raises(AssessmentCycleError, match=f"{label} cycle: theirs.zip .* another system") as refused:
        world.diff(*cycles, **{f"{label}_bundles": [path]})
    # The other system's name is not repeated.
    assert "billing" not in str(refused.value)


@pytest.mark.parametrize("value", [None, 42, "", ["demo-support-agent"], "demo-support-agent "])
def test_a_signed_value_that_is_not_the_cycles_name_is_refused(
    world: _World, tmp_path: Path, value: Any
) -> None:
    path, digest, _ = _bundle(tmp_path, "odd", world.signer, recorded={"system_id": value})
    with pytest.raises(AssessmentCycleError, match="another system"):
        world.diff(world.q1(bundles=(digest,)), world.q2(), previous_bundles=[path])


def test_a_bundle_that_names_no_system_is_compared_and_listed(
    world: _World, tmp_path: Path
) -> None:
    path, digest, _ = _bundle(tmp_path, "unnamed", world.signer, system_id=None)
    old = world.q1(bundles=(digest,), evaluations=None)

    diff = world.diff(old, world.q2(), previous_bundles=[path])

    assert ("cycle", digest, "previous_bundle_names_no_system") in _kinds(diff.uncertainties)
    assert not any("current_bundle_names" in f.kind for f in diff.uncertainties)
    assert diff.changes


@pytest.mark.parametrize("second", [None, "their-billing-agent"])
def test_every_run_of_a_bundle_is_checked(
    world: _World, tmp_path: Path, second: str | None
) -> None:
    _bundle(tmp_path, "second", world.signer, system_id=second)
    capsules = [
        next(tmp_path.glob(f"runs-{name}/**/capsule.yaml")).parent for name in ("q1", "second")
    ]
    path = CapsuleSetBundleBuilder(capsules, world.signer, tmp_path / "both.zip").build()
    digest = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    old = world.q1(bundles=(digest,))

    if second is None:
        diff = world.diff(old, world.q2(), previous_bundles=[path])
        assert ("cycle", digest, "previous_bundle_names_no_system") in _kinds(diff.uncertainties)
    else:
        with pytest.raises(AssessmentCycleError, match="another system"):
            world.diff(old, world.q2(), previous_bundles=[path])

