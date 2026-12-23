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


def _init_home(home: Path) -> None:
    result = CliRunner().invoke(app, ["seal", "init", "--home", str(home)])
    assert result.exit_code == 0, result.output


@pytest.fixture(scope="module")
def kit(tmp_path_factory: pytest.TempPathFactory) -> cases.Kit:
    return cases.Kit(tmp_path_factory.mktemp("kit"), _init_home)


@pytest.fixture(scope="module")
def intact_bundle(kit: cases.Kit) -> Path:
    case = cases.build(kit, "P01", ["integrity"], kit.root / "bundle-source")
    bundle = kit.root / "intact.zip"
    result = CliRunner().invoke(
        app,
        ["export-evidence", str(case / "capsule"), "--key", str(kit.key("bundle-signer")),
         "-o", str(bundle)],
    )
    assert result.exit_code == 0, result.output
    return bundle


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
    if "assure_strict_exit" in product:
        strict = CliRunner().invoke(app, ["assure", capsule, "--strict"])
        assert strict.exit_code == product["assure_strict_exit"], strict.output
    # Last: it changes the signing profile the commands above ran with.
    if "assure_pinned_exit" in product:
        _assure_with_the_reviewers_ca(kit, capsule, product["assure_pinned_exit"], monkeypatch,
                                      tmp_path)


def _assure_with_the_reviewers_ca(
    kit: cases.Kit, capsule: str, expected: int, monkeypatch: pytest.MonkeyPatch, work: Path
) -> None:
    """``nova assure`` takes no anchor option: it reads ``ca_bundle`` from the profile."""
    profile = yaml.safe_load((kit.signer / "novaseal.yaml").read_text())
    profile["ca_bundle"] = str(kit.signer / "keys" / "novaseal" / "ca.crt.pem")
    pinned = work / "pinned-novaseal.yaml"
    pinned.write_text(yaml.safe_dump(profile))
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(pinned))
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
    for key, sentence in (
        ("assure_strict_exit", "Of these, `nova assure --strict` refuses:"),
        ("assure_pinned_exit", "Of these, a `ca_bundle` in `novaseal.yaml` makes it refuse:"),
    ):
        refused = [i for i in exit_zero if CAPSULE_CASES[i].get("product", {}).get(key) == 1]
        assert f"{sentence} {', '.join(refused)}." in readme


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
