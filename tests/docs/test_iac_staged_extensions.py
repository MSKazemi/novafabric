"""The staged cloud extensions keep "a library exists" apart from "a deployment is verified" (#239, #241).

``docs/ops/infrastructure-as-code.md`` lists the managed services an operator might reach for on
AWS or Google Cloud. Several have code in this repository (NovaSeal's cloud KMS backends, the S3
and GCS WORM adapters), none is wired into a deployment path or verified against a live service.
These tests keep each row honest: one maturity label for the deployment extension, install
extras that exist, and an object-storage row that agrees with the server's capsule storage:
filesystem by default, with an opt-in experimental S3 store.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

from novafabric.server.config import CapsuleStoreConfig

REPO = Path(__file__).resolve().parents[2]
PAGE = REPO / "docs" / "ops" / "infrastructure-as-code.md"
LABELS = ("works today", "experimental", "planned", "future design")
ROWS = ("Managed Kubernetes", "Managed PostgreSQL", "Key management", "Object storage")


def _section() -> str:
    text = PAGE.read_text(encoding="utf-8")
    start = text.index("\n## Staged cloud extensions (not tested)\n")
    end = text.find("\n## ", start + 1)
    return text[start : end if end != -1 else None]


def _cells(name: str) -> list[str]:
    rows = [ln for ln in _section().splitlines() if ln.startswith(f"| {name}")]
    assert len(rows) == 1, f"expected one {name!r} row"
    return [c.strip() for c in rows[0].strip("|").split("|")]


def test_the_table_has_the_columns_the_issues_ask_to_separate() -> None:
    header = next(ln for ln in _section().splitlines() if ln.startswith("| Extension"))
    columns = [c.strip() for c in header.strip("|").split("|")]
    assert columns == [
        "Extension",
        "AWS",
        "Google Cloud",
        "What exists in this repository",
        "As a deployment extension",
    ]


@pytest.mark.parametrize("name", ROWS)
def test_each_deployment_extension_carries_exactly_one_label(name: str) -> None:
    deployment = _cells(name)[4]
    found = [label for label in LABELS if f"**{label}**" in deployment]
    # Exactly one, and never "works today": nothing on this list has run against a live service.
    assert found in (["experimental"], ["planned"], ["future design"]), (name, found)


def test_every_install_extra_named_exists() -> None:
    extras = set(
        tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["optional-dependencies"]
    )
    named = set(re.findall(r"novafabric\[([a-z0-9-]+)\]", _section()))
    assert named, "the section names no install extra"
    assert named <= extras, named - extras


def test_the_object_storage_row_agrees_with_the_server_capsule_store() -> None:
    dashboard = (REPO / "docs" / "dashboard.md").read_text(encoding="utf-8")
    assert "always filesystem" in dashboard
    assert CapsuleStoreConfig().backend == "filesystem"
    exists = _cells("Object storage")[3]
    assert "S3 capsule store" in exists and "filesystem is the default" in exists
    assert "one organization" in exists


def test_the_commands_said_to_use_nova_ocs_backend_are_the_ones_that_do() -> None:
    """The CLI reference's ``NOVA_OCS_BACKEND`` row is the source of truth."""
    reference = (REPO / "docs" / "cli-reference.md").read_text(encoding="utf-8")
    ocs_row = next(ln for ln in reference.splitlines() if ln.startswith("| `NOVA_OCS_BACKEND`"))
    documented = set(re.findall(r"`nova ([a-z-]+)", ocs_row))
    sentence = next(
        x for x in re.split(r"(?<=[.;])\s+", _cells("Object storage")[3]) if "NOVA_OCS_BACKEND" in x
    )
    named = set(re.findall(r"`nova ([a-z-]+)", sentence))
    assert named and named <= documented, named - documented


def test_the_key_management_row_claims_no_live_kms_run() -> None:
    row = _cells("Key management")[3]
    assert "no CI run reaches a live KMS" in row
    assert not re.search(r"verified against (a )?(live|real|AWS|Google|GCP)", _section())


def test_cloud_run_is_named_only_as_unsupported() -> None:
    section = _section()
    assert "**No Cloud Run or other serverless path.**" in section
    assert "this project makes no Cloud Run claim" in section
    prose = re.sub(r"\]\([^)]*\)", "]", section)  # link targets (URLs hold "/run/") are not prose
    for sentence in re.split(r"(?<=[.!?])\s+", prose):
        if "Cloud Run" in sentence:
            claim = r"\b(works?|runs?|supported|tested|recommended|production-ready)\b"
            assert not re.search(claim, sentence), sentence
