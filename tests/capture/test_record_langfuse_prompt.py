"""``record.external_prompt`` and ``record.skill`` with a Langfuse prompt object (experimental)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from novafabric.capture import record
from novafabric.capture.event_recorder import EventRecorder, set_current_recorder
from novafabric.compliance.export._aibom_datasets import recorded_datasets
from novafabric.diff import DiffEngine
from novafabric.lineage._writer import LineageWriter

RUN_ID = "01JZZZZZZZZZZZZZZZZZZZZZZZ"
_BODY = "Judge the film {{film}}."
_REF = "langfuse-prompt:support/movie-critic@production"
_SCHEMA = json.loads(
    (Path(__file__).resolve().parents[2] / "schemas" / "resolved-asset-ref.schema.json").read_text()
)


@dataclass
class _Prompt:
    """The attributes of the Langfuse SDK's prompt clients that are read."""

    name: Any = "support/movie-critic"
    version: Any = 2
    prompt: Any = _BODY
    labels: Any = field(default_factory=lambda: ["production", "latest"])
    is_fallback: Any = False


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
    set_current_recorder(EventRecorder(capsule_dir=d, run_id=RUN_ID, capsule_id=RUN_ID))
    return d


def _lines(capsule_dir: Path) -> list[dict[str, Any]]:
    path = capsule_dir / "assets.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _sha(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


@pytest.mark.parametrize(
    ("requested", "via", "label"),
    [
        (_REF, "label", "production"),
        ("langfuse-prompt:support/movie-critic@2", "explicit-version", None),
    ],
)
def test_the_version_digest_label_and_source_are_recorded(
    capsule_dir: Path, requested: str, via: str, label: str | None
) -> None:
    used = record.external_prompt(_Prompt(), requested_ref=requested)

    assert used is not None
    Draft202012Validator(_SCHEMA).validate(used)
    assert used["asset_type"] == "langfuse-prompt"
    assert (used["asset_name"], used["resolved_version"]) == ("support/movie-critic", "2")
    assert (used["resolved_via"], used["resolved_label"]) == (via, label)
    assert used["resolved_content_hash"] == _sha(_BODY)
    (line,) = _lines(capsule_dir)
    assert line == {
        "asset_ref": "support/movie-critic@2", "registry": "langfuse", "resolution": used,
        "fetch_source": "sdk_object",
    }
    assert _BODY not in (capsule_dir / "assets.jsonl").read_text()


def test_a_label_moved_after_the_fetch_does_not_change_the_record(capsule_dir: Path) -> None:
    prompt = _Prompt()
    record.external_prompt(prompt, requested_ref=_REF)
    prompt.version, prompt.prompt, prompt.labels = 3, "Third.", ["latest"]

    assert _lines(capsule_dir)[0]["resolution"]["resolved_version"] == "2"


