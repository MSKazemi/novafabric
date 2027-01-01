"""``nova evidence sample-index`` and ``verify-sample``: a signed, offline audit sample."""

from __future__ import annotations

import base64
import hashlib
import json
import socket
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml
from typer.testing import CliRunner, Result

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app
from novafabric.evidence.bundle import EvidenceBundleBuilder
from novafabric.evidence.intoto import dsse_sign
from novafabric.evidence.sample_index import (
    SampleStatus,
    _recorded,
    _sample_status,
    build_sample_index,
    select_seeded,
)
from novafabric.evidence.signing import LocalSigner, generate_keypair

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)


def _key(tmp_path: Path, name: str = "keys") -> tuple[Path, Path]:
    (tmp_path / name).mkdir()
    return generate_keypair(tmp_path / name)


def _bundle(tmp_path: Path, key: Path, name: str) -> tuple[Path, str]:
    """A signed Evidence Bundle of one captured run, and that run's id."""
    run = CaptureOrchestrator(base_dir=tmp_path / "runs").run(
        command=[sys.executable, "-c", "pass"]
    )
    (tmp_path / "bundles").mkdir(exist_ok=True)
    out = tmp_path / "bundles" / name
    result = runner.invoke(
        app, ["export-evidence", str(run.capsule_dir), "--key", str(key), "--output", str(out)]
    )
    assert result.exit_code == 0, result.output
    with zipfile.ZipFile(out) as zf:
        envelope = json.loads(zf.read("attestations/run.intoto.json"))
    statement = json.loads(base64.b64decode(envelope["payload"]))
    return out, statement["predicate"]["run_id"]


def _index(tmp_path: Path, key: Path, runs: list[str], *extra: str) -> Result:
    (tmp_path / "runs.txt").write_text("\n".join(runs) + "\n")
    args = ["evidence", "sample-index", "--population", "runs.txt", "--key", str(key)]
    return runner.invoke(app, [*args, "--output", "index.json", *extra])


def _verify(pub: Path) -> Result:
    args = ["evidence", "verify-sample", "index.json", "--bundle-dir", "bundles"]
    return runner.invoke(app, [*args, "--public-key", str(pub)])


def _statement(path: Path) -> dict[str, Any]:
    return json.loads(base64.b64decode(json.loads(path.read_text())["payload"]))


