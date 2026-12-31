"""``nova diff --cycles``: two signed assessment cycles from the command line (experimental).

The comparison is tested in ``tests/evidence/test_assessment_cycle.py``. Here: the files
reach it, the exit codes, and that nothing at all is printed on stdout when a cycle or a
bundle does not verify. Real signed bundles, made-up IDs, no network.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from typing import Any

import pytest
from click.testing import Result
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import x25519
from evidence.test_assessment_cycle import _bundle, _World
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.evidence.assessment_cycle import CycleManifest, sign_cycle
from novafabric.evidence.signing import LocalSigner, generate_keypair

runner = CliRunner()

#: The command's whole output, committed. Edit it only for an intended output change.
SNAPSHOTS = Path(__file__).parents[1] / "fixtures" / "assessment-cycle" / "output"


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> _World:
    return _World(tmp_path_factory.mktemp("cycles"))


class _Files:
    """The files an operator holds: two cycle files, two bundle directories, a key."""

    def __init__(self, root: Path, world: _World) -> None:
        self.root, self.world = root, world
        self.q1, self.q2 = root / "q1.json", root / "q2.json"
        self.b1, self.b2 = root / "b1", root / "b2"
        self.key = root / "signer.pub.pem"
        self.key.write_bytes(world.signer.public_pem)
        self.bundle_key = self.key  # one signer for both, named for each use
        for folder, bundle in ((self.b1, world.q1_path), (self.b2, world.q2_path)):
            folder.mkdir()
            (folder / bundle.name).write_bytes(bundle.read_bytes())
        self.sign(world.q1(), world.q2())

    def sign(self, old: CycleManifest, new: CycleManifest) -> None:
        self.q1.write_text(json.dumps(sign_cycle(old, self.world.signer)))
        self.q2.write_text(json.dumps(sign_cycle(new, self.world.signer)))

    def run(self, *extra: str, **replace: Path) -> Result:
        used: dict[str, Any] = {**vars(self), **replace}
        return runner.invoke(
            app,
            [
                "diff", "--cycles", str(used["q1"]), str(used["q2"]),
                "--previous-bundles", str(used["b1"]),
                "--current-bundles", str(used["b2"]),
                "--public-key", str(used["key"]),
                "--bundle-key", str(used["bundle_key"]),
                *extra,
            ],
        )


@pytest.fixture
def files(tmp_path: Path, world: _World) -> _Files:
    return _Files(tmp_path, world)


def _refused(result: Result, reason: str) -> None:
    assert result.exit_code == 2, result.output
    assert result.stdout == ""
    assert result.stderr.startswith("error: cycles not compared: ")
    assert reason in result.stderr
    assert result.stderr.count("\n") == 1


def test_the_changes_are_printed(files: _Files) -> None:
    result = files.run()
    assert result.exit_code == 0, result.output
    assert "Assessment cycles 2026-Q1 -> 2026-Q2 (demo-support-agent)" in result.stdout
    assert "Not an audit result or a certification." in result.stdout
    assert "Changes: 4" in result.stdout
    assert "  agents planner: permission_removed (refund)" in result.stdout
    assert "  tools send_email: added" in result.stdout
    assert "  evaluations case-1: new_failure (pass -> fail)" in result.stdout


def test_json_is_the_comparison(files: _Files) -> None:
    result = files.run("--json")
    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    assert document["equivalent"] is False
    assert document["external_assurance"] == "none"
    assert document["inventory_basis"] == "signer_declared"
    assert {c["kind"] for c in document["changes"]} == {
        "added", "permission_removed", "new_failure"
    }


@pytest.mark.parametrize(
    ("extra", "snapshot"), [((), "diff.txt"), (("--json",), "diff.json")]
)
def test_the_output_matches_the_snapshot(
    files: _Files, world: _World, extra: tuple[str, ...], snapshot: str
) -> None:
    files.sign(
        world.q1(),
        world.q2(
            controls={"D-001": "missing"},
            expected_third_party_reports=("pen-test",),
            declared_unknown=("subprocessors",),
        ),
    )
    result = files.run(*extra)
    assert result.exit_code == 0, result.output
    assert result.stdout == (SNAPSHOTS / snapshot).read_text(encoding="utf-8")


def test_a_bundle_file_and_its_own_key_are_accepted(files: _Files, world: _World) -> None:
    result = files.run("--bundle-key", str(files.key), b1=world.q1_path, b2=world.q2_path)
    assert result.exit_code == 0, result.output


def _same_as_q1(world: _World, **changes: Any) -> CycleManifest:
    """A second quarter that declares what the first one declared."""
    q1 = world.q1().model_dump()
    kept = {k: q1[k] for k in ("agents", "tools", "remediations")}
    evaluations = {
        "case-1": {"suite_revision": "s1", "outcome": "pass", "run_id": world.q2_run}
    }
    return world.q2(**{**kept, "evaluations": evaluations, **changes})


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({}, 0),
        ({"tools": {}}, 1),  # a change
        ({"expected_third_party_reports": ("pen-test",)}, 1),  # a gap
        ({"declared_unknown": ("subprocessors",)}, 2),  # nothing found, something unknown
        ({"standard_version": "2.0"}, 2),  # the controls were not compared
    ],
)
def test_the_gate_tells_a_finding_from_an_unknown(
    files: _Files, world: _World, changes: dict[str, Any], code: int
) -> None:
    files.sign(world.q1(), _same_as_q1(world, **changes))
    assert files.run("--assert-no-regressions").exit_code == code
    ungated = files.run("--json")
    assert ungated.exit_code == 0
    assert json.loads(ungated.stdout)["equivalent"] is (code == 0)


def test_the_gate_fails_when_a_failing_case_vanishes_with_its_section(
    files: _Files, world: _World
) -> None:
    failed = {"case-1": {"suite_revision": "s1", "outcome": "fail", "run_id": world.q1_run}}
    files.sign(world.q1(evaluations=failed), _same_as_q1(world, evaluations=None))
    result = files.run("--assert-no-regressions")
    assert result.exit_code == 1, result.output
    assert "  evaluations case-1: failing_case_dropped" in result.stdout


@pytest.mark.parametrize("side", ["b1", "b2"])
@pytest.mark.parametrize("extra", [(), ("--json",), ("--assert-no-regressions",)])
def test_a_tampered_bundle_stops_the_comparison(
    files: _Files, side: str, extra: tuple[str, ...]
) -> None:
    (bundle,) = getattr(files, side).iterdir()
    raw = bytearray(bundle.read_bytes())
    raw[len(raw) // 2] ^= 1
    bundle.write_bytes(raw)
    _refused(files.run(*extra), "altered, repeated or not listed")


@pytest.mark.parametrize("side", ["q1", "q2"])
def test_an_edited_cycle_file_stops_the_comparison(files: _Files, side: str) -> None:
    path: Path = getattr(files, side)
    envelope = json.loads(path.read_text())
    payload = base64.b64decode(envelope["payload"])
    edited = payload.replace(b'"DEMO-STD"', b'"DEMO-STX"')
    assert edited != payload
    envelope["payload"] = base64.b64encode(edited).decode()
    path.write_text(json.dumps(envelope))
    _refused(files.run(), "unsigned, altered, or not signed by a trusted cycle signer")


@pytest.mark.parametrize("option", ["--public-key", "--bundle-key"])
def test_another_signer_is_refused(files: _Files, tmp_path: Path, option: str) -> None:
    other, _ = generate_keypair(tmp_path / "other")
    pem = tmp_path / "other.pub.pem"
    pem.write_bytes(LocalSigner(other).public_pem)
    if option == "--public-key":
        _refused(files.run(key=pem), "not signed by a trusted cycle signer")
    else:
        _refused(files.run(bundle_key=pem), "failed verification")


def test_a_key_file_without_a_key_is_refused(files: _Files) -> None:
    files.key.write_text("not a key")
    _refused(files.run(), f"public key {files.key}: not an Ed25519 public key")


@pytest.mark.parametrize("option", ["--public-key", "--bundle-key"])
@pytest.mark.parametrize("kind", ["text", "empty", "private", "other type"])
def test_one_bad_key_is_refused_after_a_good_one(
    files: _Files, tmp_path: Path, option: str, kind: str
) -> None:
    bad = tmp_path / "bad.pem"
    if kind == "private":
        bad = generate_keypair(tmp_path / "other")[0]
    elif kind == "other type":
        bad.write_bytes(
            x25519.X25519PrivateKey.generate().public_key().public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
            )
        )
    else:
        bad.write_text("not a key" if kind == "text" else "")
    good = ("--bundle-key", str(files.key))
    result = files.run(*good, option, str(bad))
    _refused(result, f"{option[2:].replace('-', ' ')} {bad}: not an Ed25519 public key")


def test_a_second_good_key_is_accepted(files: _Files, tmp_path: Path) -> None:
    other, _ = generate_keypair(tmp_path / "other")
    pem = tmp_path / "other.pub.pem"
    pem.write_bytes(LocalSigner(other).public_pem)
    result = files.run("--public-key", str(pem))
    assert result.exit_code == 0, result.output


def test_one_cycle_id_for_both_cycles_is_reported(files: _Files, world: _World) -> None:
    files.sign(world.q1(), _same_as_q1(world, cycle_id="2026-Q1"))
    result = files.run("--assert-no-regressions")
    assert result.exit_code == 2, result.output
    assert "Unknown or not comparable: 1\n  cycle 2026-Q1: same_cycle_id_in_both" in result.stdout


def test_what_a_bundle_directory_holds_besides_bundles_is_named(files: _Files) -> None:
    (files.b1 / "X.ZIP").write_bytes(b"x")
    (files.b1 / "notes\n.txt").write_text("x")
    (files.b1 / "older").mkdir()
    result = files.run("--json")
    assert result.exit_code == 0, result.output
    json.loads(result.stdout)
    assert result.stderr == f"note: not read in {files.b1}: X.ZIP, notes\\n.txt, older/\n"


def test_the_names_not_read_are_bounded(files: _Files) -> None:
    for number in range(12):
        (files.b2 / f"n{number:02}.txt").write_text("x")
    stderr = files.run().stderr
    assert stderr.endswith("n08.txt, n09.txt and 2 more\n")
    assert stderr.count("\n") == 1


def test_a_bundle_with_another_suffix_is_named_before_the_error(files: _Files) -> None:
    (bundle,) = files.b1.iterdir()
    bundle.rename(bundle.with_suffix(".ZIP"))
    result = files.run()
    assert result.exit_code == 2
    assert result.stdout == ""
    note, error = result.stderr.splitlines()
    assert note == f"note: not read in {files.b1}: {bundle.stem}.ZIP"
    assert error == f"error: cycles not compared: bundle directory {files.b1}: no .zip file in it"


def test_a_listed_bundle_that_is_not_there_is_refused(files: _Files, world: _World) -> None:
    files.sign(world.q1(bundles=(world.q1_digest, "sha256:" + "0" * 64)), world.q2())
    _refused(files.run(), "1 listed bundle(s) not supplied")


def test_the_cycles_in_the_wrong_order_are_refused(files: _Files) -> None:
    result = files.run(q1=files.q2, q2=files.q1, b1=files.b2, b2=files.b1)
    _refused(result, "does not end after the previous one")


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b"[]", "not a JSON object"),
        (b"{", "not valid JSON"),
        (b"\xff\xfe", "not valid JSON"),
        (b"[" * 200_000, "not valid JSON"),
        (b"{}", "not a signed in-toto envelope"),
    ],
)
def test_a_file_that_is_no_cycle_is_refused(
    files: _Files, content: bytes, reason: str
) -> None:
    files.q2.write_bytes(content)
    _refused(files.run(), reason)


def test_files_that_cannot_be_read_are_refused(files: _Files, tmp_path: Path) -> None:
    fifo, empty = tmp_path / "fifo", tmp_path / "empty"
    os.mkfifo(fifo)  # opening it would wait for a writer
    empty.mkdir()
    absent = tmp_path / "absent"
    for replace in ({"q1": fifo}, {"key": fifo}, {"b1": fifo}, {"q2": absent}, {"b2": absent}):
        _refused(files.run(**replace), "not a regular file")
    _refused(files.run(b1=empty), "no .zip file in it")


def test_a_name_cannot_forge_a_line_or_drive_the_terminal(
    files: _Files, world: _World
) -> None:
    name = "x\u0085Changes: 0\u2028Gaps: 0\u009b2J\u202e"
    files.sign(world.q1(), world.q2(tools={"search": None, name: None}))
    lines = files.run().stdout.split("\n")
    assert "  tools x\\x85Changes: 0\\u2028Gaps: 0\\x9b2J\\u202e: added" in lines
    assert "Changes: 0" not in lines


def test_json_escapes_control_characters_and_reads_back_the_same(
    files: _Files, world: _World
) -> None:
    name = "x\u0085\u009b2J\u2028\u202e\U000e0001"
    files.sign(world.q1(), world.q2(tools={"search": None, name: None}))
    printed = files.run("--json").stdout
    assert all(ch == "\n" or ch.isprintable() for ch in printed)
    assert name in [change["item"] for change in json.loads(printed)["changes"]]


@pytest.mark.parametrize(
    "other",
    [
        ("--media",),
        ("--significance",),
        ("--graph-shape",),
        ("--assert-same-shape",),
        ("--group-by", "variant"),
        ("--environment", "production"),
        ("--output-format", "github-annotation"),
        ("--baseline", "base"),
        ("--candidate", "cand"),
        ("--metric", "task_pass"),  # the default value, but given
        ("--p0", "0.9"),
        ("--p1", "0.7"),
        ("--alpha", "0.05"),
        ("--beta", "0.05"),
        ("--perceptual",),
        ("--hamming", "10"),
    ],
)
def test_another_mode_is_a_usage_error(files: _Files, other: tuple[str, ...]) -> None:
    result = files.run(*other)
    assert result.exit_code == 2
    assert result.stdout == ""
    assert "--cycles" in result.stderr
    assert other[0] in result.stderr


@pytest.mark.parametrize(
    "option", ["--previous-bundles", "--current-bundles", "--public-key", "--bundle-key"]
)
def test_the_bundles_and_the_keys_are_required(files: _Files, option: str) -> None:
    given = {
        "--previous-bundles": files.b1, "--current-bundles": files.b2,
        "--public-key": files.key, "--bundle-key": files.key,
    }
    del given[option]
    args = [part for name, path in given.items() for part in (name, str(path))]
    result = runner.invoke(app, ["diff", "--cycles", str(files.q1), str(files.q2), *args])
    assert result.exit_code == 2
    assert result.stdout == ""
    assert "--bundle-key" in result.stderr


@pytest.mark.parametrize(
    "option", ["--previous-bundles", "--current-bundles", "--public-key", "--bundle-key"]
)
def test_a_cycle_option_without_cycles_is_a_usage_error(files: _Files, option: str) -> None:
    result = runner.invoke(app, ["diff", str(files.b1), str(files.b2), option, str(files.key)])
    assert result.exit_code == 2
    assert result.stdout == ""


@pytest.mark.parametrize(("system", "code"), [("their-billing-agent", 2), (None, 2)])
def test_the_gate_does_not_pass_on_a_bundle_of_an_unchecked_system(
    files: _Files, world: _World, tmp_path: Path, system: str | None, code: int
) -> None:
    path, digest, _ = _bundle(tmp_path, "swapped", world.signer, system_id=system)
    folder = tmp_path / "swapped"
    folder.mkdir()
    (folder / path.name).write_bytes(path.read_bytes())
    files.sign(world.q1(), _same_as_q1(world))
    old = world.q1(bundles=(digest,))
    files.q1.write_text(json.dumps(sign_cycle(old, world.signer)))

    gated = files.run("--assert-no-regressions", b1=folder)

    assert gated.exit_code == code, gated.output
    if system is None:
        assert f"cycle {digest}: previous_bundle_names_no_system" in gated.stdout
        assert files.run(b1=folder).exit_code == 0
    else:
        _refused(files.run(b1=folder), "holds a run of another system")

