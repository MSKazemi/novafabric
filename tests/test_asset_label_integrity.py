"""Labels and prompt versions are checked against what the registry holds now.

A label pointer lives in append-only history, so it outlives ``nova unregister``;
a prompt's ``content_hash`` is what a capsule pins, so it is recomputed before
the content is handed out under it.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from novafabric.registry.labels import (
    LabelNotFoundError,
    UnresolvableRefError,
    get_label,
    resolve_asset_ref,
    set_label,
)
from novafabric.registry.prompts import (
    PromptIntegrityError,
    get_prompt_version,
    register_prompt_version,
)
from novafabric.registry.service import unregister_asset
from novafabric.spec.prompt_asset import PromptAsset


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "registry.db"


def _two_versions(db_path: Path) -> None:
    register_prompt_version("triage", "first", db_path=db_path)
    register_prompt_version("triage", "second", db_path=db_path)
    set_label("triage", "production", "2", db_path=db_path)


def _edit_template(db_path: Path, template: str) -> None:
    conn = sqlite3.connect(db_path)
    with conn:
        (raw,) = conn.execute("SELECT spec_json FROM assets WHERE name = 'triage'").fetchone()
        spec = json.loads(raw)
        spec["template"] = template
        conn.execute(
            "UPDATE assets SET spec_json = ? WHERE name = 'triage'", (json.dumps(spec),)
        )
    conn.close()


def test_label_on_a_registered_version_resolves(
    db_path: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path))
    _two_versions(db_path)
    unregister_asset("triage", "1", actor="t", db_path=db_path)

    assert get_label("triage", "production", db_path=db_path)["target_version"] == "2"
    resolved = resolve_asset_ref("prompt:triage@production", db_path=db_path)
    assert resolved["resolved_version"] == "2"


def test_label_on_an_unregistered_version_does_not_resolve(
    db_path: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path))
    _two_versions(db_path)
    unregister_asset("triage", "2", actor="t", db_path=db_path)

    with pytest.raises(LabelNotFoundError, match="no longer registered"):
        get_label("triage", "production", db_path=db_path)
    with pytest.raises(UnresolvableRefError, match="no longer registered"):
        resolve_asset_ref("prompt:triage@production", db_path=db_path)


@pytest.mark.parametrize(
    "template",
    ["plain {x}", [{"role": "system", "content": "be brief"}]],
    ids=["text", "chat"],
)
def test_untouched_prompt_passes_the_integrity_check(
    db_path: Path, template: str | list[dict[str, str]]
) -> None:
    record, _ = register_prompt_version(
        "triage", template, variables=["x"], config={"temperature": 0.2}, db_path=db_path
    )
    set_label("triage", "production", "1", db_path=db_path)

    assert get_prompt_version("triage", db_path=db_path)["content_hash"] == record["content_hash"]
    for ref in ("prompt:triage@1", "prompt:triage@production"):
        resolved = resolve_asset_ref(ref, db_path=db_path)
        assert resolved["resolved_content_hash"] == record["content_hash"]


def test_edited_prompt_is_never_served_under_its_old_hash(db_path: Path) -> None:
    register_prompt_version("triage", "approved", db_path=db_path)
    set_label("triage", "production", "1", db_path=db_path)
    _edit_template(db_path, "edited")

    with pytest.raises(PromptIntegrityError, match="integrity check"):
        get_prompt_version("triage", 1, db_path=db_path)
    with pytest.raises(PromptIntegrityError):
        register_prompt_version("triage", "approved", db_path=db_path)
    for ref in ("prompt:triage@1", "prompt:triage@production"):
        with pytest.raises(UnresolvableRefError, match="integrity check"):
            resolve_asset_ref(ref, db_path=db_path)


def _as_released_before_0_112(db_path: Path, config: dict[str, object]) -> str:
    """Rewrite version 1 as v0.59.0 - v0.111.0 stored it for *config*.

    Those releases hashed NaN and Infinity as written; the record serializer
    stored them as null.
    """
    body = {"template": "approved", "variables": [], "config": config}
    text = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    content_hash = "sha256:" + hashlib.sha256(text.encode()).hexdigest()
    conn = sqlite3.connect(db_path)
    with conn:
        (raw,) = conn.execute("SELECT spec_json FROM assets WHERE name = 'triage'").fetchone()
        record = {**json.loads(raw), "config": config, "content_hash": content_hash}
        conn.execute(
            "UPDATE assets SET spec_json = ? WHERE name = 'triage'",
            (PromptAsset.model_validate(record).model_dump_json(exclude={"composition"}),),
        )
    conn.close()
    return content_hash


@pytest.mark.parametrize(
    "config",
    [
        {"a": float("nan")},
        {"a": float("inf"), "b": None, "c": [float("-inf"), {"d": float("nan")}]},
        {"bias": {2: 1, 10: float("nan")}},
    ],
    ids=["nan", "mixed", "nan-and-int-keys"],
)
def test_row_from_an_older_release_is_still_served(
    db_path: Path, config: dict[str, object]
) -> None:
    register_prompt_version("triage", "approved", db_path=db_path)
    content_hash = _as_released_before_0_112(db_path, config)
    set_label("triage", "production", "1", db_path=db_path)

    assert get_prompt_version("triage", db_path=db_path)["content_hash"] == content_hash
    resolved = resolve_asset_ref("prompt:triage@production", db_path=db_path)
    assert resolved["resolved_content_hash"] == content_hash


@pytest.mark.parametrize(
    "config",
    [{"m": {2: "a", 10: "b"}}, {"m": {None: "a"}}],
    ids=["int-keys", "none-key"],
)
def test_non_string_keys_are_served_after_storage(
    db_path: Path, config: dict[str, object]
) -> None:
    record, _ = register_prompt_version("triage", "approved", config=config, db_path=db_path)

    assert get_prompt_version("triage", db_path=db_path)["content_hash"] == record["content_hash"]
    again, created = register_prompt_version(
        "triage", "approved", config=config, db_path=db_path
    )
    assert (again["version"], created) == (1, False)


def test_edited_row_from_an_older_release_is_refused(db_path: Path) -> None:
    register_prompt_version("triage", "approved", db_path=db_path)
    _as_released_before_0_112(db_path, {"a": float("nan"), "b": None})
    _edit_template(db_path, "edited")

    with pytest.raises(PromptIntegrityError, match="integrity check"):
        get_prompt_version("triage", db_path=db_path)
