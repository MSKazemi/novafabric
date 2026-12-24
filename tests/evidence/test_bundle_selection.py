"""A bundle that holds some of the runs in scope says so, and cannot be made to stop.

``nova evidence export-selection`` writes ``selection.json`` into the bundle: every listed
run, split into held and left out. The members statement signs it. Every bundle here comes
from the real builder over real, synthetic captures.
"""

from __future__ import annotations

import hashlib
import json
import socket
import sys
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner, Result

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app
from novafabric.evidence.bundle import (
    MEMBERS_STATEMENT_FILES,
    CapsuleSetBundleBuilder,
    EvidenceBundleBuilder,
    _canonical_manifest_hash,
    sign_members_statement,
)
from novafabric.evidence.bundle_verify import BundleVerification, verify_bundle_archive
from novafabric.evidence.signing import LocalSigner, generate_keypair

runner = CliRunner()
#: What each synthetic run prints. It is evidence content, so no index may repeat it.
CANARY = "canary-matter-text"
BASIS = "stated by the exporter, not checked"


@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """Two runs of matter A and one of matter B, and the producer's and another key."""
    root = tmp_path_factory.mktemp("selection")
    mp = pytest.MonkeyPatch()
    mp.setenv("NOVAFABRIC_HOME", str(root / "home"))
    mp.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(root / "home" / "audit.jsonl"))
    for name in ("NOVAFABRIC_SEAL_CONFIG", "NOVAFABRIC_SEAL_DB_PATH", "NOVAFABRIC_CAPSULE_DIR"):
        mp.delenv(name, raising=False)
    try:
        capsules = [
            CaptureOrchestrator(base_dir=root / f"runs-{name}")
            .run(command=[sys.executable, "-c", f"print('{CANARY}-{name}')"])
            .capsule_dir
            for name in ("a1", "a2", "b1")
        ]
    finally:
        mp.undo()
    ids = [yaml.safe_load((c / "capsule.yaml").read_text())["run_id"] for c in capsules]
    key, pub = generate_keypair(root / "keys")
    other_key, other_pub = generate_keypair(root / "other-keys")
    return {
        "capsules": capsules, "ids": ids, "key": key, "pub": pub,
        "other_key": other_key, "other_pub": other_pub,
    }  # fmt: skip


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)


def _export(
    runs: dict[str, Any], population: list[str], held: int = 2, *extra: str
) -> Result:
    Path("runs.txt").write_text("\n".join(population) + "\n")
    return runner.invoke(app, [
        "evidence", "export-selection", *map(str, runs["capsules"][:held]),
        "--population", "runs.txt", "--key", str(runs["key"]), "--output", "handover.zip",
        *extra,
    ])  # fmt: skip


def _partial(runs: dict[str, Any], held: int = 2) -> Path:
    result = _export(runs, [*runs["ids"][:held], "run-left-1", "run-left-2"], held)
    assert result.exit_code == 0, result.output
    return Path("handover.zip")


def _nova_verify(bundle: Path, pub: Path, *extra: str) -> Result:
    return runner.invoke(app, ["verify", str(bundle), "--public-key", str(pub), *extra])


def _outcome(bundle: Path, pub: Path) -> BundleVerification:
    with zipfile.ZipFile(bundle) as zf:
        return verify_bundle_archive(zf, trusted_public_pems=[pub.read_bytes()])


