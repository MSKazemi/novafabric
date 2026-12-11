"""--pii-subject: a YAML/JSON target that parses to one bare string is still protected.

The structured path returned early for anything that was not a mapping or a list,
so ``env.lock`` rewritten to a plain scalar such as ``contact alice@example.com``
kept its PII in plaintext with no manifest entry and no error.
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from novafabric.pii.capture_stage import MANIFEST_FILENAME, SubjectEnvelopeStage
from novafabric.pii.dek import DEKStore
from novafabric.pii.envelope import TOKEN_RE

PEPPER = b"stage-pepper"
RUN = "run-scalar"
SUBJECT = "patient-0042"


def _run(tmp_path: Path, name: str, kind: str, content: str) -> tuple[str, list, Path]:
    capsule = tmp_path / "cap"
    capsule.mkdir()
    (capsule / name).write_text(content)
    stage = SubjectEnvelopeStage(
        SUBJECT, pepper=PEPPER, dek_store_factory=lambda: DEKStore(tmp_path / "dek.db")
    )
    _, errors = stage.run(capsule, RUN, targets=[(name, kind)])
    return (capsule / name).read_text(), errors, capsule


def test_scalar_yaml_env_lock_is_protected_as_text(tmp_path: Path) -> None:
    text, errors, capsule = _run(
        tmp_path, "env.lock", "env-lock", "contact alice@example.com today\n"
    )
    assert errors == []
    assert "alice@example.com" not in text
    assert TOKEN_RE.search(text)
    assert text.startswith("contact ") and text.endswith(" today\n")
    manifest = json.loads((capsule / MANIFEST_FILENAME).read_text())
    assert [e["field_path"] for e in manifest["entries"]] == ["env.lock#L1"]


def test_scalar_json_file_effects_is_protected_as_text(tmp_path: Path) -> None:
    text, errors, _ = _run(
        tmp_path, "file-effects.json", "capsule-file", json.dumps(f"owner {SUBJECT}") + "\n"
    )
    assert errors == []
    assert SUBJECT not in text
    assert TOKEN_RE.search(text)


def test_mapping_env_lock_still_takes_the_structured_path(tmp_path: Path) -> None:
    text, errors, _ = _run(
        tmp_path, "env.lock", "env-lock", yaml.dump({"note": "mail alice@example.com"})
    )
    assert errors == []
    data = yaml.safe_load(text)
    assert isinstance(data, dict)
    assert "alice@example.com" not in data["note"] and TOKEN_RE.search(data["note"])


def test_scalar_without_pii_is_left_unchanged(tmp_path: Path) -> None:
    text, errors, capsule = _run(tmp_path, "env.lock", "env-lock", "nothing to see\n")
    assert errors == []
    assert text == "nothing to see\n"
    assert not (capsule / MANIFEST_FILENAME).exists()
