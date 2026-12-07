"""MCP 2026-07-28 handling of the read-only evidence server (issue #244).

That revision has no ``initialize`` handshake: every request carries its protocol
version and client capabilities in ``params._meta`` and is accepted or rejected
on its own. The server is *dual-era*: it also keeps serving the handshake
revisions, which ``test_protocol.py`` covers.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from novafabric.mcp.evidence_server import (
    HANDSHAKE_PROTOCOL_VERSIONS,
    INVALID_PARAMS,
    METHOD_NOT_FOUND,
    MODERN_PROTOCOL_VERSIONS,
    SERVER_NOT_INITIALIZED,
    SUPPORTED_PROTOCOL_VERSIONS,
    TOOLS,
    UNSUPPORTED_PROTOCOL_VERSION,
    EvidenceServer,
)
from novafabric.mcp.evidence_tools import EvidenceScope

from .conftest import write_capsule

VERSION_KEY = "io.modelcontextprotocol/protocolVersion"
CAPABILITIES_KEY = "io.modelcontextprotocol/clientCapabilities"
SERVER_INFO_KEY = "io.modelcontextprotocol/serverInfo"
MODERN = "2026-07-28"


def _meta(version: object = MODERN, capabilities: object = None) -> dict[str, Any]:
    return {VERSION_KEY: version, CAPABILITIES_KEY: {} if capabilities is None else capabilities}


def _rpc(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        message["params"] = params
    return message


def _modern(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    return _rpc(method, {**(params or {}), "_meta": _meta()})


@pytest.fixture
def server(runs: Path) -> EvidenceServer:
    write_capsule(runs, "r1")
    return EvidenceServer(EvidenceScope.from_paths([runs]))


def _result(server: EvidenceServer, message: dict[str, Any]) -> dict[str, Any]:
    response = server.handle_message(message)
    assert response is not None and "result" in response, response
    return response["result"]


def _error(server: EvidenceServer, message: dict[str, Any]) -> dict[str, Any]:
    response = server.handle_message(message)
    assert response is not None and "error" in response, response
    return response["error"]


def _assert_modern_result(result: dict[str, Any]) -> None:
    assert result["resultType"] == "complete"
    info = result["_meta"][SERVER_INFO_KEY]
    assert info["name"] == "novafabric-evidence"
    assert info["version"]


def test_the_version_lists_are_what_the_server_says_they_are() -> None:
    assert MODERN_PROTOCOL_VERSIONS == (MODERN,)
    assert HANDSHAKE_PROTOCOL_VERSIONS == ("2025-11-25", "2025-06-18", "2025-03-26")
    assert SUPPORTED_PROTOCOL_VERSIONS == MODERN_PROTOCOL_VERSIONS + HANDSHAKE_PROTOCOL_VERSIONS


def test_discover_advertises_versions_and_capabilities(server: EvidenceServer) -> None:
    result = _result(server, _modern("server/discover"))
    _assert_modern_result(result)
    # Only revisions a client can put in ``_meta``; the older ones need ``initialize``.
    assert result["supportedVersions"] == [MODERN]
    assert result["capabilities"] == {"tools": {"listChanged": False}}
    assert "Read-only" in result["instructions"] or "read-only" in result["instructions"]
    assert result["ttlMs"] == 0
    assert result["cacheScope"] == "private"


def test_tools_list_needs_no_handshake(server: EvidenceServer) -> None:
    result = _result(server, _modern("tools/list"))
    _assert_modern_result(result)
    assert result["tools"] == TOOLS
    assert result["ttlMs"] == 0
    assert result["cacheScope"] == "private"


def test_a_tool_call_needs_no_handshake(server: EvidenceServer) -> None:
    result = _result(server, _modern("tools/call", {"name": "list_capsules"}))
    _assert_modern_result(result)
    assert result["isError"] is False
    assert result["structuredContent"]["count"] == 1
    assert "ttlMs" not in result  # a tool result is not cacheable


def test_a_tool_refusal_is_a_complete_result(server: EvidenceServer) -> None:
    message = _modern(
        "tools/call", {"name": "verify_capsule", "arguments": {"capsule": "../r1"}}
    )
    result = _result(server, message)
    _assert_modern_result(result)
    assert result["isError"] is True
    assert result["structuredContent"]["error"]["code"] == "invalid_argument"


def test_unknown_tool_is_a_protocol_error(server: EvidenceServer) -> None:
    assert _error(server, _modern("tools/call", {"name": "delete"}))["code"] == INVALID_PARAMS


@pytest.mark.parametrize(
    ("params", "names"),
    [
        (None, [VERSION_KEY, CAPABILITIES_KEY]),
        ({}, [VERSION_KEY, CAPABILITIES_KEY]),
        ({"_meta": "x"}, [VERSION_KEY, CAPABILITIES_KEY]),
        ({"_meta": {VERSION_KEY: MODERN}}, [CAPABILITIES_KEY]),
        ({"_meta": {CAPABILITIES_KEY: {}}}, [VERSION_KEY]),
        ({"_meta": {VERSION_KEY: 20260728, CAPABILITIES_KEY: {}}}, [VERSION_KEY]),
        ({"_meta": {VERSION_KEY: MODERN, CAPABILITIES_KEY: []}}, [CAPABILITIES_KEY]),
    ],
)
def test_a_malformed_envelope_is_invalid_params(
    server: EvidenceServer, params: dict[str, Any] | None, names: list[str]
) -> None:
    error = _error(server, _rpc("server/discover", params))
    assert error["code"] == INVALID_PARAMS
    for name in names:
        assert name in error["message"]


@pytest.mark.parametrize("method", ["tools/list", "tools/call"])
@pytest.mark.parametrize("key", [VERSION_KEY, CAPABILITIES_KEY])
def test_half_an_envelope_is_never_served_as_a_handshake_request(
    server: EvidenceServer, method: str, key: str
) -> None:
    _result(server, _rpc("initialize", {"protocolVersion": "2025-11-25"}))
    value: object = MODERN if key == VERSION_KEY else {}
    message = _rpc(method, {"name": "list_capsules", "_meta": {key: value}})
    assert _error(server, message)["code"] == INVALID_PARAMS


@pytest.mark.parametrize("version", ["2099-01-01", "2025-11-25", "", "DRAFT-2026-v1"])
def test_an_unsupported_version_names_the_supported_ones(
    server: EvidenceServer, version: str
) -> None:
    for method in ("server/discover", "tools/list"):
        error = _error(server, _rpc(method, {"_meta": _meta(version)}))
        assert error["code"] == UNSUPPORTED_PROTOCOL_VERSION == -32022
        assert error["data"] == {"supported": [MODERN], "requested": version}


def test_the_echoed_version_is_bounded(server: EvidenceServer) -> None:
    error = _error(server, _rpc("tools/list", {"_meta": _meta("9" * 100_000)}))
    assert error["data"]["requested"] == "9" * 64


@pytest.mark.parametrize(
    "method",
    ["ping", "subscriptions/listen", "resources/list", "prompts/list", "logging/setLevel"],
)
def test_methods_this_server_does_not_offer_are_not_found(
    server: EvidenceServer, method: str
) -> None:
    assert _error(server, _modern(method))["code"] == METHOD_NOT_FOUND


def test_client_info_and_extra_meta_are_accepted(server: EvidenceServer) -> None:
    meta = {
        **_meta(capabilities={"elicitation": {}}),
        "io.modelcontextprotocol/clientInfo": {"name": "x", "version": "1"},
        "progressToken": 7,
    }
    _result(server, _rpc("tools/list", {"_meta": meta}))


def test_a_modern_request_leaves_no_session_state(server: EvidenceServer) -> None:
    _result(server, _modern("server/discover"))
    _result(server, _modern("tools/call", {"name": "list_capsules"}))
    assert server.protocol_version is None
    assert _error(server, _rpc("tools/list"))["code"] == SERVER_NOT_INITIALIZED


def test_both_eras_are_served_by_one_process(server: EvidenceServer) -> None:
    _result(server, _rpc("initialize", {"protocolVersion": "2025-03-26"}))
    modern = _result(server, _modern("tools/call", {"name": "list_capsules"}))
    assert "structuredContent" in modern  # its own revision, not the handshake's
    legacy = _result(server, _rpc("tools/call", {"name": "list_capsules"}))
    assert set(legacy) == {"content", "isError"}
    assert server.protocol_version == "2025-03-26"


def test_handshake_results_gain_no_modern_fields(server: EvidenceServer) -> None:
    init = _result(server, _rpc("initialize", {"protocolVersion": "2025-11-25"}))
    assert set(init) == {"protocolVersion", "capabilities", "serverInfo", "instructions"}
    assert set(_result(server, _rpc("tools/list"))) == {"tools"}
    # A handshake request may carry its own ``_meta``, such as a progress token.
    message = _rpc("tools/call", {"name": "list_capsules", "_meta": {"progressToken": 1}})
    assert set(_result(server, message)) == {"content", "isError", "structuredContent"}
    assert _result(server, _rpc("ping")) == {}


def test_initialize_is_a_handshake_even_with_a_modern_envelope(server: EvidenceServer) -> None:
    message = _rpc("initialize", {"protocolVersion": MODERN, "_meta": _meta()})
    result = _result(server, message)
    assert result["protocolVersion"] == "2025-11-25"
    assert "resultType" not in result
