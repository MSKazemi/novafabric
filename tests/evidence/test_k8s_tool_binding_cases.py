"""Made-up MCP tool calls and audit evidence: refused, unknown and mismatched cases.

The cases are in ``CASES`` and can be read without this file. Those of two tenants are in
``test_k8s_tool_binding.py``.
"""

from __future__ import annotations

import asyncio
import json
import sys
import types
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from jsonschema import Draft202012Validator

from novafabric.capture._content_policy import ContentRetention, RunContentPolicy
from novafabric.capture._tool_content_projection import apply_tool_content_policy
from novafabric.capture.capsule import CapsuleWriter
from novafabric.evidence.k8s_audit import derive_k8s_audit_evidence
from novafabric.evidence.k8s_tool_binding import BindingReport, bind_tool_calls_to_k8s_audit
from novafabric.evidence.signing import LocalSigner, generate_keypair

ROOT = Path(__file__).parents[2]
FIXTURE: dict[str, Any] = json.loads(
    (ROOT / "tests/fixtures/mcp_k8s_correlation/cases.json").read_text(encoding="utf-8")
)
CASES: dict[str, dict[str, Any]] = {case["name"]: case for case in FIXTURE["cases"]}
CONTROL = CASES["read-allowed"]
SCHEMA = ROOT / "src/novafabric/schemas/tool-call.schema.json"


def _bind(tmp_path: Path, case: dict[str, Any], capsule: Path | None = None) -> BindingReport:
    if capsule is None:
        capsule = tmp_path / "capsule"
        capsule.mkdir()
        (capsule / "tool-calls.jsonl").write_text(
            "".join(json.dumps(call) + "\n" for call in case["tool_calls"]), encoding="utf-8"
        )
    audit, otlp = tmp_path / "audit.jsonl", tmp_path / "otlp.json"
    audit.write_text(
        "".join(json.dumps(event) + "\n" for event in case["audit_events"]), encoding="utf-8"
    )
    otlp.write_text(
        json.dumps({"resourceSpans": [{"scopeSpans": [{"spans": case["spans"]}]}]}),
        encoding="utf-8",
    )
    signer = LocalSigner(generate_keypair(tmp_path / "keys")[0])
    envelope = derive_k8s_audit_evidence(
        audit, namespaces=FIXTURE["namespaces"], otlp_trace=otlp, signer=signer
    )
    return bind_tool_calls_to_k8s_audit(
        capsule,
        envelope,
        trusted_public_key_pem=signer.public_pem,
        audit_log=audit,
        otlp_trace=otlp,
        expected_user=case["expected_user"],
    )


@pytest.mark.parametrize("name", list(CASES))
def test_a_case_is_reported_as_the_file_says(tmp_path: Path, name: str) -> None:
    case = CASES[name]
    report = _bind(tmp_path, case)

    assert len(report.calls) == len(case["expected"])
    for call, expected in zip(report.calls, case["expected"], strict=True):
        assert {key: getattr(call, key) for key in expected} == expected
        # Nothing is shown about a request that is not linked.
        assert bool(call.requests) is (call.correlation == "linked")


def test_the_calls_of_the_cases_are_valid_records() -> None:
    validator = Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8")))
    for name, case in CASES.items():
        for call in case["tool_calls"]:
            assert [error.message for error in validator.iter_errors(call)] == [], name


def test_only_calls_with_nothing_missing_are_allowed() -> None:
    allowed = {
        name
        for name, case in CASES.items()
        if any(expected["authorization"] == "allowed" for expected in case["expected"])
    }
    assert allowed == {
        "read-allowed",
        "tool-error-after-an-allowed-request",
        "http-span-of-something-else",
    }


# -- requests that cannot be placed in the trace -------------------------------------

CALL, SERVER, LOST, EXTRA = "1" * 16, "2" * 16, "9" * 16, "4" * 16
HTTP = {"key": "http.request.method", "value": {"stringValue": "DELETE"}}
REFUSED = CASES["refused-request-whose-parent-span-is-missing"]
REFUSED_ID = REFUSED["spans"][-1]["attributes"][0]


def _span(span_id: str, parent: str | None, *attributes: dict[str, Any]) -> dict[str, Any]:
    span = {"traceId": CONTROL["spans"][0]["traceId"], "spanId": span_id, "name": "s"}
    return {**span, "attributes": list(attributes), **({"parentSpanId": parent} if parent else {})}


def _below(top: str, levels: int, request: dict[str, Any]) -> list[dict[str, Any]]:
    """A request *levels* spans below *top*."""
    ids = [top, *(f"{n:016x}" for n in range(0xA00, 0xA00 + levels - 1)), EXTRA]
    spans = [_span(ids[n], ids[n - 1]) for n in range(1, levels)]
    return [*spans, _span(EXTRA, ids[-2], request)]


def _authorization(
    tmp_path: Path, extra: list[dict[str, Any]], call_parent: str | None = None
) -> tuple[str, list[str]]:
    call, *rest = REFUSED["spans"][:-1]
    if call_parent:
        call = {**call, "parentSpanId": call_parent}
    (result,) = _bind(tmp_path, {**REFUSED, "spans": [call, *rest, *extra]}).calls
    return result.authorization, result.reasons


