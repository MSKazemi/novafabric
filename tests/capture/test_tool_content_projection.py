"""Tool-call records and the run's content policy.

A writer with no policy, which is every entry point today, stores what it stored
before at every capture level: the records of each tool surface are compared with
``tests/fixtures/tool-content/legacy.json``, with clocks and generated ids masked.

Under a minimized policy no argument, result, envelope or error text is stored
anywhere; a full policy with a key stores the record as before with keyed
commitments beside it; without a usable key neither content nor commitment is
stored, and the workload runs on.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from capture import _tool_surfaces as surfaces
from novafabric.capture import _tool_codec as codec
from novafabric.capture import _tool_content_projection as projection
from novafabric.capture._content_policy import (
    REASON_KEY_INSECURE,
    REASON_KEY_MALFORMED,
    REASON_KEY_MISSING,
    REASON_KEY_REVOKED,
    RunContentPolicy,
    resolve_run_content_policy,
)
from novafabric.capture._content_projection import (
    REASON_PROJECTION_FAILED,
    WITHHELD_TEXT,
)
from novafabric.capture._tool_content_projection import apply_tool_content_policy
from novafabric.capture.content_digest import (
    KEY_FILE_NAME,
    digest_key_id,
    load_or_create_digest_key,
)
from novafabric.capture.hooks import uninstall_all
from novafabric.capture.spool_sink import emit_call_events_from_capsule

REPO = Path(__file__).resolve().parents[2]
#: Written on every MCP tool call since after ``legacy.json`` was recorded, whatever the
#: policy: ``unknown`` says that the recorder looked and no listing told it the definition,
#: which an older record without the field does not say. It holds no content.
ADDED_SINCE = {codec.MCP_TOOL_DEFINITION_EXT: "unknown"}
LEGACY = json.loads(
    (REPO / "tests" / "fixtures" / "tool-content" / "legacy.json").read_text(encoding="utf-8")
)
_SCHEMA = json.loads(
    (REPO / "src/novafabric/schemas/tool-call.schema.json").read_text(encoding="utf-8")
)
_HEX64 = re.compile(r"^[0-9A-F]{64}$")
#: Built here so that no scanner reads this file as holding a key.
SECRET = "sk-ant-api03-" + "Ab1_" * 10


@pytest.fixture(autouse=True)
def _clean_hooks() -> Iterator[None]:
    uninstall_all()
    yield
    uninstall_all()


def _without_what_was_added(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*records* as the recorder of ``legacy.json`` wrote them, after checking the additions."""
    for record in records:
        extensions = record.get("extensions", {})
        added = {key: extensions.pop(key) for key in ADDED_SINCE if key in extensions}
        assert added == (ADDED_SINCE if record.get("transport") == "mcp" else {})
        if added and not extensions:
            del record["extensions"]
    return records


@pytest.mark.parametrize("level", surfaces.LEVELS)
@pytest.mark.parametrize("surface", surfaces.SURFACES)
def test_without_a_policy_every_surface_stores_what_it_stored_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, surface: str, level: str
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)

    capsule = surfaces.SURFACES[surface](tmp_path, surfaces.writers())

    stored = _without_what_was_added(surfaces.masked(surfaces.tool_records(capsule)))
    # Serialised, so that a reordered key counts as a change too.
    assert json.dumps(stored) == json.dumps(LEGACY[f"{surface}@{level}"])


# ── minimized and full ───────────────────────────────────────────────────────


@pytest.fixture
def key_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "keyhome"
    load_or_create_digest_key(directory)
    return directory


def _policy(key_dir: Path, level: str, **kwargs: Any) -> RunContentPolicy:
    return resolve_run_content_policy(preview=True, level=level, key_dir=key_dir, **kwargs)