def test_a_sample_verifies_offline_under_the_pinned_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key, pub = _key(tmp_path)
    bundle, run_id = _bundle(tmp_path, key, "a.zip")
    result = _index(
        tmp_path, key, [run_id, "run-other"], "--select", run_id, "--bundle", str(bundle),
        "--control", "E015.1", "--control-release", "2026-Q4",
    )  # fmt: skip
    assert result.exit_code == 0, result.output

    def _no_network(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("verification opened a socket")

    monkeypatch.setattr(socket, "socket", _no_network)
    verified = _verify(pub)

    assert verified.exit_code == 0, verified.output
    assert "VALID" in verified.output
    assert "omitted 1" in verified.output
    predicate = _statement(tmp_path / "index.json")["predicate"]
    assert predicate["controls"]["ids"] == ["E015.1"]
    assert predicate["counts"]["with_bundle"] == 1


def test_modified_missing_wrong_signer_and_unobserved_never_pass(tmp_path: Path) -> None:
    key, pub = _key(tmp_path)
    _other_key, other_pub = _key(tmp_path, "other")
    bundle, run_id = _bundle(tmp_path, key, "a.zip")
    result = _index(
        tmp_path, key, [run_id, "run-unexported"],
        "--select", run_id, "--select", "run-unexported", "--bundle", str(bundle),
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    unobserved = _verify(pub)
    assert unobserved.exit_code == 1
    assert "NOT_OBSERVED" in unobserved.output

    wrong = _verify(other_pub)
    assert wrong.exit_code == 1
    assert "not valid" in wrong.output

    bundle.write_bytes(bundle.read_bytes() + b"x")
    assert "INVALID_SEAL" in _verify(pub).output
    bundle.unlink()
    assert "MISSING" in _verify(pub).output


def test_a_bundle_signed_by_an_unpinned_key_is_unverifiable(tmp_path: Path) -> None:
    key, pub = _key(tmp_path)
    other_key, _ = _key(tmp_path, "other")
    bundle, run_id = _bundle(tmp_path, other_key, "a.zip")
    built = _index(tmp_path, key, [run_id], "--select", run_id, "--bundle", str(bundle))
    assert built.exit_code == 0, built.output

    result = _verify(pub)

    assert result.exit_code == 1
    assert "UNVERIFIABLE" in result.output


def test_a_resigned_index_that_swaps_the_seeded_sample_is_reported(tmp_path: Path) -> None:
    key, pub = _key(tmp_path)
    runs = [f"run-{i}" for i in range(8)]
    assert _index(tmp_path, key, runs, "--size", "2", "--seed", "s1").exit_code == 0
    statement = _statement(tmp_path / "index.json")
    samples = statement["predicate"]["samples"]
    chosen = [s["run_id"] for s in samples]
    assert chosen == select_seeded(list(reversed(runs)), size=2, seed="s1")
    samples[0]["run_id"] = next(r for r in runs if r not in chosen)
    (tmp_path / "index.json").write_text(json.dumps(dsse_sign(statement, LocalSigner(key))))
    (tmp_path / "bundles").mkdir()

    result = _verify(pub)

    assert result.exit_code == 1
    assert "not what the seed and population give" in result.output


@pytest.mark.parametrize("counts", [[], {}, "x"])
def test_counts_of_another_shape_are_a_problem_not_a_traceback(
    tmp_path: Path, counts: object
) -> None:
    key, pub = _key(tmp_path)
    assert _index(tmp_path, key, ["run-a"], "--select", "run-a").exit_code == 0
    statement = _statement(tmp_path / "index.json")
    statement["predicate"]["counts"] = counts
    (tmp_path / "index.json").write_text(json.dumps(dsse_sign(statement, LocalSigner(key))))
    (tmp_path / "bundles").mkdir()

    result = _verify(pub)

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit), result.exception
    assert "the counts do not match the lists" in result.output


@pytest.mark.parametrize(
    ("runs", "extra"),
    [
        (["run-a", "run-a"], ["--select", "run-a"]),
        (["run-a"], ["--select", "run-b"]),
        (["run-a"], ["--size", "1"]),
        (["run-a"], ["--size", "2", "--seed", "s"]),
        (["run-a"], ["--select", "run-a", "--control", "free text", "--control-release", "r"]),
    ],
)
def test_ambiguous_input_is_refused_and_nothing_is_written(
    tmp_path: Path, runs: list[str], extra: list[str]
) -> None:
    key, _ = _key(tmp_path)

    result = _index(tmp_path, key, runs, *extra)

    assert result.exit_code == 1, result.output
    assert not (tmp_path / "index.json").exists()


def test_an_unsigned_and_an_unfinished_bundle_each_have_their_own_status(
    tmp_path: Path,
) -> None:
    key, pub = _key(tmp_path)
    keys = [pub.read_bytes()]
    signed, _ = _bundle(tmp_path, key, "signed.zip")
    unsigned = signed.with_name("unsigned.zip")
    with zipfile.ZipFile(signed) as src, zipfile.ZipFile(unsigned, "w") as dst:
        for name in src.namelist():
            data = src.read(name)
            if name == "manifest.json":
                data = json.dumps({**json.loads(data), "attestations": []}).encode()
            dst.writestr(name, data)
    run = CaptureOrchestrator(base_dir=tmp_path / "stopped").run(
        command=[sys.executable, "-c", "pass"]
    )
    manifest = run.capsule_dir / "capsule.yaml"
    recorded = yaml.safe_load(manifest.read_text())
    recorded["metadata"] = {
        **(recorded.get("metadata") or {}), "capture_incomplete": "stopped part way",
    }  # fmt: skip
    manifest.write_text(yaml.safe_dump(recorded))
    unfinished = signed.with_name("unfinished.zip")
    EvidenceBundleBuilder(run.capsule_dir, LocalSigner(key), unfinished).build()

    statuses = {}
    for path in (signed, unsigned, unfinished):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        entry = {"run_id": "r", "bundle": path.name, "sha256": digest}
        with zipfile.ZipFile(path) as zf:
            envelope = json.loads(zf.read("attestations/run.intoto.json"))
        entry["run_id"] = json.loads(base64.b64decode(envelope["payload"]))["predicate"]["run_id"]
        statuses[path.stem] = _sample_status(entry, path.parent, keys)[0]

    assert statuses == {
        "signed": SampleStatus.VALID,
        "unsigned": SampleStatus.UNSIGNED,
        "unfinished": SampleStatus.INCOMPLETE,
    }


def test_the_order_of_the_input_does_not_change_the_index(tmp_path: Path) -> None:
    key, _ = _key(tmp_path)
    first, first_id = _bundle(tmp_path, key, "a.zip")
    second, second_id = _bundle(tmp_path, key, "b.zip")
    runs = [first_id, second_id, *(f"run-{i}" for i in range(6))]

    def build(population: list[str], bundles: list[Path], controls: list[str]) -> dict[str, Any]:
        envelope = build_sample_index(
            population, bundles, LocalSigner(key), now=datetime(2026, 1, 2, tzinfo=timezone.utc),
            size=len(runs), seed="s1", controls=controls, control_release="2026-Q4",
        )  # fmt: skip
        statement: dict[str, Any] = json.loads(base64.b64decode(envelope["payload"]))
        return statement

    once = build(runs, [first, second], ["E015.1", "E015.2"])
    again = build(runs[::-1], [second, first], ["E015.2", "E015.1"])

    assert once["predicate"]["counts"]["with_bundle"] == 2
    assert again == once


def test_a_bundle_of_another_tenant_never_stands_in_for_a_sampled_run(tmp_path: Path) -> None:
    """Both tenants' bundles are genuine and signed with one key; only the run differs."""
    key, pub = _key(tmp_path)
    ours, our_run = _bundle(tmp_path, key, "ours.zip")
    theirs, their_run = _bundle(tmp_path, key, "theirs.zip")

    # The index cannot be built with a bundle that holds no sampled run ...
    args = [our_run, "--select", our_run, "--bundle"]
    refused = _index(tmp_path, key, [args[0]], *args[1:], str(theirs))
    assert refused.exit_code == 1
    assert "holds no sampled run" in refused.output

    # ... and an index that is signed over it all the same does not verify.
    built = _index(tmp_path, key, [args[0]], *args[1:], str(ours))
    assert built.exit_code == 0, built.output
    statement = _statement(tmp_path / "index.json")
    [sample] = statement["predicate"]["samples"]
    sample.update(bundle="theirs.zip", sha256=hashlib.sha256(theirs.read_bytes()).hexdigest())
    (tmp_path / "index.json").write_text(json.dumps(dsse_sign(statement, LocalSigner(key))))

    result = _verify(pub)

    assert result.exit_code == 1
    assert "the bundle does not hold this run" in result.output
    assert their_run not in result.output


def test_a_resigned_index_that_repeats_a_sample_is_reported(tmp_path: Path) -> None:
    key, pub = _key(tmp_path)
    result = _index(tmp_path, key, ["run-a", "run-b"], "--select", "run-a")
    assert result.exit_code == 0, result.output
    statement = _statement(tmp_path / "index.json")
    statement["predicate"]["samples"] *= 2
    (tmp_path / "index.json").write_text(json.dumps(dsse_sign(statement, LocalSigner(key))))
    (tmp_path / "bundles").mkdir()

    result = _verify(pub)

    assert result.exit_code == 1
    assert "a run is listed twice" in result.output


def test_the_index_repeats_when_and_how_each_run_was_captured(tmp_path: Path) -> None:
    key, pub = _key(tmp_path)
    bundle, run_id = _bundle(tmp_path, key, "a.zip")
    result = _index(
        tmp_path, key, [run_id, "run-other"],
        "--select", run_id, "--select", "run-other", "--bundle", str(bundle),
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    with zipfile.ZipFile(bundle) as zf:
        capsule = yaml.load(zf.read("run-capsule/capsule.yaml"), Loader=yaml.BaseLoader)

    recorded, unobserved = [
        s["recorded"] for s in _statement(tmp_path / "index.json")["predicate"]["samples"]
    ]

    assert unobserved is None
    assert recorded["capture_mode"] == capsule["capture_mode"] == "cli-wrapper"
    assert datetime.fromisoformat(recorded["started_at"]) == datetime.fromisoformat(
        capsule["created_at"]
    )
    assert datetime.fromisoformat(recorded["finished_at"]) == datetime.fromisoformat(
        capsule["finished_at"]
    )
    # A native capture does not record its level, and the index does not guess one.
    assert recorded["capture_level"] == "not recorded"
    shown = _verify(pub).output
    assert f"started_at: {recorded['started_at']}" in shown
    assert "capture_level: not recorded" in shown


def _capsule_zip(tmp_path: Path, text: str) -> dict[str, str]:
    path = tmp_path / "capsule.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("run-capsule/capsule.yaml", text)
    with zipfile.ZipFile(path) as zf:
        return _recorded(zf, "run-capsule/capsule.yaml")


def test_a_field_is_repeated_only_as_a_time_or_a_short_name(tmp_path: Path) -> None:
    unusable = "recorded, but not usable"

    assert _capsule_zip(tmp_path, "run_id: r\n") == dict.fromkeys(
        ("started_at", "finished_at", "capture_mode", "capture_level"), "not recorded"
    )
    assert _capsule_zip(
        tmp_path,
        "created_at: 2026-12-01T10:00:00+00:00\nfinished_at: canary text\n"
        "capture_mode: canary free text\nmetadata: {capture_level: ingested-otlp}\n",
    ) == {
        "started_at": "2026-12-01T10:00:00+00:00", "finished_at": unusable,
        "capture_mode": unusable, "capture_level": "ingested-otlp",
    }  # fmt: skip
    assert set(_capsule_zip(tmp_path, "[not a capsule").values()) == {unusable}


@pytest.mark.parametrize("change", ["period", "level", "dropped"])
def test_a_resigned_index_that_misstates_a_run_is_reported(tmp_path: Path, change: str) -> None:
    key, pub = _key(tmp_path)
    bundle, run_id = _bundle(tmp_path, key, "a.zip")
    built = _index(tmp_path, key, [run_id], "--select", run_id, "--bundle", str(bundle))
    assert built.exit_code == 0, built.output
    statement = _statement(tmp_path / "index.json")
    (sample,) = statement["predicate"]["samples"]
    if change == "period":
        sample["recorded"]["started_at"] = "2020-01-01T00:00:00+00:00"
    elif change == "level":
        sample["recorded"]["capture_level"] = "full"
    else:
        # An index from before the field says nothing, and verifies as it did.
        del sample["recorded"]
    (tmp_path / "index.json").write_text(json.dumps(dsse_sign(statement, LocalSigner(key))))

    result = _verify(pub)

    assert result.exit_code == (0 if change == "dropped" else 1), result.output
    assert ("INVALID_SEAL" in result.output) is (change != "dropped")
    assert ("differs from what the signed capsule records" in result.output) is (
        change != "dropped"
    )


@pytest.mark.parametrize(
    "recorded", [{"started_at": "2020\nVALID  'run-b'\x1b[2J"}, "not a mapping"]
)
def test_fields_no_capsule_was_compared_with_are_not_shown(tmp_path: Path, recorded: Any) -> None:
    key, pub = _key(tmp_path)
    bundle, run_id = _bundle(tmp_path, key, "a.zip")
    built = _index(tmp_path, key, [run_id], "--select", run_id, "--bundle", str(bundle))
    assert built.exit_code == 0, built.output
    statement = _statement(tmp_path / "index.json")
    statement["predicate"]["samples"][0]["recorded"] = recorded
    (tmp_path / "index.json").write_text(json.dumps(dsse_sign(statement, LocalSigner(key))))
    bundle.unlink()

    result = _verify(pub)

    assert result.exit_code == 1 and isinstance(result.exception, SystemExit)
    assert "MISSING" in result.output and "NOT PASSED" in result.output
    assert "2020" not in result.output and "run-b" not in result.output


def test_the_index_holds_no_content_of_the_run(tmp_path: Path) -> None:
    key, _ = _key(tmp_path)
    run = CaptureOrchestrator(base_dir=tmp_path / "runs").run(
        command=[sys.executable, "-c", "print('canary-run-content')"]
    )
    run_id = yaml.safe_load((run.capsule_dir / "capsule.yaml").read_text())["run_id"]
    bundle = tmp_path / "a.zip"
    EvidenceBundleBuilder(run.capsule_dir, LocalSigner(key), bundle).build()
    result = _index(tmp_path, key, [run_id], "--select", run_id, "--bundle", str(bundle))
    assert result.exit_code == 0, result.output

    text = json.dumps(_statement(tmp_path / "index.json"))

    assert run_id in text
    assert "canary" not in text and str(tmp_path) not in text


def _resign(tmp_path: Path, key: Path, statement: dict[str, Any]) -> None:
    (tmp_path / "index.json").write_text(json.dumps(dsse_sign(statement, LocalSigner(key))))


@pytest.mark.parametrize("change", ["left out", "reordered"])
def test_a_resigned_seeded_index_that_changes_the_sample_list_is_reported(
    tmp_path: Path, change: str
) -> None:
    """The counts are made to agree, so only the seed can show the change."""
    key, pub = _key(tmp_path)
    runs = [f"run-{i}" for i in range(6)]
    result = _index(tmp_path, key, runs, "--size", "3", "--seed", "s1")
    assert result.exit_code == 0, result.output
    statement = _statement(tmp_path / "index.json")
    predicate = statement["predicate"]
    if change == "left out":
        del predicate["samples"][1]
        predicate["counts"].update(selected=2, omitted=4, without_bundle=2)
    else:
        predicate["samples"].reverse()
    _resign(tmp_path, key, statement)
    (tmp_path / "bundles").mkdir()

    result = _verify(pub)

    assert result.exit_code == 1
    assert "the sample is not what the seed and population give" in result.output


def test_building_the_index_opens_no_socket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key, _ = _key(tmp_path)
    bundle, run_id = _bundle(tmp_path, key, "a.zip")

    def _no_network(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("building the index opened a socket")

    monkeypatch.setattr(socket, "socket", _no_network)
    result = _index(tmp_path, key, [run_id], "--select", run_id, "--bundle", str(bundle))

    assert result.exit_code == 0, result.output


# ── the published schema of the signed statement ────────────────────────────

_REPO = Path(__file__).parents[2]
_SCHEMA = _REPO / "schemas" / "audit-sample-index.schema.json"
_FIXTURES = _REPO / "tests" / "fixtures" / "audit-sample-index"


def _schema_errors(statement: dict[str, Any]) -> list[str]:
    schema = json.loads(_SCHEMA.read_text())
    jsonschema.Draft202012Validator.check_schema(schema)
    validator = jsonschema.Draft202012Validator(
        schema, format_checker=jsonschema.FormatChecker()
    )
    return [error.message for error in validator.iter_errors(statement)]


@pytest.mark.parametrize("how", ["seeded", "manual with a bundle and controls"])
def test_what_the_command_writes_matches_the_schema(tmp_path: Path, how: str) -> None:
    key, _ = _key(tmp_path)
    bundle, run_id = _bundle(tmp_path, key, "a.zip")
    if how == "seeded":
        result = _index(tmp_path, key, [run_id, "run-b"], "--size", "2", "--seed", "s1")
    else:
        result = _index(
            tmp_path, key, [run_id, "run-b"], "--select", run_id, "--bundle", str(bundle),
            "--control", "E015.1", "--control-release", "2026-Q4",
        )  # fmt: skip
    assert result.exit_code == 0, result.output

    assert _schema_errors(_statement(tmp_path / "index.json")) == []


def test_the_golden_statement_matches_the_schema() -> None:
    assert _schema_errors(json.loads((_FIXTURES / "valid.json").read_text())) == []


@pytest.mark.parametrize(
    "name", sorted(p.name for p in _FIXTURES.glob("invalid-*.json"))
)
def test_a_golden_fault_is_refused_by_the_schema(name: str) -> None:
    assert _schema_errors(json.loads((_FIXTURES / name).read_text())) != []


def _trust(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pub: Path) -> None:
    trusted = tmp_path / "trusted.pem"
    trusted.write_bytes(pub.read_bytes())
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_TRUSTED_KEYS", str(trusted))


@pytest.mark.parametrize("listed", [False, True])
def test_the_index_records_whether_the_signer_was_trusted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, listed: bool
) -> None:
    key, pub = _key(tmp_path)
    bundle, run_id = _bundle(tmp_path, key, "a.zip")
    if listed:
        _trust(tmp_path, monkeypatch, pub)

    result = _index(
        tmp_path, key, [run_id, "run-b"],
        "--select", run_id, "--select", "run-b", "--bundle", str(bundle),
    )  # fmt: skip

    assert result.exit_code == 0, result.output
    assert ("nothing checked who signed" in result.output) is not listed
    statement = _statement(tmp_path / "index.json")
    held, unobserved = statement["predicate"]["samples"]
    assert held["signer_trust"] == ("anchored" if listed else "unanchored")
    assert "signer_trust" not in unobserved
    assert _schema_errors(statement) == []


def test_a_bundle_signed_outside_the_trust_list_is_not_indexed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key, _ = _key(tmp_path)
    _, other_pub = _key(tmp_path, "other")
    bundle, run_id = _bundle(tmp_path, key, "a.zip")
    _trust(tmp_path, monkeypatch, other_pub)

    result = _index(tmp_path, key, [run_id], "--select", run_id, "--bundle", str(bundle))

    assert result.exit_code == 1
    assert "not in the evidence trust list" in result.output
    assert not (tmp_path / "index.json").exists()


def test_a_sample_without_a_bundle_may_not_claim_signer_trust() -> None:
    statement = json.loads((_FIXTURES / "valid.json").read_text())
    for sample in statement["predicate"]["samples"]:
        if sample["bundle"] is None:
            sample["signer_trust"] = "anchored"
    assert any(s["bundle"] is None for s in statement["predicate"]["samples"])
    assert _schema_errors(statement) != []