@pytest.mark.parametrize("request_attribute", [HTTP, REFUSED_ID], ids=["http", "refused"])
@pytest.mark.parametrize(
    "shape",
    ["parent-missing", "no-parent", "two-parents", "cycle", "too-deep", "another-root"],
)
def test_a_request_that_cannot_be_placed_blocks_allowed(
    tmp_path: Path, shape: str, request_attribute: dict[str, Any]
) -> None:
    extra = {
        "parent-missing": [_span(EXTRA, LOST, request_attribute)],
        "no-parent": [_span(EXTRA, None, request_attribute)],
        "two-parents": [
            _span(LOST, SERVER),
            _span(LOST, CALL),
            _span(EXTRA, LOST, request_attribute),
        ],
        "cycle": [_span(LOST, EXTRA), _span(EXTRA, LOST, request_attribute)],
        "too-deep": _below(SERVER, 140, request_attribute),
        "another-root": [_span(LOST, None), _span(EXTRA, LOST, request_attribute)],
    }[shape]
    assert _authorization(tmp_path, extra) == ("unknown", ["request_not_placed"])


@pytest.mark.parametrize("request_attribute", [HTTP, REFUSED_ID], ids=["http", "refused"])
@pytest.mark.parametrize("root_exported", [True, False])
def test_a_request_beside_the_call_changes_nothing(
    tmp_path: Path, root_exported: bool, request_attribute: dict[str, Any]
) -> None:
    """The agent's own request, for example to its model: not one of the call."""
    root = [_span(LOST, None)] if root_exported else []
    extra = [*root, _span(EXTRA, LOST, request_attribute)]
    assert _authorization(tmp_path, extra, call_parent=LOST) == ("allowed", [])


def test_the_http_request_that_started_the_agent_changes_nothing(tmp_path: Path) -> None:
    extra = [_span(LOST, None, HTTP)]
    assert _authorization(tmp_path, extra, call_parent=LOST) == ("allowed", [])


def test_a_request_beside_the_call_does_not_hide_one_that_is_not_placed(tmp_path: Path) -> None:
    extra = [_span(LOST, None), _span(EXTRA, LOST, HTTP), _span("5" * 16, "6" * 16, REFUSED_ID)]
    assert _authorization(tmp_path, extra, call_parent=LOST) == ("unknown", ["request_not_placed"])


def test_a_request_in_another_trace_changes_nothing(tmp_path: Path) -> None:
    extra = [{**_span(EXTRA, LOST, HTTP), "traceId": "a" * 32}]
    assert _authorization(tmp_path, extra) == ("allowed", [])


def test_a_refused_call_stays_denied_beside_a_request_that_is_not_placed(tmp_path: Path) -> None:
    case = CASES["refused-but-the-tool-reports-success"]
    case = {**case, "spans": [*case["spans"], _span(EXTRA, LOST, HTTP)]}
    (call,) = _bind(tmp_path, case).calls
    assert (call.authorization, call.reasons) == ("denied", ["request_not_placed"])


# -- records that do not hold the trace context ---------------------------------------


def _assert_no_link(report: BindingReport) -> None:
    (call,) = report.calls
    assert (call.correlation, call.identity, call.authorization) == ("unknown",) * 3
    assert (call.api_user, call.reasons) == (None, ["no_trace_context"])


def test_a_record_whose_request_was_withheld_links_nothing(tmp_path: Path) -> None:
    (call,) = CONTROL["tool_calls"]
    stored, _ = apply_tool_content_policy(call, RunContentPolicy(ContentRetention.MINIMIZED))

    _assert_no_link(_bind(tmp_path, {**CONTROL, "tool_calls": [stored]}))


class _Session:
    """Stands in for ``mcp.client.session.ClientSession``."""

    server_name = "openshift"
    server_version = "synthetic"
    sent: list[Any] = []

    async def call_tool(
        self, name: str, arguments: dict[str, Any] | None = None, *, meta: Any = None
    ) -> Any:
        self.sent.append(meta)
        return types.SimpleNamespace(content=[], isError=False)


def test_a_call_recorded_by_the_sdk_hook_links_nothing(tmp_path: Path) -> None:
    """The hook does not record the trace context that the client sent."""
    from novafabric.capture.hooks._mcp import MCPHook

    params = CONTROL["tool_calls"][0]["mcp"]["envelope"]["params"]
    session_module: Any = types.ModuleType("mcp.client.session")
    session_module.ClientSession = _Session
    client: Any = types.ModuleType("mcp.client")
    client.session = session_module
    package: Any = types.ModuleType("mcp")
    package.client = client
    run_id = "01JZZZZZZZZZZZZZZZZZZZZZ99"
    writer = CapsuleWriter(run_id=run_id, base_dir=tmp_path)
    writer.open()
    hook = MCPHook(writer=writer, parent_span_id="f" * 16)
    modules = {"mcp": package, "mcp.client": client, "mcp.client.session": session_module}
    _Session.sent.clear()
    with patch.dict(sys.modules, modules):
        hook.install()
        try:
            asyncio.run(
                _Session().call_tool(params["name"], params["arguments"], meta=params["_meta"])
            )
        finally:
            hook.uninstall()

    assert _Session.sent == [params["_meta"]]
    _assert_no_link(_bind(tmp_path, CONTROL, capsule=tmp_path / run_id))
