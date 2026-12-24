"""The NOVA_* settings the operator guide documents reach the Compose service.

They were documented for the bundled stack, but the ``nova`` service did not pass them on: a
value in ``.env`` changed nothing.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[2]
SETTINGS = {
    "NOVA_MODE": "dashboard",
    "NOVA_PORT": "4321",
    "NOVA_WORKERS": "1",
    "NOVA_DB_REVISION": "head",
}


def _nova(**env: str) -> dict[str, Any]:
    """The ``nova`` service with ``${VAR}``, ``${VAR:-default}`` and ``${VAR:?…}`` filled in."""
    text = (REPO / "deploy" / "docker" / "docker-compose.yml").read_text(encoding="utf-8")
    service = yaml.safe_load(text)["services"]["nova"]

    def fill(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: fill(v) for k, v in value.items()}
        if isinstance(value, list):
            return [fill(v) for v in value]
        if not isinstance(value, str):
            return value
        return re.sub(
            r"\$\{(\w+)(?::-([^${}]*))?[^{}]*\}",
            lambda m: env.get(m[1]) or m[2] or "",
            value,
        )

    filled: dict[str, Any] = fill(service)
    return filled


def test_without_settings_the_stack_is_what_it_was() -> None:
    nova = _nova()
    assert {k: nova["environment"][k] for k in SETTINGS} == SETTINGS
    assert nova["ports"] == ["127.0.0.1:4321:4321"]


def test_the_settings_reach_the_container() -> None:
    given = {"NOVA_MODE": "server", "NOVA_PORT": "7433", "NOVA_WORKERS": "2",
             "NOVA_DB_REVISION": "p0009"}
    nova = _nova(**given)
    assert {k: nova["environment"][k] for k in SETTINGS} == given
    # Host side unchanged, loopback only; container side and healthcheck follow NOVA_PORT.
    assert nova["ports"] == ["127.0.0.1:4321:7433"]
    assert "http://localhost:7433/livez" in " ".join(nova["healthcheck"]["test"])