def _secret_shaped(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("ARG", "RESULT", "ERROR"):
        monkeypatch.setattr(surfaces, name, f"{SECRET}{name}")


def _canaries() -> list[str]:
    return [surfaces.ARG, surfaces.RESULT, surfaces.ERROR]


def _leaked(blob: bytes) -> list[str]:
    """Canaries in *blob*, as text or as a plain hash of the text."""
    return [
        value for value in _canaries()
        if any(
            form in blob
            for form in (value.encode(), hashlib.sha256(value.encode()).hexdigest().encode())
        )
    ]


def _capsule_bytes(capsule: Path) -> bytes:
    return b"\n".join(
        str(p.relative_to(capsule)).encode() + b"\n" + p.read_bytes()
        for p in sorted(capsule.rglob("*")) if p.is_file() and not p.is_symlink()
    )


class _SpoolSink:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def emit_event(self, **kwargs: Any) -> None:
        self.events.append(kwargs)


def _spool_bytes(capsule: Path) -> bytes:
    sink = _SpoolSink()
    emit_call_events_from_capsule(sink, capsule, run_id="r", agent_id="a")  # type: ignore[arg-type]
    assert sink.events, "spool re-emission saw the calls"
    return json.dumps(sink.events).encode()


def _log_bytes(caplog: pytest.LogCaptureFixture) -> bytes:
    """What NovaFabric's own loggers said (a framework may log its tool's error itself)."""
    return "\n".join(
        f"{r.getMessage()} {r.__dict__!r}"
        for r in caplog.records if r.name.startswith("novafabric")
    ).encode()


def _tool_records_only(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in records if "tool_name" in r]


@pytest.mark.parametrize("canaries", ["ordinary", "secret-shaped"])
@pytest.mark.parametrize("env_level", ["standard", "forensic"])
@pytest.mark.parametrize("surface", surfaces.SURFACES)
def test_minimized_stores_no_argument_result_or_error_text_anywhere(
    tmp_path: Path, key_dir: Path, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture, surface: str, env_level: str, canaries: str,
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", env_level)
    if canaries == "secret-shaped":
        _secret_shaped(monkeypatch)

    with caplog.at_level(logging.DEBUG, logger="novafabric"):
        capsule = surfaces.SURFACES[surface](
            tmp_path, surfaces.writers(_policy(key_dir, "standard"))
        )

    assert _leaked(_capsule_bytes(capsule)) == []
    assert _leaked(_spool_bytes(capsule)) == []
    assert _leaked(_log_bytes(caplog)) == []
    records = surfaces.tool_records(capsule)
    assert len(records) == len(LEGACY[f"{surface}@{env_level}"])
    for record in records:
        extensions = record["extensions"]
        block = extensions[codec.CONTENT_EXT]
        assert block["content_stored"] is False and "omitted" not in block
        assert _HEX64.match(block["withheld_digest"])
        assert codec.ARGUMENTS_DIGEST_EXT not in extensions
        assert codec.RESULT_DIGEST_EXT not in extensions
        assert "payload_digest" not in record
    for record in _tool_records_only(records):
        jsonschema.validate(record, _SCHEMA)
        assert codec.is_withheld_tool_record(record)
        assert record["extensions"][codec.RESULT_CODEC_EXT] == codec.CODEC_NOT_SERVABLE
        assert (
            record["extensions"][codec.NOT_SERVABLE_REASON_EXT] == codec.WITHHELD_TOOL_REASON
        )
        assert "schema_validation" not in record
        if record.get("error"):
            assert record["error"]["message"] == WITHHELD_TEXT
        if "mcp" in record:
            assert record["mcp"]["envelope"] == {}
            assert record["mcp"]["response_envelope"] is None


@pytest.mark.parametrize("surface", surfaces.SURFACES)
def test_full_with_a_key_keeps_the_record_and_adds_commitments(
    tmp_path: Path, key_dir: Path, monkeypatch: pytest.MonkeyPatch, surface: str
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")

    capsule = surfaces.SURFACES[surface](
        tmp_path, surfaces.writers(_policy(key_dir, "forensic"))
    )

    stored = _without_what_was_added(surfaces.masked(surfaces.tool_records(capsule)))
    legacy = LEGACY[f"{surface}@forensic"]
    assert len(stored) == len(legacy)
    for record, before in zip(stored, legacy, strict=True):
        block = record["extensions"].pop(codec.CONTENT_EXT)
        if not record["extensions"] and "extensions" not in before:
            del record["extensions"]
        assert record == before
        assert block["content_stored"] is True and block["retention"] == "full"
        if "tool_name" in record:
            assert _HEX64.match(block["arguments_digest"])
            assert _HEX64.match(block["result_digest"])


def test_equal_content_commits_alike_and_changed_content_does_not(
    tmp_path: Path, key_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "standard")
    policy = _policy(key_dir, "standard")

    def blocks(name: str) -> list[dict[str, Any]]:
        capsule = surfaces.record_tool(tmp_path / name, surfaces.writers(policy))
        return [r["extensions"][codec.CONTENT_EXT] for r in surfaces.tool_records(capsule)]

    first, again = blocks("first"), blocks("again")
    monkeypatch.setattr(surfaces, "RESULT", "another result")
    changed = blocks("changed")

    assert first == again
    assert first[0]["result_digest"] != changed[0]["result_digest"]
    assert first[0]["arguments_digest"] == changed[0]["arguments_digest"]


# ── no usable key, or a projection that fails ────────────────────────────────


def _no_key(directory: Path) -> set[str]:
    directory.mkdir(parents=True, exist_ok=True)
    return set()


def _bad_length(directory: Path) -> set[str]:
    load_or_create_digest_key(directory)
    (directory / KEY_FILE_NAME).write_bytes(b"\x02" * 40)
    return set()


def _world_readable(directory: Path) -> set[str]:
    load_or_create_digest_key(directory)
    (directory / KEY_FILE_NAME).chmod(0o644)
    return set()


def _revoked(directory: Path) -> set[str]:
    return {digest_key_id(load_or_create_digest_key(directory))}


def _assert_omitted(capsule: Path, reason: str) -> None:
    assert _leaked(_capsule_bytes(capsule)) == []
    records = surfaces.tool_records(capsule)
    assert records
    for record in records:
        block = record["extensions"][codec.CONTENT_EXT]
        assert block["omitted"] == reason and block["key_id"] is None
        assert not {"arguments_digest", "result_digest", "withheld_digest"} & set(block)
    for record in _tool_records_only(records):
        jsonschema.validate(record, _SCHEMA)
        assert codec.is_withheld_tool_record(record)


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        (_no_key, REASON_KEY_MISSING),
        (_bad_length, REASON_KEY_MALFORMED),
        (_world_readable, REASON_KEY_INSECURE),
        (_revoked, REASON_KEY_REVOKED),
    ],
    ids=["missing", "corrupt", "insecure", "revoked"],
)
@pytest.mark.parametrize("level", ["standard", "forensic"])
def test_an_unusable_key_omits_content_and_commitments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, level: str,
    damage: Callable[[Path], set[str]], reason: str,
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    directory = tmp_path / "keyhome"
    revoked = damage(directory)
    policy = _policy(directory, level, revoked_key_ids=revoked)

    capsule = surfaces.record_tool(tmp_path / "run", surfaces.writers(policy))

    _assert_omitted(capsule, reason)


@pytest.mark.parametrize("surface", surfaces.SURFACES)
def test_a_projection_failure_omits_content_and_the_workload_continues(
    tmp_path: Path, key_dir: Path, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture, surface: str,
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")

    def broken(*_: Any) -> Any:
        raise ValueError(surfaces.ARG)

    monkeypatch.setattr(projection, "_project", broken)

    with caplog.at_level(logging.DEBUG, logger="novafabric"):
        capsule = surfaces.SURFACES[surface](
            tmp_path, surfaces.writers(_policy(key_dir, "forensic"))
        )

    _assert_omitted(capsule, REASON_PROJECTION_FAILED)
    assert _leaked(_log_bytes(caplog)) == []


@pytest.mark.parametrize("surface", surfaces.SURFACES)
def test_a_record_that_cannot_even_be_skeletonised_is_dropped_and_the_workload_continues(
    tmp_path: Path, key_dir: Path, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture, surface: str,
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")

    def broken(*_: Any) -> Any:
        raise ValueError(surfaces.ARG)

    monkeypatch.setattr(projection, "_project", broken)
    monkeypatch.setattr(projection, "_skeleton", broken)

    with caplog.at_level(logging.DEBUG, logger="novafabric"):
        # The producers assert that each tool returned or raised as it always does.
        capsule = surfaces.SURFACES[surface](
            tmp_path, surfaces.writers(_policy(key_dir, "forensic"))
        )

    assert surfaces.tool_records(capsule) == []
    assert _leaked(_capsule_bytes(capsule)) == []
    assert _leaked(_log_bytes(caplog)) == []


@pytest.mark.parametrize(
    ("endpoint", "kept"),
    [
        ("https://example.test:8443/v1/tools?q=ZQ-4471", "https://example.test:8443/v1/tools"),
        ("ZQ-4471 is the order to look up", None),
        ("/srv/ZQ-4471/socket", None),
        ("mailto:ZQ-4471@example.test", None),
    ],
)
def test_an_endpoint_is_kept_only_as_a_url_with_a_scheme_and_a_host(
    endpoint: str, kept: str | None, key_dir: Path
) -> None:
    record = {"tool_name": "lookup", "arguments": {}, "result": None, "endpoint": endpoint}

    projected, _ = apply_tool_content_policy(record, _policy(key_dir, "standard"))

    assert projected.get("endpoint") == kept
    assert "ZQ-4471" not in json.dumps(projected)


@pytest.mark.parametrize("level", ["minimal", "standard"])
def test_the_number_of_the_mcp_connection_is_kept(key_dir: Path, level: str) -> None:
    record = {
        "tool_name": "t",
        "arguments": {"q": "a question"},
        "extensions": {"io.novafabric.mcp_session": 2},
    }
    projected, _ = apply_tool_content_policy(record, _policy(key_dir, level))
    assert projected["extensions"]["io.novafabric.mcp_session"] == 2
    assert "a question" not in str(projected)
