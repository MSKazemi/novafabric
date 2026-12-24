"""Every preregistered case: the independent verdict, then the product beside it.

``expected.json`` was committed before the product ran on this corpus. The verifier
runs in a separate interpreter that never imports NovaFabric; ``nova verify`` and
``nova assure`` are compared as a second implementation, not as the oracle.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from assurance_challenge import cases
from novafabric.cli.main import app

HERE = Path(__file__).parent
EXPECTED = json.loads((HERE / "expected.json").read_text())
CAPSULE_CASES = {c["id"]: c for c in EXPECTED["capsule_cases"]}
BUNDLE_CASES = {c["id"]: c for c in EXPECTED["bundle_cases"]}


def _independent(case: Path) -> dict[str, str]:
    done = subprocess.run(
        [sys.executable, "-I", str(HERE / "verifier.py"), str(case)],
        capture_output=True,
        text=True,
        check=True,
    )
    verdict = json.loads(done.stdout)
    assert isinstance(verdict, dict)
    return verdict


@pytest.mark.parametrize("cid", list(CAPSULE_CASES))
def test_capsule_case(
    cid: str, kit: cases.Kit, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec: dict[str, Any] = CAPSULE_CASES[cid]
    case = cases.build(kit, cid, spec["claim_scope"], tmp_path / cid)
    assert _independent(case) == spec["expected"]

    product = spec.get("product")
    if product is None:
        return
    # The shared signer home's NovaSeal log holds the seal of every case that ran before
    # (they all use one run id). A capsule that was never sealed must be judged where its
    # run was never sealed, or it reads as a seal removed without a record.
    home = tmp_path / "home-that-never-sealed-it" if cid == "U01" else kit.signer
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    capsule = str(case / "capsule")
    verify = CliRunner().invoke(app, ["verify", capsule])
    assert verify.exit_code == product["verify_exit"], verify.output
    assure = CliRunner().invoke(app, ["assure", capsule, "--format", "json"])
    assert assure.exit_code == product["assure_exit"], assure.output
    report = json.loads(assure.stdout)
    assert report["integrity"] == product["assure_integrity"]
    for key in ("signer_trust", "completeness"):
        if f"assure_{key}" in product:
            assert report[key] == product[f"assure_{key}"]
    if "verify_completeness" in product:
        data = json.loads(CliRunner().invoke(app, ["verify", "--json", capsule]).stdout)
        assert data["completeness"] == product["verify_completeness"]
    if "verify_pinned_exit" in product:
        anchor = str(kit.signer / "keys" / "novaseal" / "ca.crt.pem")
        pinned = CliRunner().invoke(app, ["verify", "--ca-bundle", anchor, capsule])
        assert pinned.exit_code == product["verify_pinned_exit"], pinned.output
    statuses = {r["check_id"]: r["status"] for r in report["results"]}
    wanted = product.get("assure_checks", {})
    assert {k: statuses[k] for k in wanted} == wanted
    if "assure_strict_unpinned_exit" in product:
        code, refusals = _strict(capsule)
        assert (code, refusals) == (
            product["assure_strict_unpinned_exit"], ["identity-self-asserted"]
        )
    # From here on the signing profile is the reviewer's, when the case gives them a pin.
    if (case / "pin.txt").is_file():
        _configure_the_reviewers_ca(kit, monkeypatch, tmp_path)
    if "assure_pinned_exit" in product:
        _assure_with_the_reviewers_ca(capsule, product["assure_pinned_exit"])
    if "assure_strict_exit" in product:
        assert _strict(capsule) == (
            product["assure_strict_exit"], product["assure_strict_refusals"]
        )


def _strict(capsule: str) -> tuple[int, list[str]]:
    """Exit code and refusal codes of ``--strict``; the text report must give each reason."""
    done = CliRunner().invoke(app, ["assure", capsule, "--strict", "--format", "json"])
    refusals = json.loads(done.stdout)["strict_refusals"]
    text = CliRunner().invoke(app, ["assure", capsule, "--strict"])
    assert text.exit_code == done.exit_code, text.output
    for refusal in refusals:
        assert f"{refusal['code']}: {refusal['reason']}" in text.output
    return done.exit_code, [r["code"] for r in refusals]


def _configure_the_reviewers_ca(
    kit: cases.Kit, monkeypatch: pytest.MonkeyPatch, work: Path
) -> None:
    """``nova assure`` takes no anchor option: it reads ``ca_bundle`` from the profile."""
    profile = yaml.safe_load((kit.signer / "novaseal.yaml").read_text())
    profile["ca_bundle"] = str(kit.signer / "keys" / "novaseal" / "ca.crt.pem")
    pinned = work / "pinned-novaseal.yaml"
    pinned.write_text(yaml.safe_dump(profile))
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(pinned))


def _assure_with_the_reviewers_ca(capsule: str, expected: int) -> None:
    done = CliRunner().invoke(app, ["assure", capsule, "--format", "json"])
    assert done.exit_code == expected, done.output
    lines = json.loads(done.stdout)["integrity_detail"]
    assert any("signer certificate chain" in line for line in lines) is bool(expected), lines


@pytest.mark.parametrize("cid", list(BUNDLE_CASES))
def test_bundle_case(cid: str, kit: cases.Kit, intact_bundle: Path, tmp_path: Path) -> None:
    spec: dict[str, Any] = BUNDLE_CASES[cid]
    case = cases.build_bundle(kit, cid, spec["claim_scope"], tmp_path / cid, intact_bundle)
    assert _independent(case) == spec["expected"]
    verify = CliRunner().invoke(app, ["verify", str(case / "bundle.zip")])
    assert verify.exit_code == spec["product"]["verify_exit"], verify.output


def _linked_manifest_copy(capsule: Path) -> None:
    written = yaml.safe_load((capsule / "capsule.yaml").read_text())
    outside = capsule.parent / "copy.json"
    outside.write_text(json.dumps(written))
    os.symlink(outside, capsule / "capsule.json")


@pytest.mark.parametrize(
    "plant",
    [_linked_manifest_copy, lambda capsule: os.mkfifo(capsule / "pipe")],
    ids=["link", "fifo"],
)
def test_a_planted_link_or_special_file_is_invalid(
    plant: Callable[[Path], None], kit: cases.Kit, tmp_path: Path
) -> None:
    case = cases.build(kit, "P01", ["integrity"], tmp_path / "planted")
    plant(case / "capsule")
    verdict = _independent(case)
    assert (verdict["integrity"], verdict["disposition"]) == ("INVALID", "REJECT")


def test_every_registered_case_is_still_here() -> None:
    """An emptied or shortened list would otherwise pass by running nothing."""
    assert (len(CAPSULE_CASES), len(BUNDLE_CASES)) == (38, 8)


def test_the_readme_names_what_the_product_does_not_cover() -> None:
    """The kit's zero false acceptance is the verifier's, not ``nova assure``'s."""
    readme = (HERE / "README.md").read_text()
    never_run = [i for i, c in CAPSULE_CASES.items() if "product" not in c]
    exit_zero = [
        i
        for i, c in CAPSULE_CASES.items()
        if c["expected"]["disposition"] != "ACCEPT" and c.get("product", {}).get("assure_exit") == 0
    ]
    assert f"`nova assure` is not run on: {', '.join(never_run)}." in readme
    assert f"`nova assure` exits 0 on these unaccepted cases: {', '.join(exit_zero)}." in readme
    # Every one of them is run under --strict, so none is left out of either list.
    assert all("assure_strict_exit" in CAPSULE_CASES[i]["product"] for i in exit_zero)
    for key, code, sentence in (
        ("assure_strict_exit", 1, "Of these, `nova assure --strict` refuses:"),
        ("assure_strict_exit", 0, "Of these, `nova assure --strict` still exits 0 on:"),
        ("assure_pinned_exit", 1, "Of these, a `ca_bundle` in `novaseal.yaml` makes it refuse:"),
    ):
        listed = [i for i in exit_zero if CAPSULE_CASES[i]["product"].get(key) == code]
        assert f"{sentence} {', '.join(listed)}." in readme
    for cid in exit_zero:
        product = CAPSULE_CASES[cid]["product"]
        strict = "refused" if product["assure_strict_exit"] else "exit 0"
        assert f"| {cid} | exit 0 | {strict} |" in readme


