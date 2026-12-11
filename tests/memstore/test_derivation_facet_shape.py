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

"""A ``memstore_mutation`` facet that is present but not a mapping is defective.

Before the fix, ``facet_from_capsule`` and ``access_block_from_capsule`` both
read a non-mapping facet as *no facet*, so a capsule whose facet had been
replaced by a string, list or number contributed nothing and raised no finding:
``nova memstore access ledger`` printed "No access rows recorded" and exited 0.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.memstore import collect_store_evidence

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE = REPO_ROOT / "tests" / "fixtures" / "memstore" / "valid-cross-run-derivation.json"
STORE = "org-kb/support-playbooks"

runner = CliRunner()


@pytest.fixture
def capsules() -> list[dict[str, Any]]:
    doc = json.loads(FIXTURE.read_text())
    return copy.deepcopy(doc["capsules"])


def test_a_well_formed_capsule_set_is_not_defective(capsules: list[dict[str, Any]]) -> None:
    evidence = collect_store_evidence(capsules, STORE)
    assert evidence.defective is False, evidence.findings
    assert evidence.mutations and evidence.accesses


@pytest.mark.parametrize("replacement", ["tampered", ["a", "b"], 7, True])
def test_a_non_mapping_facet_is_defective_not_absent(
    capsules: list[dict[str, Any]], replacement: object
) -> None:
    intact = collect_store_evidence(capsules, STORE)
    capsules[1]["facets"]["memstore_mutation"] = replacement
    evidence = collect_store_evidence(capsules, STORE)
    assert evidence.defective is True
    label = capsules[1]["run_id"]
    assert any(
        f.startswith(f"{label}: malformed memstore_mutation facet") for f in evidence.findings
    ), evidence.findings
    # The broken capsule contributes nothing; the others still do.
    assert evidence.accesses
    assert all(a.run != label for a in evidence.accesses)
    assert len(evidence.accesses) < len(intact.accesses)


def test_the_finding_names_the_type_not_the_value(capsules: list[dict[str, Any]]) -> None:
    capsules[0]["facets"]["memstore_mutation"] = "entry text that must not be echoed"
    evidence = collect_store_evidence(capsules, STORE)
    assert evidence.defective is True
    assert any("a str, not a mapping" in f for f in evidence.findings)
    assert not any("must not be echoed" in f for f in evidence.findings)


def test_a_null_facet_is_still_absent(capsules: list[dict[str, Any]]) -> None:
    # I-3: absent is "not recorded", never "tampered". YAML ``memstore_mutation:``
    # with no value loads as None and must stay absent.
    capsules[0]["facets"]["memstore_mutation"] = None
    evidence = collect_store_evidence(capsules, STORE)
    assert not any("malformed memstore_mutation facet" in f for f in evidence.findings)


def test_a_capsule_without_facets_is_still_absent(capsules: list[dict[str, Any]]) -> None:
    capsules.append({"run_id": "run_plain"})
    evidence = collect_store_evidence(capsules, STORE)
    assert evidence.defective is False, evidence.findings


def test_a_malformed_facet_flags_any_store_query(capsules: list[dict[str, Any]]) -> None:
    # A non-mapping facet cannot say which store it described, so it is
    # reported whichever --store is asked about, like a malformed mapping facet.
    capsules[0]["facets"]["memstore_mutation"] = "tampered"
    evidence = collect_store_evidence(capsules, "some-other-store")
    assert evidence.defective is True


# ── CLI: the exit code the docs promise (1 = defective evidence) ──────────


def _write(tmp_path: Path, manifests: list[dict[str, Any]]) -> list[str]:
    args: list[str] = []
    for manifest in manifests:
        d = tmp_path / manifest["run_id"]
        d.mkdir()
        (d / "capsule.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
        args += ["--capsule", str(d)]
    return args


def test_access_ledger_exits_1_on_a_non_mapping_facet(tmp_path: Path) -> None:
    manifest = {"run_id": "run_x", "facets": {"memstore_mutation": "tampered"}}
    caps = _write(tmp_path, [manifest])
    result = runner.invoke(app, ["memstore", "access", "ledger", *caps, "--store", STORE, "--json"])
    assert result.exit_code == 1, result.output
    payload = json.loads(result.stdout)
    assert payload["ok"] is False and payload["accesses"] == []
    assert any("malformed memstore_mutation facet" in f for f in payload["findings"])


def test_access_ledger_still_exits_0_for_an_intact_set(
    tmp_path: Path, capsules: list[dict[str, Any]]
) -> None:
    caps = _write(tmp_path, capsules)
    result = runner.invoke(app, ["memstore", "access", "ledger", *caps, "--store", STORE, "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["ok"] is True
