"""``record.external_prompt``: the MLflow prompt version a run had in hand (experimental).

The object is what the application loaded, so no ``mlflow`` import and no second
lookup is involved. What cannot be bound is recorded as unknown, never guessed.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from novafabric.capture import record
from novafabric.capture.event_recorder import EventRecorder, set_current_recorder
from novafabric.capture.secrets import SecretScannerV0
from novafabric.compliance.export._aibom_datasets import recorded_datasets
from novafabric.diff import DiffEngine
from novafabric.lineage._writer import LineageWriter

RUN_ID = "01HXEXTPROMPT0000000000000"
_SCHEMA = json.loads(
    (Path(__file__).resolve().parents[2] / "schemas" / "resolved-asset-ref.schema.json").read_text()
)
_BODY = "PROMPT BODY THAT MUST STAY OUT"
_KEY = "sk-lf-" + "0123abcd-4567-89ef-0123-456789abcdef"


@dataclass
class _Prompt:
    """The three attributes of an ``mlflow`` ``PromptVersion`` that are read."""

    name: Any = "triage"
    version: Any = 3
    template: Any = _BODY


@pytest.fixture(autouse=True)
def _clean_recorder_singleton() -> Iterator[None]:
    set_current_recorder(None)
    yield
    set_current_recorder(None)


@pytest.fixture()
def capsule_dir(tmp_path: Path) -> Path:
    d = tmp_path / RUN_ID
    d.mkdir()
    (d / "capsule.yaml").write_text(f"run_id: {RUN_ID}\n")
    return d


@pytest.fixture()
def live(capsule_dir: Path) -> None:
    set_current_recorder(EventRecorder(capsule_dir=capsule_dir, run_id=RUN_ID, capsule_id=RUN_ID))


def _lines(capsule_dir: Path) -> list[dict[str, Any]]:
    path = capsule_dir / "assets.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def _sha(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


@pytest.mark.parametrize(
    ("requested", "via", "label"),
    [
        ("prompts:/triage/3", "explicit-version", None),
        ("prompts:/triage@production", "label", "production"),
    ],
)
def test_the_version_of_the_loaded_object_is_recorded(
    live: None, capsule_dir: Path, requested: str, via: str, label: str | None
) -> None:
    used = record.external_prompt(_Prompt(), requested_ref=requested)

    assert used is not None
    Draft202012Validator(_SCHEMA).validate(used)
    assert used["asset_type"] == "mlflow-prompt"
    assert (used["asset_name"], used["resolved_version"]) == ("triage", "3")
    assert used["requested_ref"] == requested
    assert (used["resolved_via"], used["resolved_label"]) == (via, label)
    assert used["resolved_content_hash"] == _sha(_BODY)
    assert used["registry_uri"] is None
    (line,) = _lines(capsule_dir)
    assert line == {"asset_ref": "triage@3", "registry": "mlflow", "resolution": used}
    assert _BODY not in (capsule_dir / "assets.jsonl").read_text()


def test_an_alias_moved_after_the_load_does_not_change_the_record(
    live: None, capsule_dir: Path
) -> None:
    # A cached object: the alias may name version 4 by now, the model got version 3.
    cached = _Prompt(version=3)
    used = record.external_prompt(cached, requested_ref="prompts:/triage@production")
    assert used is not None and used["resolved_version"] == "3"


def test_a_chat_template_hashes_the_same_with_reordered_keys(live: None) -> None:
    one = [{"role": "system", "content": "a"}, {"role": "user", "content": "é"}]
    two = [{"content": "a", "role": "system"}, {"content": "é", "role": "user"}]
    first = record.external_prompt(_Prompt(template=one), requested_ref="prompts:/triage/3")
    second = record.external_prompt(_Prompt(template=two), requested_ref="prompts:/triage/3")
    assert first is not None and second is not None
    assert first["resolved_content_hash"] == second["resolved_content_hash"]
    canonical = json.dumps(one, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert first["resolved_content_hash"] == _sha(canonical)


class _Raising:
    name = "triage"
    version = 3

    @property
    def template(self) -> str:
        raise RuntimeError(f"cannot read {_KEY}")


@pytest.mark.parametrize(
    ("prompt", "requested"),
    [
        (_Raising(), "prompts:/triage@production"),
        (object(), "prompts:/triage@production"),
        (_Prompt(template=None), "prompts:/triage@production"),
        (_Prompt(template={"a": "b"}), "prompts:/triage@production"),
        (_Prompt(template=[object()]), "prompts:/triage@production"),
        (_Prompt(template="\ud800"), "prompts:/triage@production"),
        (_Prompt(version="latest"), "prompts:/triage@production"),
        (_Prompt(version=True), "prompts:/triage@production"),
        (_Prompt(version=0), "prompts:/triage@production"),
        # The reference and the object disagree: neither is taken.
        (_Prompt(version=4), "prompts:/triage/3"),
        (_Prompt(name="other"), "prompts:/triage@production"),
    ],
)
def test_what_cannot_be_bound_stays_unknown(
    live: None,
    capsule_dir: Path,
    caplog: pytest.LogCaptureFixture,
    prompt: Any,
    requested: str,
) -> None:
    assert record.external_prompt(prompt, requested_ref=requested) is None

    selector = "3" if requested.endswith("/3") else "production"
    assert _lines(capsule_dir) == [
        {
            # Not the URI: ``nova diff`` splits this as <type>:<name>@<selector>.
            "requested_ref": f"mlflow-prompt:triage@{selector}",
            "registry": "mlflow",
            "resolved_version": "unknown",
        }
    ]
    assert _KEY not in caplog.text and _BODY not in caplog.text


@pytest.mark.parametrize(
    "requested",
    [
        "You are a helpful assistant",
        "prompts:/triage",
        "prompts:/triage/latest",
        "prompts:/a/b/3",
        "prompt:triage@production",
        "models:/triage/3",
        "prompts:/" + "x" * 600 + "/3",
        None,
    ],
)
def test_a_string_that_is_not_an_mlflow_prompt_reference_records_nothing(
    live: None, capsule_dir: Path, caplog: pytest.LogCaptureFixture, requested: Any
) -> None:
    assert record.external_prompt(_Prompt(), requested_ref=requested) is None
    assert _lines(capsule_dir) == []
    assert "helpful" not in caplog.text


@pytest.mark.parametrize("registry", ["local", "", "http://user:pw@mlflow.internal:5000", 7])
def test_a_registry_that_is_not_a_plain_name_records_nothing(
    live: None, capsule_dir: Path, caplog: pytest.LogCaptureFixture, registry: Any
) -> None:
    used = record.external_prompt(_Prompt(), requested_ref="prompts:/triage/3", registry=registry)
    assert used is None
    assert _lines(capsule_dir) == []
    assert "mlflow.internal" not in caplog.text


def test_outside_capture_nothing_happens_and_mlflow_is_not_imported(tmp_path: Path) -> None:
    loaded = "mlflow" in sys.modules
    assert record.external_prompt(_Raising(), requested_ref="prompts:/triage/3") is None
    assert ("mlflow" in sys.modules) is loaded
    assert not list(tmp_path.rglob("*.jsonl"))


def test_a_key_in_the_template_or_the_name_is_in_no_file(
    live: None, capsule_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    record.external_prompt(_Prompt(template=f"use {_KEY}"), requested_ref="prompts:/triage/3")
    record.external_prompt(_Prompt(name=_KEY), requested_ref=f"prompts:/{_KEY}@production")
    record.external_prompt(object(), requested_ref=f"prompts:/{_KEY}@production")

    assert _KEY not in caplog.text
    SecretScannerV0(capsule_dir, RUN_ID).scan_and_redact()
    for path in capsule_dir.rglob("*"):
        if path.is_file():
            assert _KEY not in path.read_text()
    assert len(_lines(capsule_dir)) == 3  # still whole JSON lines


def _run(root: Path, name: str, *records: dict[str, Any]) -> Path:
    capsule = root / name
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(f"run_id: {name}\n")
    (capsule / "assets.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    return capsule


def test_a_local_and_an_mlflow_prompt_of_one_name_are_kept_apart(
    live: None, capsule_dir: Path, tmp_path: Path
) -> None:
    used = record.external_prompt(_Prompt(), requested_ref="prompts:/triage/3")
    assert used is not None
    (external,) = _lines(capsule_dir)
    local = {
        "asset_ref": "triage@3",
        "registry": "local",
        "resolution": {**used, "asset_type": "prompt"},
    }

    report = DiffEngine().compare(_run(tmp_path, "a", local), _run(tmp_path, "b", external))

    changes = report.as_dict()["sections"]["assets"]["changes"]
    assert sorted((c["asset_type"], c["change"]) for c in changes) == [
        ("mlflow-prompt", "added"),
        ("prompt", "removed"),
    ]
    both = _run(tmp_path, "c", local, external)
    targets = [e.target for e in LineageWriter(both, "c").infer()]
    assert sorted(t["registry"] for t in targets) == ["local", "mlflow"]


def test_an_unresolved_side_is_not_comparable(
    live: None, capsule_dir: Path, tmp_path: Path
) -> None:
    record.external_prompt(_Prompt(), requested_ref="prompts:/triage@production")
    record.external_prompt(object(), requested_ref="prompts:/triage@production")
    resolved, unresolved = _lines(capsule_dir)

    report = DiffEngine().compare(_run(tmp_path, "a", resolved), _run(tmp_path, "b", unresolved))

    assert report.as_dict()["assets_not_comparable"] == ["mlflow-prompt:triage"]


def test_an_mlflow_prompt_is_not_listed_as_a_dataset(live: None, capsule_dir: Path) -> None:
    record.external_prompt(_Prompt(), requested_ref="prompts:/triage/3")
    record.external_prompt(object(), requested_ref="prompts:/other@production")
    LineageWriter(capsule_dir, RUN_ID).write(LineageWriter(capsule_dir, RUN_ID).infer())

    datasets, left_out = recorded_datasets(capsule_dir)

    assert (datasets, left_out) == ([], {})
