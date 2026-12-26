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

"""OTLP ingest that stores content: audit record, start-up warning, upgrade listing.

Acceptance criteria:

- At ``forensic`` and ``air_gapped`` each trace ingest that writes a capsule
  appends exactly one ``otlp.ingest.content_stored`` dashboard audit record with
  the capsule id, the level, the count of stored content values, the call counts
  and the outcome; a finalization failure or a failed write is recorded as
  ``result: "error"`` with a fixed reason.
- At the default level, ``standard`` and ``minimal``, and for a refused request
  or a payload with no GenAI span, no such record is written.
- The audit log never holds a content marker, a digest value or the key id.
- ``nova serve`` start logs one WARNING at a payload level that names the level
  and how to stop storing content, and none at the default level.
- The documented listing of capsules ingested before the content default lists
  exactly those (``otel-import`` and no ``metadata.otlp.content``), and changes
  no byte; the CHANGELOG and docs say earlier ingests are not modified, and the
  docs state that a digest is an equality oracle.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from _changelog import changelog_sections

from novafabric.otel.content_gate import DIGESTS_RECORD_KEY, ContentMode
from novafabric.otel.genai_ingest import ingest_otlp_json, write_ingest_capsule
from novafabric.serve.otlp_content_audit import (
    CONTENT_STORED_ACTION,
    FINALIZATION_FAILED,
    content_fields_stored,
    record_content_stored,
    warn_if_ingest_stores_content,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).parents[1] / "fixtures" / "otlp_content_defaults"

#: Marker that matches no credential rule (see test_otlp_content_defaults.py).
C1 = "sk-test-0000000000000000SYNTHETIC"
#: Credential-shaped marker, assembled at runtime so no source file holds one.
C2 = "sk-" + "SYNTHETIC" + "0" * 26
C2_PLACEHOLDER = "@@C2@@"

VALID_TOKEN = "test-token-1234567890abcdef"
AUTH_HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {VALID_TOKEN}"}

PAYLOAD_LEVELS = ("forensic", "air_gapped")


@pytest.fixture(autouse=True)
def _default_level(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test starts from the default level; tests that need another set it."""
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)


@pytest.fixture
def audit_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "dashboard-audit.jsonl"
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(path))
    return path


@pytest.fixture
def capsule_base(tmp_path: Path) -> Path:
    base = tmp_path / "runs"
    base.mkdir()
    return base


def _app(capsule_base: Path, tmp_path: Path) -> Any:
    pytest.importorskip("fastapi")
    from novafabric.serve.app import create_app

    return create_app(token=VALID_TOKEN, capsule_dir=capsule_base, db_path=tmp_path / "registry.db")


@pytest.fixture
def client(capsule_base: Path, tmp_path: Path, audit_file: Path) -> Any:
    from fastapi.testclient import TestClient

    return TestClient(_app(capsule_base, tmp_path))


def _payload() -> dict[str, Any]:
    text = (FIXTURES / "traces-content.json").read_text(encoding="utf-8")
    payload: dict[str, Any] = json.loads(text.replace(C2_PLACEHOLDER, C2))
    return payload


def _post(client: Any, payload: Any) -> Any:
    return client.post("/api/otlp/v1/traces", json=payload, headers=AUTH_HEADERS)


def _content_records(audit_file: Path) -> list[dict[str, Any]]:
    if not audit_file.exists():
        return []
    records = [json.loads(line) for line in audit_file.read_text().splitlines() if line]
    return [r for r in records if r.get("action") == CONTENT_STORED_ACTION]


def _digest_values(capsule: Path) -> set[str]:
    """Every digest and key id the capsule's records list under ``otlp.content_digests``."""
    values: set[str] = set()
    for name in ("model-calls.jsonl", "tool-calls.jsonl"):
        for line in (capsule / name).read_text().splitlines():
            for block in (json.loads(line).get(DIGESTS_RECORD_KEY) or {}).values():
                values.update(str(block[k]) for k in ("digest", "key_id") if block.get(k))
    return values