def _members(bundle: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(bundle) as zf:
        return {n: zf.read(n) for n in zf.namelist()}


Edit = Callable[[dict[str, Any]], None]


def _rewrite(bundle: Path, edit: Edit | None, signer: LocalSigner | None) -> Path:
    """The bundle with ``selection.json`` edited (``None`` removes it) and every unsigned
    digest repaired; with *signer*, the members statement signed again over the result."""
    files = _members(bundle)
    manifest = json.loads(files.pop("manifest.json"))
    if edit is None:
        del files["selection.json"]
        manifest["artifacts"] = [
            a for a in manifest["artifacts"] if a["path"] != "selection.json"
        ]
    else:
        declared = json.loads(files["selection.json"])
        edit(declared)
        files["selection.json"] = json.dumps(declared).encode()
    digests = {n: "sha256:" + hashlib.sha256(d).hexdigest() for n, d in files.items()}
    for artifact in manifest["artifacts"]:
        artifact["sha256"] = digests[artifact["path"]]
        artifact["size_bytes"] = len(files[artifact["path"]])
    manifest["manifest_hash"] = _canonical_manifest_hash(manifest)
    if signer is not None:
        covered = {n: d for n, d in digests.items() if n not in MEMBERS_STATEMENT_FILES}
        files.update(sign_members_statement(manifest, covered, signer))
    out = bundle.with_name("rewritten.zip")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        for name, data in files.items():
            zf.writestr(name, data)
    return out


@pytest.mark.parametrize("held", [1, 2])
def test_a_partial_bundle_says_so_offline_under_the_pinned_key(
    runs: dict[str, Any], held: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = _partial(runs, held)

    def _no_network(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("verification opened a socket")

    monkeypatch.setattr(socket, "socket", _no_network)
    text = _nova_verify(bundle, runs["pub"])
    report = json.loads(_nova_verify(bundle, runs["pub"], "--json").output)

    assert text.exit_code == 0, text.output
    flat = " ".join(text.output.split())
    said = f"PARTIAL hand-over: this bundle holds {held} of the {held + 2} runs"
    assert said in flat
    assert "left out: run-left-1" in flat and "left out: run-left-2" in flat
    assert "PASSED — PARTIAL hand-over" in flat
    assert report["valid"] is True
    assert report["selection"] == {
        "partial": True, "listed": held + 2, "held": held, "left_out": 2,
        "left_out_run_ids": ["run-left-1", "run-left-2"],
        "export_statement": {"exported_by": None, "authority": None, "basis": BASIS},
    }  # fmt: skip
    assert f"exported by: not stated; authority: not stated ({BASIS})" in flat
    assert said in report["scope_note"]
    # A reader without this verifier is told first.
    assert _members(bundle)["README.md"].decode().startswith(said)


def test_a_bundle_of_every_listed_run_is_not_called_partial(runs: dict[str, Any]) -> None:
    result = _export(runs, runs["ids"][:2])
    assert result.exit_code == 0, result.output

    text = " ".join(_nova_verify(Path("handover.zip"), runs["pub"]).output.split())

    assert "PARTIAL" not in text
    assert "holds all 2 runs its producer listed; it does not show that the list is every" in text


def _hide_one(d: dict[str, Any]) -> None:
    d["left_out_run_ids"].pop()
    d["counts"].update(left_out=1, listed=3)


def _reorder(d: dict[str, Any]) -> None:
    d["left_out_run_ids"].reverse()


@pytest.mark.parametrize("edit", [None, _hide_one, _reorder], ids=["removed", "hidden", "reordered"])
def test_an_edited_declaration_fails_whoever_repairs_the_digests(
    runs: dict[str, Any], edit: Edit | None
) -> None:
    bundle = _partial(runs)

    unsigned = _rewrite(bundle, edit, None)
    assert not _outcome(unsigned, runs["pub"]).ok
    assert _outcome(unsigned, runs["pub"]).selection is None

    # Signed again by somebody else: only the pinned key tells.
    resigned = _rewrite(bundle, edit, LocalSigner(runs["other_key"]))
    outcome = _outcome(resigned, runs["pub"])
    assert not outcome.ok
    assert outcome.signer_trust == "untrusted"
    assert _nova_verify(resigned, runs["pub"]).exit_code == 1


def _omit_held(d: dict[str, Any]) -> None:
    d["held_run_ids"].pop()
    d["counts"].update(held=1, listed=3)


def _repeat(d: dict[str, Any]) -> None:
    d["left_out_run_ids"].append("run-left-1")
    d["counts"].update(left_out=3, listed=5)


def _miscount(d: dict[str, Any]) -> None:
    d["counts"]["left_out"] = 0


def _another_run(d: dict[str, Any]) -> None:
    d["held_run_ids"][0] = "run-of-another-tenant"


def _new_field(d: dict[str, Any]) -> None:
    d["also_left_out"] = ["run-x"]


def _claims_a_check(d: dict[str, Any]) -> None:
    d["export_statement"]["basis"] = "checked by NovaFabric"


def _no_statement(d: dict[str, Any]) -> None:
    del d["export_statement"]


def _bool_count(d: dict[str, Any]) -> None:
    d["left_out_run_ids"] = ["run-left-1"]
    d["counts"].update(left_out=True, listed=3)


@pytest.mark.parametrize(
    ("edit", "why"),
    [
        (_omit_held, "are not the runs the bundle signs"),
        (_another_run, "are not the runs the bundle signs"),
        (_repeat, "lists a run twice"),
        (_miscount, "do not match its lists"),
        (_new_field, "not a declaration this version reads"),
        (_bool_count, "not a declaration this version reads"),
        (_claims_a_check, "not a declaration this version reads"),
        (_no_statement, "not a declaration this version reads"),
    ],
)
def test_a_declaration_its_own_signer_made_inconsistent_fails(
    runs: dict[str, Any], edit: Edit, why: str
) -> None:
    bundle = _rewrite(_partial(runs), edit, LocalSigner(runs["key"]))

    outcome = _outcome(bundle, runs["pub"])

    assert outcome.signer_trust == "anchored"
    assert not outcome.ok
    assert outcome.selection is None and outcome.scope_note is None
    assert any(why in p for p in outcome.problems()), outcome.problems()


@pytest.mark.parametrize(
    ("population", "why"),
    [
        (lambda ids: [ids[0], "run-x"], "not in the list of runs in scope"),
        (lambda ids: [*ids[:2], ids[0]], "twice"),
        (lambda ids: [*ids[:2], "../x"], "not a run ID"),
        (lambda ids: [], "empty"),
    ],
    ids=["outside-the-scope", "repeated", "no-run-id", "empty"],
)
def test_a_wrong_scope_is_refused_and_nothing_is_written(
    runs: dict[str, Any], population: Callable[[list[str]], list[str]], why: str
) -> None:
    result = _export(runs, population(runs["ids"]))

    assert result.exit_code == 1, result.output
    assert why in " ".join(result.output.split())
    assert not Path("handover.zip").exists()


def test_the_exporters_own_words_are_signed_and_shown_as_unchecked(
    runs: dict[str, Any],
) -> None:
    said = ("--exported-by", "[bold]A. Tester[/bold]", "--authority", "review request 12")
    result = _export(runs, [*runs["ids"][:2], "run-left-1"], 2, *said)
    assert result.exit_code == 0, result.output

    text = " ".join(_nova_verify(Path("handover.zip"), runs["pub"]).output.split())
    report = json.loads(_nova_verify(Path("handover.zip"), runs["pub"], "--json").output)

    # The markup is shown, not obeyed.
    assert (
        f"exported by: [bold]A. Tester[/bold]; authority: review request 12 ({BASIS})" in text
    )
    assert report["selection"]["export_statement"] == {
        "exported_by": "[bold]A. Tester[/bold]", "authority": "review request 12", "basis": BASIS,
    }  # fmt: skip
    # The API's one-line note carries counts only, never somebody's text.
    assert "Tester" not in report["scope_note"]

    def _other_authority(d: dict[str, Any]) -> None:
        d["export_statement"]["authority"] = "court order"

    assert not _outcome(_rewrite(Path("handover.zip"), _other_authority, None), runs["pub"]).ok


@pytest.mark.parametrize("option", ["--exported-by", "--authority"])
@pytest.mark.parametrize(
    ("text", "why"),
    [
        (" ", "one printable line"),
        ("two\nlines", "one printable line"),
        ("hidden \u202e order", "one printable line"),
        ("x" * 201, "one printable line"),
        # Built from two pieces, so that no scanner takes this file for a leak.
        ("key AKIA" + "IOSFODNN7EXAMPLQ", "looks like it holds a secret"),
    ],
    ids=["blank", "two-lines", "bidi", "long", "secret"],
)
def test_an_unusable_export_statement_is_refused_and_nothing_is_written(
    runs: dict[str, Any], option: str, text: str, why: str
) -> None:
    result = _export(runs, runs["ids"][:2], 2, option, text)

    assert result.exit_code == 1, result.output
    assert why in " ".join(result.output.split())
    assert "AKIA" not in result.output
    assert not Path("handover.zip").exists()


def test_a_hand_over_of_one_matter_holds_nothing_of_another(runs: dict[str, Any]) -> None:
    """Matter B's run exists beside matter A's and is in no list: no byte names it."""
    files = _members(_partial(runs))

    other_run = runs["ids"][2].encode()
    assert [n for n, d in files.items() if other_run in d or f"{CANARY}-b1".encode() in d] == []
    # The declaration and the page a reader opens hold IDs and counts, no evidence content.
    assert CANARY.encode() not in files["selection.json"] + files["README.md"]
    assert set(json.loads(files["selection.json"])) == {
        "kind", "counts", "held_run_ids", "left_out_run_ids", "export_statement",
        "does_not_prove",
    }  # fmt: skip


def test_a_bundle_without_a_declaration_is_as_before(
    runs: dict[str, Any], tmp_path: Path
) -> None:
    signer = LocalSigner(runs["key"])
    capsules = runs["capsules"][:2]
    single = EvidenceBundleBuilder(capsules[0], signer, tmp_path / "single.zip").build()
    whole = CapsuleSetBundleBuilder(capsules, signer, tmp_path / "set.zip").build()
    curated = CapsuleSetBundleBuilder(
        capsules, signer, tmp_path / "curated.zip", curation={"items": []}
    ).build()

    for bundle in (single, whole):
        report = json.loads(_nova_verify(bundle, runs["pub"], "--json").output)
        assert report["valid"] is True
        assert "selection" not in report and "scope_note" not in report
        assert "selection.json" not in _members(bundle)
        assert "PARTIAL" not in _nova_verify(bundle, runs["pub"]).output
    outcome = _outcome(curated, runs["pub"])
    assert outcome.ok and outcome.selection is None
    assert outcome.scope_note is not None and "does not say that it holds every" in (
        outcome.scope_note
    )


def test_an_unsigned_declaration_is_never_reported(
    runs: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A builder that signs no members statement leaves the file as anybody's text."""
    monkeypatch.setattr(EvidenceBundleBuilder, "_SIGN_MEMBERS", False)
    bundle = CapsuleSetBundleBuilder(
        runs["capsules"][:2], LocalSigner(runs["key"]), tmp_path / "legacy.zip",
        population=[*runs["ids"][:2], "run-left"],
    ).build()  # fmt: skip

    outcome = _outcome(bundle, runs["pub"])

    assert not outcome.ok and outcome.selection is None
    assert any("not covered by a verified signature" in p for p in outcome.problems())
