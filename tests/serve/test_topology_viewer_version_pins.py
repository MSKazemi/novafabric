"""The topology viewer's copy of the server's versions.

The viewer (``packages/nova-dashboard``) warns when a server differs from what it was
built for. These tests fail when the server moves and the viewer's copy does not, which
would show the warning to every user of a matching wheel.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

SOURCE = (
    Path(__file__).resolve().parents[2] / "packages/nova-dashboard/src/api/serverCompat.ts"
).read_text(encoding="utf-8")


def _constant(name: str) -> str:
    found = re.search(rf"export const {name}[^=]*=\s*([^;]+);", SOURCE)
    assert found, f"{name} is not declared in serverCompat.ts"
    return found.group(1)


def _decoded_ids() -> set[str]:
    return set(re.findall(r'"([^"]+)"', _constant("DECODED_ADS_SCHEMA_IDS")))


def test_viewer_is_built_for_the_server_contract_major() -> None:
    from novafabric.serve.routers.version_contract import API_CONTRACT_VERSION

    assert _constant("BUILT_API_MAJOR") == API_CONTRACT_VERSION.split(".")[0]


def test_viewer_offers_the_server_stream_subprotocol() -> None:
    from novafabric.serve.topology import TDP_SUBPROTOCOL

    assert _constant("TDP_SUBPROTOCOL") == f'"{TDP_SUBPROTOCOL}"'


def test_server_sends_every_format_the_viewer_decodes() -> None:
    pytest.importorskip("pyarrow")
    from novafabric.serve.topology.ads_encoder import SCHEMA_IDS

    decoded = _decoded_ids()
    assert decoded, "the viewer's decoded-format list is empty"
    assert decoded <= set(SCHEMA_IDS.values())
