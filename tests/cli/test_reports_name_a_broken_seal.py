"""A report that does not verify the seal itself still says when the seal does not verify.

It is written and its exit code stays: it is an account of what the capsule holds. The
commands whose exit code is a verdict do not pass such a capsule.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from _sealed_capsule import seal_home, sealed_capsule, unusable_seal
from typer.testing import CliRunner, Result

from novafabric.cli.main import app
from novafabric.eval.dataset_provenance import FACET_DIRNAME

#: command -> exit code when the signed manifest cannot be read
REPORTS: dict[str, int] = {
    "cost estimate {cap}": 1,
    "graph agent {cap}": 1,
    "lineage import {cap}": 1,
    "lineage import {store}": 1,
    "lineage emit-openlineage {cap}": 1,
    "pii status {cap}": 1,
    "energy report {cap}": 2,
    "energy attest {cap} -o {out}": 2,
    "eval inter-rater --capsule {cap}": 2,
    "kg detect {cap}": 2,
    "kg ingest {cap} --path {out}": 2,
    "media list {cap}": 2,
    "memory lineage {cap}": 2,
    "memory trace {cap} --key k": 2,
    "provenance bind --capsule {cap}": 2,
    "provenance show --capsule {cap}": 2,
    "provenance show --capsule {cap} --json": 2,
    "provenance verify --capsule {cap}": 2,
    "provenance output --capsule {cap}": 2,
    "provenance watermark show --capsule {cap}": 2,
    "comment list --subject {cap}": 2,
    "comment list --subject sha256:00 --capsule {cap} --json": 2,
    "eval offline --capsule {cap} --check coverage --declared-tools a": 2,
    "eval offline --capsule {cap} --check coverage --declared-tools a --json": 2,
}
EVERY = pytest.mark.parametrize("command", REPORTS)
FACET = FACET_DIRNAME.as_posix() + "/mmlu.json"


@pytest.fixture
def capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    seal_home(tmp_path / "home", monkeypatch)
    facet = {"name": "mmlu", "version": "1", "dataset_hash": "sha256:" + "a" * 64,
             "split_hash": "sha256:" + "b" * 64, "status": "current"}  # fmt: skip
    extra = {"lineage.jsonl": "", FACET: json.dumps(facet)}
    return sealed_capsule(tmp_path / "runs" / "cap", extra)


def _run(command: str, capsule: Path) -> Result:
    if command.startswith("kg ingest"):
        pytest.importorskip("kuzu")
    out = capsule.parent.parent / "out"
    args = [a.format(cap=capsule, store=capsule.parent, out=out) for a in command.split()]
    return CliRunner().invoke(app, args)


def _edit(capsule: Path) -> None:
    (capsule / "outputs" / "stdout.txt").write_text("edited after sealing\n")


def _said(result: Result) -> str:
    return " ".join(result.stderr.split())


@EVERY
def test_a_capsule_edited_after_sealing_is_said_once(capsule: Path, command: str) -> None:
    before = _run(command, capsule)
    assert before.exit_code == 0, before.output
    assert "does not verify" not in before.output
    shutil.rmtree(capsule.parent.parent / "out", ignore_errors=True)

    _edit(capsule)
    result = _run(command, capsule)

    assert result.exit_code == 0, result.output
    assert _said(result).count("does not verify (reason: evidence_modified)") == 1
    assert "nova verify" in _said(result)
    assert "does not verify" not in result.stdout


@EVERY
@pytest.mark.parametrize("how", ["envelope-no-access", "damaged"])
def test_a_signed_manifest_that_cannot_be_read_is_refused(
    capsule: Path, command: str, how: str
) -> None:
    if how == "damaged":
        (capsule / ".seal" / "manifest.dsse").write_text("not an envelope")
        result = _run(command, capsule)
    else:
        with unusable_seal(capsule, how):
            result = _run(command, capsule)
    assert result.exit_code == REPORTS[command], result.output
    assert "seal cannot be read" in _said(result) and "nova verify" in _said(result)


def test_a_seal_that_was_deleted_is_said(capsule: Path) -> None:
    shutil.rmtree(capsule / ".seal")  # this host's log still knows the capsule was sealed
    result = _run("cost estimate {cap}", capsule)
    assert result.exit_code == 0, result.output
    assert ".seal/ is gone and no unseal record explains it" in _said(result)


def test_a_capsule_that_was_never_sealed_is_not_a_finding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "no-log"))
    cap = tmp_path / "runs" / "plain"
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text("run_id: plain\n")
    result = _run("cost estimate {cap}", cap)
    assert (result.exit_code, result.stderr) == (0, "")


def test_a_bulk_ingest_names_the_edited_capsule_only(capsule: Path) -> None:
    pytest.importorskip("kuzu")
    shutil.copytree(capsule, capsule.parent / "sound")
    _edit(capsule)
    out = capsule.parent.parent / "out"
    result = CliRunner().invoke(
        app,
        ["kg", "ingest", "--all", "--capsule-dir", str(capsule.parent), "--path", str(out)],
    )
    assert result.exit_code == 0, result.output
    assert _said(result).count("does not verify") == 1
    assert "the seal of cap " in _said(result)


@pytest.mark.parametrize(
    ("command", "code"),
    [
        ("energy verify {cap}", 3),
        ("eval contamination-check {cap} --json", 4),
        ("provenance verify --capsule {cap} --strict", 1),
        ("provenance verify --capsule {cap} --strict --json", 1),
    ],
)
def test_a_command_whose_exit_code_is_a_verdict_does_not_pass_it(
    capsule: Path, command: str, code: int
) -> None:
    assert _run(command, capsule).exit_code == 0
    _edit(capsule)
    result = _run(command, capsule)
    assert result.exit_code == code, result.output
    assert "does not verify" in _said(result)
    if "--json" in command:
        json.loads(result.stdout)  # still one document


def test_a_strict_check_of_bound_media_does_not_pass_it(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.trust.provenance import c2pa_bind

    # A facet whose bindings are all established: only the seal is left to fail the check.
    facet = SimpleNamespace(entries=[])
    monkeypatch.setattr(c2pa_bind, "facet_from_capsule", lambda _manifest: facet)
    monkeypatch.setattr(c2pa_bind, "recheck_facet", lambda *_args, **_kw: (facet, []))
    strict = "provenance verify --strict --capsule {cap}"
    assert _run(strict, capsule).exit_code == 0
    _edit(capsule)
    for extra in ("", " --json"):
        result = _run("provenance verify --capsule {cap}" + extra, capsule)
        assert result.exit_code == 0, result.output
        assert _said(result).count("does not verify") == 1
        assert _run(strict + extra, capsule).exit_code == 1


def test_a_comment_thread_names_it_too(capsule: Path) -> None:
    command = "comment thread cmt_none --subject {cap}"
    assert "does not verify" not in _run(command, capsule).stderr
    _edit(capsule)
    assert _said(_run(command, capsule)).count("does not verify") == 1
    with unusable_seal(capsule, "file"):
        result = _run(command, capsule)
    assert result.exit_code == 2 and "seal cannot be read" in _said(result)


@pytest.mark.parametrize("kind", ["file", "envelope-no-access"])
def test_a_clean_dataset_does_not_pass_over_a_seal_that_cannot_be_read(
    capsule: Path, kind: str
) -> None:
    with unusable_seal(capsule, kind):
        result = _run("eval contamination-check {cap}", capsule)
    assert result.exit_code == 2, result.output
    assert "seal cannot be read" in _said(result)


def test_a_contaminated_dataset_stays_flagged_over_a_broken_seal(capsule: Path) -> None:
    path = capsule / FACET
    path.write_text(json.dumps(json.loads(path.read_text()) | {"status": "contaminated"}))
    result = _run("eval contamination-check {cap}", capsule)
    assert result.exit_code == 4, result.output
    assert "does not verify" in _said(result)


@pytest.mark.parametrize("edited", [False, True], ids=["intact", "edited"])
@pytest.mark.parametrize(
    ("command", "code"),
    [
        ("energy verify {cap}", 3),
        ("eval contamination-check {cap}", 4),
        ("provenance verify --capsule {cap} --strict", 1),
        ("evidence completeness {cap}", 0),
        ("cost estimate {cap}", 0),
    ],
)
def test_a_seal_config_that_cannot_be_used_does_not_blame_the_capsule(
    capsule: Path, command: str, code: int, edited: bool
) -> None:
    config = capsule.parent.parent / "home" / "novaseal.yaml"
    config.write_text(config.read_text().replace("merkle_db:", "merkel_db:"))
    if edited:
        _edit(capsule)
    result = _run(command, capsule)
    assert result.exit_code == code, result.output
    said = _said(result)
    assert said.count("the seal of cap could not be checked") == 1
    assert "unknown key" in said and "merkel_db" in said and "nova verify" in said
    # Only the evidence reports compare the files with the seal's digests themselves.
    differ = edited and command.startswith("evidence")
    assert ("Files differ from the digests it lists." in said) is differ
    assert ("may have been changed" in result.output) is differ
    assert ("Whether the capsule was changed is not known." in said) is not differ
    assert "does not verify" not in result.output


def test_a_check_that_stops_with_an_error_is_not_a_pass(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.trust.novaseal import capsule_verify

    def _stop(*_args: object, **_kw: object) -> None:
        raise RuntimeError("private detail")

    monkeypatch.setattr(capsule_verify, "verify_capsule", _stop)
    result = _run("energy verify {cap}", capsule)
    assert result.exit_code == 3, result.output
    assert "could not be checked (reason: verification_error)" in _said(result)
    assert "configuration" not in result.stderr and "private detail" not in result.output
