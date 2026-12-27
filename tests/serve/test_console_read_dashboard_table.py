"""Guard: the dashboard's table of read commands agrees with the server's registry.

The command form offers Run for the commands in
``ui/dashboard/src/components/dashboard/commands/consoleReadOperations.json``. Each entry
names the operation of the server (its slug) and, for each parameter the operation takes,
the form field that holds it. The server's side is ``OPERATIONS`` in
``novafabric.serve.console_read``.

The two are written by hand in two languages, so they can drift: an operation added on
the server has no Run button, and an entry for an operation the server dropped offers a
Run that can only fail. A parameter with another name is refused by the server
(``extra="forbid"``) or never sent. This test fails in each of these cases and names
the command.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from novafabric.serve.console_read import OPERATIONS

REPO_ROOT = Path(__file__).resolve().parents[2]
TABLE_JSON = REPO_ROOT / "ui/dashboard/src/components/dashboard/commands/consoleReadOperations.json"


def _dashboard_table() -> dict[str, dict[str, Any]]:
    data = json.loads(TABLE_JSON.read_text(encoding="utf-8"))
    assert isinstance(data, dict), "consoleReadOperations.json must be a JSON object"
    return data


#: Parameters the console's form has no field for: the API takes them.
API_ONLY = {
    "nova eval card verify": {"trusted_key"},
    "nova memory trace": {"also"},
    # The command takes these as key files.
    "nova ledger verify": {"public_key", "root_public_key"},
}


#: Operations the console's form offers no Run for, with the reason: only the API has them.
NO_FORM = {
    # It needs anchors the caller pins, and the form's --anchor field names key files.
    "nova trust-path verify",
}


def _server_table() -> dict[str, dict[str, Any]]:
    """The same facts from the server: command -> its slug and parameter names."""
    return {
        operation.command: {
            "slug": operation.slug,
            "params": sorted(
                set(operation.params.model_fields) - API_ONLY.get(operation.command, set())
            ),
        }
        for operation in OPERATIONS.values()
        if operation.command not in NO_FORM
    }


def differences(
    dashboard: Mapping[str, Mapping[str, Any]], server: Mapping[str, Mapping[str, Any]]
) -> list[str]:
    """Every way the two tables disagree, one sentence each. Empty when they agree."""
    found: list[str] = []
    for command in sorted(set(server) - set(dashboard)):
        found.append(f"{command}: the server has this operation, the dashboard table does not")
    for command in sorted(set(dashboard) - set(server)):
        found.append(f"{command}: the dashboard table has this entry, the server has no operation")
    for command in sorted(set(dashboard) & set(server)):
        entry, operation = dashboard[command], server[command]
        if entry.get("slug") != operation["slug"]:
            found.append(
                f"{command}: slug {entry.get('slug')!r} in the dashboard, "
                f"{operation['slug']!r} on the server"
            )
        params = sorted(entry.get("params", {}))
        if params != list(operation["params"]):
            found.append(
                f"{command}: parameters {params} in the dashboard, "
                f"{list(operation['params'])} on the server"
            )
    return found


def test_the_dashboard_table_and_the_server_registry_agree() -> None:
    found = differences(_dashboard_table(), _server_table())
    assert found == [], "\n".join(found)


def test_the_server_registry_is_not_empty() -> None:
    # An empty registry would make the comparison pass against an empty table.
    assert len(_server_table()) >= 12
    assert len(_dashboard_table()) >= 12


def test_each_api_only_parameter_is_one_of_its_operation() -> None:
    taken = {op.command: set(op.params.model_fields) for op in OPERATIONS.values()}
    for command, params in API_ONLY.items():
        assert params <= taken[command], command


def test_each_operation_without_a_form_is_one_the_server_has() -> None:
    assert NO_FORM <= {operation.command for operation in OPERATIONS.values()}
    assert not NO_FORM & set(_dashboard_table())


def test_an_operation_on_the_server_only_is_reported() -> None:
    server = _server_table()
    dashboard = dict(_dashboard_table())
    removed = sorted(dashboard)[0]
    del dashboard[removed]
    assert differences(dashboard, server) == [
        f"{removed}: the server has this operation, the dashboard table does not"
    ]


def test_an_entry_in_the_dashboard_only_is_reported() -> None:
    server = dict(_server_table())
    dashboard = _dashboard_table()
    removed = sorted(server)[0]
    del server[removed]
    assert differences(dashboard, server) == [
        f"{removed}: the dashboard table has this entry, the server has no operation"
    ]


def test_another_slug_or_parameter_name_is_reported() -> None:
    server = _server_table()
    dashboard = {name: dict(entry) for name, entry in _dashboard_table().items()}
    dashboard["nova pricing show"] = {
        **dashboard["nova pricing show"],
        "slug": "pricing",
        "params": {"model": "model-id"},
    }
    found = differences(dashboard, server)
    assert len(found) == 2
    assert "slug 'pricing' in the dashboard, 'pricing-show' on the server" in found[0]
    assert "parameters ['model'] in the dashboard, ['at', 'model_id'] on the server" in found[1]


#: Commands that print that JSON with no switch.
PRINTS_JSON = {
    "nova trend",
    "nova eval card show",
    "nova eval score config get",
    "nova kg query",
}


def test_each_entry_names_the_switch_that_makes_the_terminal_print_the_same() -> None:
    # The form shows the terminal command of the same result; without a switch it would
    # show the command that prints a table, which is not what Run returns.
    for command, entry in _dashboard_table().items():
        same = entry.get("sameAsCli")
        if command in PRINTS_JSON:
            assert same == {}, f"{command}: it prints JSON by itself"
            continue
        assert isinstance(same, dict) and same, f"{command}: sameAsCli is missing or empty"
