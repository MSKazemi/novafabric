"""The written v0 schema of the MLflow link receipt, and checking one with no MLflow.

The schema describes what the code writes, so it is held against real receipts of every
status, not only against the fixtures.
"""

from __future__ import annotations

import json
import socket
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, get_args

import pytest
import yaml
from jsonschema import Draft202012Validator

from novafabric.interop import mlflow_link
from novafabric.interop.mlflow_link import (
    TAG_ALLOWLIST,
    TAG_CAPSULE_DIGEST,
    TAG_CAPSULE_RUN_ID,
    MlflowLinkReceipt,
    check_link,
    link_run,
    read_receipt,
    write_receipt,
)

REPO = Path(__file__).resolve().parents[2]
SCHEMA = json.loads(
    (REPO / "schemas" / "mlflow-link-receipt-v0.schema.json").read_text(encoding="utf-8")
)
FIXTURES = REPO / "tests" / "fixtures" / "mlflow-link-receipt"
RUN = "b" * 32
CAPSULE_RUN_ID = "01HZY0000000000000000000BB"


def _errors(data: object) -> list[Any]:
    return list(Draft202012Validator(SCHEMA).iter_errors(data))


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _capsule(tmp_path: Path) -> Path:
    directory = tmp_path / "capsule"
    directory.mkdir()
    (directory / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": CAPSULE_RUN_ID, "status": "success"}), encoding="utf-8")
    return directory


class _Client:
    """An MLflow run that fails at the n-th read or the n-th write."""

    def __init__(self, tags: dict[str, str] | None = None, *, stage: str = "active",
                 bad_read: int = 0, bad_write: int = 0, forgets: bool = False) -> None:
        self.tags, self.stage, self.forgets = dict(tags or {}), stage, forgets
        self.bad_read, self.bad_write, self.reads, self.writes = bad_read, bad_write, 0, 0

    def get_run(self, run_id: str) -> Any:
        self.reads += 1
        if self.reads == self.bad_read:
            raise RuntimeError("unavailable")
        return SimpleNamespace(
            data=SimpleNamespace(tags=dict(self.tags)),
            info=SimpleNamespace(status="FINISHED", lifecycle_stage=self.stage))

    def set_tag(self, run_id: str, key: str, value: Any) -> None:
        self.writes += 1
        if self.writes == self.bad_write:
            raise PermissionError("denied")
        if not self.forgets:
            self.tags[key] = value


def test_the_schema_names_the_fields_and_values_of_the_code() -> None:
    Draft202012Validator.check_schema(SCHEMA)
    fields = MlflowLinkReceipt.model_fields
    assert set(SCHEMA["properties"]) == set(SCHEMA["required"]) == set(fields)
    assert SCHEMA["additionalProperties"] is False
    properties = SCHEMA["properties"]
    assert properties["schema_version"]["const"] == mlflow_link.SCHEMA_VERSION
    assert set(properties["status"]["enum"]) == set(get_args(mlflow_link.LinkStatus))
    assert set(properties["seal_status"]["enum"]) == set(
        get_args(fields["seal_status"].annotation))
    assert properties["tags_written"]["enum"][-1] == list(TAG_ALLOWLIST)


@pytest.mark.parametrize("path", sorted((FIXTURES / "valid").glob("*.json")), ids=lambda p: p.stem)
def test_a_valid_fixture_is_what_the_code_reads_and_writes(path: Path, tmp_path: Path) -> None:
    assert _errors(_json(path)) == []
    again = write_receipt(read_receipt(path), tmp_path / "r.json", capsule_dir=tmp_path / "c")
    assert again.read_bytes() == path.read_bytes()


def test_each_invalid_fixture_fails_for_the_reason_in_its_name() -> None:
    paths = sorted((FIXTURES / "invalid").glob("*.json"))
    assert len(paths) == 13
    for path in paths:
        errors = _errors(_json(path))
        assert errors, path.stem
        if path.stem.startswith(("missing-", "extra-")):
            kind, _, name = path.stem.partition("-")
            assert [e.validator for e in errors] == [
                "required" if kind == "missing" else "additionalProperties"]
            assert repr(name) in errors[0].message
        else:
            assert {e.absolute_path[0] for e in errors} == {path.stem.partition("-")[0]}


def test_a_receipt_of_every_status_matches_the_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capsule(tmp_path)
    right = {TAG_CAPSULE_DIGEST: link_run(capsule, RUN).capsule_digest,
             TAG_CAPSULE_RUN_ID: CAPSULE_RUN_ID}
    cases: list[tuple[str, _Client | None, bool, list[str]]] = [
        ("local_only", None, True, []),
        ("dry_run", _Client(), True, []),
        ("published", _Client(), False, list(TAG_ALLOWLIST)),
        ("published", _Client({TAG_CAPSULE_DIGEST: right[TAG_CAPSULE_DIGEST]}), False,
         [TAG_CAPSULE_RUN_ID]),
        ("published", _Client({TAG_CAPSULE_RUN_ID: CAPSULE_RUN_ID}), False,
         [TAG_CAPSULE_DIGEST]),
        ("already_linked", _Client(right), False, []),
        ("conflict", _Client({TAG_CAPSULE_RUN_ID: "other"}), False, []),
        ("run_unavailable", _Client(bad_read=1), False, []),
        ("run_deleted", _Client(stage="deleted"), False, []),
        ("write_failed", _Client(bad_write=1), False, []),
        ("write_failed", _Client(bad_write=2), False, [TAG_CAPSULE_DIGEST]),
        ("readback_failed", _Client(bad_read=2), False, list(TAG_ALLOWLIST)),
        ("readback_mismatch", _Client(forgets=True), False, list(TAG_ALLOWLIST)),
    ]
    seen = set()
    for index, (status, client, dry_run, written) in enumerate(cases):
        receipt = link_run(capsule, RUN, client=client, dry_run=dry_run)
        data = _json(write_receipt(receipt, tmp_path / f"{index}.json", capsule_dir=capsule))
        assert (data["status"], data["tags_written"]) == (status, written)
        assert _errors(data) == [], status
        seen.add(status)

    for refusal, status in (("busy", "link_in_progress"), ("unavailable", "lock_unavailable")):
        class Lock:
            def __init__(self, path: Path, refusal: str = refusal) -> None:
                self.refusal = refusal

            def __enter__(self) -> str:
                return self.refusal

            def __exit__(self, *_: object) -> None:
                return None

        monkeypatch.setattr(mlflow_link, "_exclusive_lock", Lock)
        receipt = link_run(capsule, RUN, client=_Client(), dry_run=False)
        assert receipt.status == status
        assert _errors(json.loads(receipt.model_dump_json())) == []
        seen.add(status)
    assert seen == set(get_args(mlflow_link.LinkStatus))


@pytest.mark.parametrize("uri", [
    "https://user:pw" + "@mlflow.example.org:5000/base?token=t", "databricks://profile",
    "sqlite:////home/someone/mlflow.db", "/home/someone/mlruns",
])
def test_a_receipt_that_names_its_source_matches_the_schema(
    uri: str, tmp_path: Path
) -> None:
    receipt = link_run(_capsule(tmp_path), RUN, client=_Client(), tracking_uri=uri)
    assert receipt.mlflow_source and _errors(json.loads(receipt.model_dump_json())) == []


def test_a_saved_receipt_is_checked_without_an_mlflow_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capsule(tmp_path)
    published = link_run(capsule, RUN, client=_Client(), dry_run=False)
    assert published.status == "published"
    saved = write_receipt(published, tmp_path / "receipt.json", capsule_dir=capsule)

    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("the check opened a network connection")

    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    for module in ("mlflow", "mlflow.tracking"):
        monkeypatch.setitem(sys.modules, module, None)  # importing it fails
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:9")

    before = {p.name: p.read_bytes() for p in capsule.iterdir()}
    result = check_link(read_receipt(saved), capsule)
    assert (result.capsule_matches, result.tag_state) == (True, "not_checked")
    assert {p.name: p.read_bytes() for p in capsule.iterdir()} == before

    forged = tmp_path / "forged.json"
    forged.write_text(json.dumps({**_json(saved), "capsule_digest": "sha256:" + "0" * 64}),
                      encoding="utf-8")
    assert not check_link(read_receipt(forged), capsule).capsule_matches
    (capsule / "outputs.txt").write_text("added later", encoding="utf-8")
    assert not check_link(read_receipt(saved), capsule).capsule_matches