def _stored_count(capsule: Path) -> int:
    total = 0
    for name in ("model-calls.jsonl", "tool-calls.jsonl"):
        for line in (capsule / name).read_text().splitlines():
            total += len(json.loads(line).get(DIGESTS_RECORD_KEY) or {})
    return total


# ── the audit record ────────────────────────────────────────────────────────


def test_the_fixture_carries_the_first_marker() -> None:
    """The absence checks below are not vacuous: the payload really holds C1 and C2."""
    text = json.dumps(_payload())
    assert C1 in text and C2 in text


@pytest.mark.parametrize("level", PAYLOAD_LEVELS)
def test_a_payload_level_ingest_is_audited_once(
    level: str,
    client: Any,
    capsule_base: Path,
    audit_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    resp = _post(client, _payload())
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["content"] == "full"

    records = _content_records(audit_file)
    assert len(records) == 1
    record = records[0]
    capsule = capsule_base / body["capsule_id"]
    stored = _stored_count(capsule)
    assert stored > 0
    assert record["args"] == {
        "capsule_id": body["capsule_id"],
        "capture_level": level,
        "content_fields_stored": stored,
        "model_call_count": body["model_call_count"],
        "tool_call_count": body["tool_call_count"],
    }
    assert record["result"] == "ok"
    assert "error" not in record
    assert record["cli_equivalent"] == f"NOVA_CAPTURE_LEVEL={level} nova serve"
    assert record["resource"] == f"capsule:{body['capsule_id']}"
    assert record["extra"] == {"sealed": body["sealed"]}
    assert record["actor_token_fp"] and VALID_TOKEN not in json.dumps(record)


def test_each_ingest_appends_its_own_record(
    client: Any, audit_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    # Two requests, not one sent twice: a copy makes no capsule and no record.
    first, second = _payload(), {**_payload(), "x-number": 2}
    ids = {_post(client, p).json()["capsule_id"] for p in (first, second, first)}
    assert len(ids) == 2
    assert {r["args"]["capsule_id"] for r in _content_records(audit_file)} == ids
    assert len(_content_records(audit_file)) == 2


@pytest.mark.parametrize("level", [None, "standard", "minimal"])
def test_a_default_level_ingest_is_not_audited(
    level: str | None, client: Any, audit_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if level is not None:
        monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    resp = _post(client, _payload())
    assert resp.status_code == 200, resp.text
    assert resp.json()["content"] == "digest"
    assert _content_records(audit_file) == []


def test_a_refused_ingest_is_not_audited(
    client: Any, capsule_base: Path, audit_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    invalid = json.loads((FIXTURES / "traces-content-invalid.json").read_text())
    assert _post(client, invalid).status_code == 400
    assert _post(client, {"resourceSpans": "not-a-list"}).status_code == 400
    resp = client.post(
        "/api/otlp/v1/traces",
        content=b"{not json",
        headers={**AUTH_HEADERS, "content-type": "application/json"},
    )
    assert resp.status_code == 400
    assert list(capsule_base.iterdir()) == []
    assert _content_records(audit_file) == []


def test_a_payload_without_genai_spans_is_not_audited(
    client: Any, audit_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    plain = {"resourceSpans": [{"scopeSpans": [{"spans": [{"name": "http", "attributes": []}]}]}]}
    resp = _post(client, plain)
    assert resp.status_code == 200, resp.text
    assert resp.json()["capsule_id"] is None
    assert _content_records(audit_file) == []


@pytest.mark.parametrize("level", PAYLOAD_LEVELS)
def test_the_audit_log_holds_no_content_and_no_digest(
    level: str,
    client: Any,
    capsule_base: Path,
    audit_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    body = _post(client, _payload()).json()
    capsule = capsule_base / body["capsule_id"]
    assert C1 in (capsule / "model-calls.jsonl").read_text()  # content was stored

    logged = audit_file.read_bytes()
    assert _content_records(audit_file)
    assert C1.encode() not in logged
    assert C2.encode() not in logged
    digests = _digest_values(capsule)
    assert digests  # not vacuous: the capsule lists digests and a key id
    for value in digests:
        assert value.encode() not in logged
        assert value.lower().encode() not in logged


def test_a_finalization_failure_is_audited_with_its_result(
    client: Any, capsule_base: Path, audit_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.otel import genai_ingest

    real = genai_ingest.write_ingest_capsule_finalized

    def failing_finalize(*args: Any, **kwargs: Any) -> Any:
        cdir, finalized = real(*args, **kwargs)
        return cdir, dataclasses.replace(
            finalized, sealed=False, unsealed_reason=f"forced failure {C1}"
        )

    monkeypatch.setattr(genai_ingest, "write_ingest_capsule_finalized", failing_finalize)
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    resp = _post(client, _payload())
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "finalization_error" in body

    (record,) = _content_records(audit_file)
    assert record["args"]["capsule_id"] == body["capsule_id"]
    assert record["result"] == "error"
    assert record["error"] == FINALIZATION_FAILED
    assert record["extra"] == {"sealed": False}
    assert C1.encode() not in audit_file.read_bytes()


def test_a_failed_write_is_audited_and_still_fails(
    capsule_base: Path, tmp_path: Path, audit_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from novafabric.otel import genai_ingest

    seen: dict[str, Any] = {}

    def failing_write(*args: Any, **kwargs: Any) -> Any:
        seen.update(kwargs)
        raise OSError(f"disk full {C1}")

    monkeypatch.setattr(genai_ingest, "write_ingest_capsule_finalized", failing_write)
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    client = TestClient(_app(capsule_base, tmp_path), raise_server_exceptions=False)
    resp = _post(client, _payload())
    assert resp.status_code == 500

    (record,) = _content_records(audit_file)
    assert record["args"]["capsule_id"] == seen["run_id"]
    assert record["result"] == "error"
    assert record["error"] == "capsule write failed: OSError"
    assert C1.encode() not in audit_file.read_bytes()


def test_a_failed_write_at_the_default_level_is_not_audited(
    capsule_base: Path, tmp_path: Path, audit_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from novafabric.otel import genai_ingest

    def failing_write(*args: Any, **kwargs: Any) -> Any:
        raise OSError("disk full")

    monkeypatch.setattr(genai_ingest, "write_ingest_capsule_finalized", failing_write)
    client = TestClient(_app(capsule_base, tmp_path), raise_server_exceptions=False)
    assert _post(client, _payload()).status_code == 500
    assert _content_records(audit_file) == []


def test_record_content_stored_ignores_a_digest_mode_result(audit_file: Path) -> None:
    result = ingest_otlp_json(_payload(), content=ContentMode.DIGEST)
    assert record_content_stored(result, capsule_id="x", actor_token_fp="ab12") is None
    assert not audit_file.exists()


def test_content_fields_stored_counts_the_digest_entries() -> None:
    full = ingest_otlp_json(_payload(), content=ContentMode.FULL)
    expected = sum(
        len(r.get(DIGESTS_RECORD_KEY) or {}) for r in (*full.model_calls, *full.tool_calls)
    )
    assert expected > 0
    assert content_fields_stored(full) == expected
    assert content_fields_stored(ingest_otlp_json(_payload(), content=ContentMode.DIGEST)) == 0


def test_an_audit_append_failure_is_logged_not_raised(
    audit_file: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from novafabric.serve import audit

    def broken(**_: Any) -> dict[str, Any]:
        raise OSError("read-only file system")

    monkeypatch.setattr(audit, "append", broken)
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    result = ingest_otlp_json(_payload())
    with caplog.at_level(logging.WARNING):
        assert record_content_stored(result, capsule_id="x", actor_token_fp="ab12") is None
    assert any(CONTENT_STORED_ACTION in r.getMessage() for r in caplog.records)


def test_a_log_that_is_a_link_is_logged_not_raised(
    audit_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    (tmp_path / "elsewhere.jsonl").touch()
    audit_file.symlink_to(tmp_path / "elsewhere.jsonl")
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    result = ingest_otlp_json(_payload())
    with caplog.at_level(logging.WARNING):
        assert record_content_stored(result, capsule_id="x", actor_token_fp="ab12") is None
    assert any(CONTENT_STORED_ACTION in r.getMessage() for r in caplog.records)
    assert (tmp_path / "elsewhere.jsonl").read_text() == ""


# ── the start-up warning ────────────────────────────────────────────────────


@pytest.mark.parametrize("level", PAYLOAD_LEVELS)
def test_a_payload_level_warns_once(
    level: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    with caplog.at_level(logging.WARNING):
        assert warn_if_ingest_stores_content() is True
    (record,) = [r for r in caplog.records if "OTLP trace ingest" in r.getMessage()]
    assert record.levelno == logging.WARNING
    message = record.getMessage()
    assert f"NOVA_CAPTURE_LEVEL={level}" in message
    assert "store message content" in message
    assert "unset NOVA_CAPTURE_LEVEL" in message and "restart nova serve" in message


@pytest.mark.parametrize("level", [None, "standard", "minimal"])
def test_a_default_level_does_not_warn(
    level: str | None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    if level is not None:
        monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    with caplog.at_level(logging.WARNING):
        assert warn_if_ingest_stores_content() is False
    assert not [r for r in caplog.records if "OTLP trace ingest" in r.getMessage()]


@pytest.mark.parametrize(("level", "warned"), [("forensic", True), (None, False)])
def test_serve_start_warns_only_at_a_payload_level(
    level: str | None,
    warned: bool,
    capsule_base: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from fastapi.testclient import TestClient

    if level is not None:
        monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    app = _app(capsule_base, tmp_path)
    with caplog.at_level(logging.WARNING):
        with TestClient(app):  # entering runs the app lifespan, i.e. server start
            pass
    hits = [
        r
        for r in caplog.records
        if r.levelno == logging.WARNING and "OTLP trace ingest" in r.getMessage()
    ]
    assert len(hits) == (1 if warned else 0)
    assert VALID_TOKEN not in caplog.text


# ── upgrade: earlier ingests are listed, never modified ─────────────────────


def _recipe() -> str:
    """The shell listing from the user guide's upgrade paragraph."""
    text = (REPO_ROOT / "docs" / "user-guide.md").read_text(encoding="utf-8")
    start = text.index("**Upgrading: capsules ingested before this default.**")
    block = re.search(r"```bash\n(.*?)```", text[start:], re.S)
    assert block is not None
    return block.group(1)


def _pre_gate_ingests(base: Path) -> list[str]:
    """The recipe's rule in Python: ``otel-import`` capsules with no ``otlp.content``."""
    listed = []
    for manifest_path in sorted(base.glob("*/capsule.yaml")):
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        metadata = manifest.get("metadata") or {}
        if manifest.get("capture_mode") == "otel-import" and "otlp.content" not in metadata:
            listed.append(manifest_path.parent.name)
    return listed


def _tree_digest(base: Path) -> dict[str, str]:
    return {
        str(p.relative_to(base)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(base.rglob("*"))
        if p.is_file()
    }


@pytest.fixture
def mixed_store(capsule_base: Path) -> dict[str, Path]:
    """A pre-gate ingest capsule, two post-gate ones, and a native capsule."""
    pre = ingest_otlp_json(_payload(), content=ContentMode.FULL)
    pre.content_mode = None  # the manifest shape before the content default
    old = write_ingest_capsule(pre, capsule_base)
    digest = write_ingest_capsule(ingest_otlp_json(_payload()), capsule_base)
    full = write_ingest_capsule(
        ingest_otlp_json(_payload(), content=ContentMode.FULL), capsule_base
    )
    native = capsule_base / "01NATIVECAPTURE0000000000"
    native.mkdir()
    (native / "capsule.yaml").write_text(
        yaml.dump({"capture_mode": "cli-wrapper", "metadata": {}}), encoding="utf-8"
    )
    return {"old": old, "digest": digest, "full": full, "native": native}


def test_the_store_has_the_expected_shapes(mixed_store: dict[str, Path]) -> None:
    def metadata(name: str) -> dict[str, Any]:
        manifest = yaml.safe_load((mixed_store[name] / "capsule.yaml").read_text())
        meta: dict[str, Any] = manifest["metadata"]
        assert manifest["capture_mode"] == "otel-import"
        return meta

    assert "otlp.content" not in metadata("old")
    assert C1 in (mixed_store["old"] / "model-calls.jsonl").read_text()
    assert metadata("digest")["otlp.content"] == "digest"
    assert metadata("full")["otlp.content"] == "full"


def test_the_listing_rule_finds_only_the_pre_gate_capsule(
    capsule_base: Path, mixed_store: dict[str, Path]
) -> None:
    before = _tree_digest(capsule_base)
    assert _pre_gate_ingests(capsule_base) == [mixed_store["old"].name]
    assert _tree_digest(capsule_base) == before


def test_the_documented_recipe_lists_only_the_pre_gate_capsule(
    capsule_base: Path, mixed_store: dict[str, Path]
) -> None:
    bash = shutil.which("bash")
    if bash is None or shutil.which("grep") is None or shutil.which("xargs") is None:
        pytest.skip("bash, grep and xargs are needed to run the shell recipe")
    recipe = _recipe()
    assert "otel-import" in recipe and "otlp.content:" in recipe
    before = _tree_digest(capsule_base)
    env = {**os.environ, "NOVAFABRIC_CAPSULE_DIR": str(capsule_base)}
    # The exit status is not asserted: ``grep -L`` reports it differently across
    # grep versions. What the recipe prints is the contract.
    proc = subprocess.run(
        [bash, "-c", recipe],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    listed = [Path(line).parent.name for line in proc.stdout.splitlines() if line]
    assert listed == [mixed_store["old"].name], proc.stderr
    assert _tree_digest(capsule_base) == before


def _flat(text: str) -> str:
    return " ".join(text.split())


def _changelog_section_with(phrase: str) -> str:
    """The CHANGELOG section (``## [...]`` to the next one) that contains ``phrase``.

    Not just ``[Unreleased]``: a release moves its entries under the version heading,
    and the claim must still be found there. A pending ``changelog.d`` fragment counts as
    a section too, so the claim holds before the fold and after it. Fails when no section
    contains it.
    """
    sections = [_flat(part) for part in changelog_sections(REPO_ROOT)]
    found = [section for section in sections if phrase in section]
    assert found, f"no CHANGELOG section says {phrase!r}"
    return found[0]


def _otlp_guide_section() -> str:
    guide = (REPO_ROOT / "docs" / "user-guide.md").read_text(encoding="utf-8")
    start = guide.index("### Seal an OTLP trace export as evidence")
    return _flat(guide[start : guide.index("\n### ", start + 1)])


def _architecture() -> str:
    path = REPO_ROOT / "docs" / "architecture" / "otlp-ingest.md"
    return _flat(path.read_text(encoding="utf-8"))


def test_the_changelog_and_docs_say_earlier_ingests_are_not_modified() -> None:
    changelog = _changelog_section_with("capsules ingested earlier are not modified")
    assert CONTENT_STORED_ACTION in changelog

    section = _otlp_guide_section()
    assert "Capsules ingested earlier are not modified" in section
    assert CONTENT_STORED_ACTION in section

    assert "Capsules ingested earlier are not modified." in _architecture()


def test_the_docs_state_that_a_digest_is_an_equality_oracle() -> None:
    for text in (_otlp_guide_section(), _architecture()):
        assert "A digest is an equality oracle." in text
        assert "can confirm a guess" in text
        assert "Digests are per installation and cannot be compared across installations." in text
