"""A typed label reference only resolves to a version of that type (ADR-0113).

Labels are keyed by asset name, and a name is not unique across asset types (the
registry's uniqueness is ``(name, version)``). ``resolve_asset_ref`` checked the type
on the explicit-version path but ignored it on the label path, so
``prompt:triage@production`` resolved to a *dataset* version and froze it into a
capsule-ready record that said ``asset_type: prompt``. ``nova label get|list`` with a
type prefix had the same gap.
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from novafabric.registry.labels import (
    LabelNotFoundError,
    UnresolvableRefError,
    get_label,
    list_labels,
    resolve_asset_ref,
    set_label,
)
from novafabric.registry.prompts import register_prompt_version
from novafabric.registry.store import get_connection, init_schema

_DATASET_HASH = "sha256:" + "d" * 64


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "registry.db"
    # A prompt and a dataset that share the name "triage".
    register_prompt_version(prompt_id="triage", template="v1 body", db_path=path)
    conn = get_connection(path)
    init_schema(conn)
    try:
        conn.execute(
            "INSERT INTO assets (id, name, asset_type, version, status, "
            "spec_json, git_commit_sha, created_at, forced_promotion) "
            "VALUES (?, 'triage', 'dataset', '1.0.0', 'development', ?, NULL, ?, 0)",
            (
                str(uuid.uuid4()),
                json.dumps({"name": "triage", "content_hash": _DATASET_HASH}),
                "2026-07-01T00:00:00+00:00",
            ),
        )
        conn.commit()
    finally:
        conn.close()
    # "production" points at the dataset version.
    set_label("triage", "production", "1.0.0", db_path=path)
    return path


def test_label_of_another_type_does_not_resolve(db_path: Path) -> None:
    with pytest.raises(LabelNotFoundError, match="dataset asset, not a prompt"):
        get_label("triage", "production", asset_type="prompt", db_path=db_path)

    with pytest.raises(UnresolvableRefError):
        resolve_asset_ref("prompt:triage@production", db_path=db_path)


def test_label_of_the_matching_type_resolves(db_path: Path) -> None:
    record = get_label("triage", "production", asset_type="dataset", db_path=db_path)
    assert record["target_version"] == "1.0.0"

    frozen = resolve_asset_ref("dataset:triage@production", db_path=db_path)
    assert frozen["asset_type"] == "dataset"
    assert frozen["resolved_version"] == "1.0.0"
    assert frozen["resolved_content_hash"] == _DATASET_HASH


def test_untyped_lookup_is_unchanged(db_path: Path) -> None:
    assert get_label("triage", "production", db_path=db_path)["target_version"] == "1.0.0"
    labels = {r["label"] for r in list_labels("triage", db_path=db_path)}
    assert labels == {"latest", "production"}


def test_list_with_a_type_leaves_out_labels_of_other_types(db_path: Path) -> None:
    prompt_labels = {
        r["label"] for r in list_labels("triage", asset_type="prompt", db_path=db_path)
    }
    assert prompt_labels == {"latest"}

    dataset_labels = list_labels("triage", asset_type="dataset", db_path=db_path)
    assert {r["label"] for r in dataset_labels} == {"latest", "production"}


def test_a_history_row_without_a_type_is_checked_against_the_registry(
    db_path: Path,
) -> None:
    # A row written without asset_type (the column is nullable): the registry's
    # row for the target version decides.
    conn = get_connection(db_path)
    try:
        conn.execute(
            "INSERT INTO asset_label_history (move_id, schema_version, label, "
            "asset_name, asset_type, target_version, previous_version, content_hash, "
            "reason, moved_at, moved_by) VALUES "
            "('01JKEGACY0000000000000000A', '0.1.0', 'legacy', 'triage', NULL, "
            "'1.0.0', NULL, ?, NULL, '2026-07-02T00:00:00+00:00', 'ops')",
            (_DATASET_HASH,),
        )
        conn.commit()
    finally:
        conn.close()

    assert (
        get_label("triage", "legacy", asset_type="dataset", db_path=db_path)[
            "target_version"
        ]
        == "1.0.0"
    )
    with pytest.raises(LabelNotFoundError):
        get_label("triage", "legacy", asset_type="prompt", db_path=db_path)