def test_a_chat_prompt_hashes_its_messages(capsule_dir: Path) -> None:
    messages = [{"role": "system", "content": "é"}]

    used = record.external_prompt(_Prompt(prompt=messages), requested_ref=_REF)

    assert used is not None
    canonical = json.dumps(messages, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert used["resolved_content_hash"] == _sha(canonical)


@pytest.mark.parametrize(
    ("prompt", "source"),
    [
        # The SDK handed out the application's own fallback: no registry version was had.
        (_Prompt(version=0, is_fallback=True), "sdk_fallback"),
        (_Prompt(is_fallback=True), "sdk_fallback"),
        # The object does not hold the label that was asked for.
        (_Prompt(labels=["staging"]), "sdk_object"),
        (_Prompt(name="other"), "sdk_object"),
        (_Prompt(prompt=None), "sdk_object"),
        (object(), "sdk_object"),
    ],
)
def test_what_cannot_be_bound_stays_unknown(
    capsule_dir: Path, prompt: Any, source: str
) -> None:
    assert record.external_prompt(prompt, requested_ref=_REF) is None

    assert _lines(capsule_dir) == [{
        "requested_ref": "langfuse-prompt:support/movie-critic@production",
        "registry": "langfuse", "resolved_version": "unknown", "fetch_source": source,
    }]


@pytest.mark.parametrize(
    "requested",
    [
        "langfuse-prompt:movie-critic",
        "langfuse-prompt:a:b@production",
        "langfuse-prompt:a@b@production",
        "langfuse-prompt:movie-critic@two words",
        "langfuse-prompt:" + "x" * 300 + "@production",
    ],
)
def test_a_string_that_is_not_a_reference_records_nothing(
    capsule_dir: Path, requested: str
) -> None:
    assert record.external_prompt(_Prompt(), requested_ref=requested) is None
    assert _lines(capsule_dir) == []


# ── a skill file held as a Langfuse prompt ───────────────────────────────


@pytest.mark.parametrize(
    ("text", "status"),
    [(_BODY, "match"), (_BODY.replace("\n", "\r\n"), "match"), ("Something else.", "changed")],
)
def test_a_skill_file_that_was_read_is_compared_with_the_prompt(
    capsule_dir: Path, tmp_path: Path, text: str, status: str
) -> None:
    path = tmp_path / "SKILL.md"
    path.write_bytes(text.encode())

    check = record.skill(_REF, path, prompt=_Prompt())

    assert check is not None and check["status"] == status
    assert check["file_sha256"] == "sha256:" + hashlib.sha256(text.encode()).hexdigest()
    (line,) = _lines(capsule_dir)
    assert line["skill_check"] == check and line["resolution"]["resolved_version"] == "2"
    stored = (capsule_dir / "assets.jsonl").read_text()
    assert _BODY not in stored and str(tmp_path) not in stored


@pytest.mark.parametrize(
    ("prompt", "exists", "status"),
    [
        (_Prompt(), False, "missing"),
        (_Prompt(prompt=[{"role": "user", "content": "x"}]), True, "unknown"),
        (_Prompt(is_fallback=True), True, "unknown"),
    ],
)
def test_a_skill_that_cannot_be_compared_is_never_a_match(
    capsule_dir: Path, tmp_path: Path, prompt: Any, exists: bool, status: str
) -> None:
    path = tmp_path / "SKILL.md"
    if exists:
        path.write_text(_BODY)

    check = record.skill(_REF, path, prompt=prompt)

    assert check is not None and check["status"] == status


def test_an_mlflow_prompt_object_holds_a_skill_the_same_way(
    capsule_dir: Path, tmp_path: Path
) -> None:
    class _Mlflow:
        name, version, template = "inspect", 4, _BODY

    path = tmp_path / "SKILL.md"
    path.write_text(_BODY)

    check = record.skill("prompts:/inspect/4", path, prompt=_Mlflow())

    assert check is not None and check["status"] == "match"
    assert _lines(capsule_dir)[0]["resolution"]["asset_type"] == "mlflow-prompt"


def test_an_available_prompt_is_not_recorded_as_a_read_skill(capsule_dir: Path) -> None:
    record.external_prompt(_Prompt(), requested_ref=_REF)

    assert "skill_check" not in _lines(capsule_dir)[0]


def test_no_secret_of_a_refused_value_is_logged_or_recorded(
    capsule_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    key = "sk-" + "a1b2c3d4" * 6

    class _Raising(_Prompt):
        @property
        def labels(self) -> list[str]:
            raise RuntimeError(f"cannot read {key}")

        @labels.setter
        def labels(self, value: Any) -> None:
            pass

    assert record.external_prompt(_Raising(prompt=f"use {key}"), requested_ref=_REF) is None

    assert key not in caplog.text
    assert key not in (capsule_dir / "assets.jsonl").read_text()


def test_a_langfuse_prompt_is_not_listed_as_a_dataset(capsule_dir: Path) -> None:
    record.external_prompt(_Prompt(), requested_ref=_REF)
    record.external_prompt(object(), requested_ref="langfuse-prompt:other@production")
    LineageWriter(capsule_dir, RUN_ID).write(LineageWriter(capsule_dir, RUN_ID).infer())

    assert recorded_datasets(capsule_dir) == ([], {})


def test_diff_names_a_changed_langfuse_prompt_version(capsule_dir: Path, tmp_path: Path) -> None:
    record.external_prompt(_Prompt(), requested_ref=_REF)
    record.external_prompt(_Prompt(version=3, prompt="Third."), requested_ref=_REF)
    sides = []
    for label, line in zip("ab", _lines(capsule_dir)):
        side = tmp_path / label
        side.mkdir()
        (side / "capsule.yaml").write_text(f"run_id: {RUN_ID}\n")
        (side / "assets.jsonl").write_text(json.dumps(line) + "\n")
        sides.append(side)

    report = DiffEngine().compare(*sides).as_dict()

    (change,) = report["sections"]["assets"]["changes"]
    assert (change["asset_type"], change["change"]) == ("langfuse-prompt", "changed")


def test_outside_a_capture_nothing_happens(tmp_path: Path) -> None:
    assert record.external_prompt(_Prompt(), requested_ref=_REF) is None
    assert record.skill(_REF, tmp_path / "SKILL.md", prompt=_Prompt()) is None