#: The accepted P01 capsule and these hold the same evidence and the same manifest. Only
#: what the reviewer holds outside the capsule, or asks of it, differs.
SAME_CAPSULE_AS_P01 = ("P02", "C03", "C04", "O04", "R04")


def test_cases_no_verdict_on_the_capsule_alone_can_tell_from_the_accepted_one(
    kit: cases.Kit, tmp_path: Path
) -> None:
    """Refusing one of these for what it contains would refuse the honest capsule too."""

    def evidence(cid: str) -> dict[str, bytes]:
        capsule = cases.build(kit, cid, ["integrity"], tmp_path / cid) / "capsule"
        return {
            path.relative_to(capsule).as_posix(): path.read_bytes()
            for path in capsule.rglob("*")
            if path.is_file() and ".seal" not in path.relative_to(capsule).parts
        }

    accepted = evidence("P01")
    assert "capsule.yaml" in accepted
    for cid in SAME_CAPSULE_AS_P01:
        assert evidence(cid) == accepted, cid
    assert evidence("C01") != accepted  # the comparison can fail


def test_no_case_that_must_not_pass_expects_acceptance() -> None:
    """The preregistration itself never accepts a case with an unproven claimed axis."""
    positive = {"VALID", "PINNED", "COMPLETE", "NO_FINDING", "EQUIVALENT"}
    for spec in [*CAPSULE_CASES.values(), *BUNDLE_CASES.values()]:
        if spec["expected"]["disposition"] == "ACCEPT":
            assert all(spec["expected"][axis] in positive for axis in spec["claim_scope"])


def test_the_verifier_does_not_import_the_product() -> None:
    tree = ast.parse((HERE / "verifier.py").read_text())
    imported = {
        name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for name in (
            [node.module or ""] if isinstance(node, ast.ImportFrom) else [a.name for a in node.names]
        )
    }
    assert "novafabric" not in imported and "assurance_challenge" not in imported
