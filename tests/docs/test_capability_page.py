"""``docs/capabilities.md`` lists every ``nova`` command and matches its sources.

The page is rendered by ``scripts/gen_capability_page.py`` from the CLI itself, the
dashboard's parity registry, the two OpenAPI documents and the reviewed table of
server operations. A new command, route or label fails here until the page is
regenerated.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import re
from functools import lru_cache
from pathlib import Path
from types import ModuleType

import yaml

from novafabric.cli.introspect import command_paths, walk_commands

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "gen_capability_page.py"
PAGE = ROOT / "docs" / "capabilities.md"
OPENAPI = {"serve": "openapi-dashboard.yaml", "server": "openapi.yaml"}
METHODS = ("get", "post", "put", "patch", "delete")


@lru_cache(maxsize=1)
def _generator() -> ModuleType:
    spec = importlib.util.spec_from_file_location("gen_capability_page", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _commands() -> set[str]:
    return {path.removeprefix("nova ") for path in command_paths()}


def _listed() -> list[str]:
    """The commands that have a row in a family table."""
    return re.findall(r"^\| `nova ([a-z0-9 -]+)` \|", PAGE.read_text(encoding="utf-8"), re.M)


def test_the_page_is_what_the_generator_renders() -> None:
    assert _generator().main(["--check"]) == 0, "run scripts/gen_capability_page.py"


def test_every_command_has_exactly_one_row() -> None:
    listed = _listed()
    assert sorted(_commands() - set(listed)) == []
    assert sorted(set(listed) - _commands()) == []
    assert len(listed) == len(set(listed))


def test_check_mode_fails_when_a_command_is_missing(tmp_path: Path) -> None:
    lines = PAGE.read_text(encoding="utf-8").splitlines(keepends=True)
    stale = tmp_path / "capabilities.md"
    stale.write_text(
        "".join(line for line in lines if not line.startswith("| `nova replay` |")),
        encoding="utf-8",
    )
    assert _generator().main(["--check", "--page", str(stale)]) == 1


def test_every_server_operation_is_classified() -> None:
    table = _generator().operations()
    for server, name in OPENAPI.items():
        document = yaml.safe_load((ROOT / "api" / name).read_text(encoding="utf-8"))
        served = {
            f"{method.upper()} {path}"
            for path, item in document["paths"].items()
            for method in item
            if method in METHODS
        }
        assert sorted(served - set(table[server])) == [], f"{server}: unclassified"
        assert sorted(set(table[server]) - served) == [], f"{server}: no longer served"
        named = {command for commands in table[server].values() for command in commands}
        assert sorted(named - _commands()) == [], f"{server}: no such command"


def test_an_operation_with_no_command_is_said_so() -> None:
    page = PAGE.read_text(encoding="utf-8")
    for server in OPENAPI:
        for operation, commands in _generator().operations()[server].items():
            if not commands:
                assert f"- `{operation}`" in page, operation


def test_a_command_without_a_panel_is_named_as_such() -> None:
    generator = _generator()
    section = PAGE.read_text(encoding="utf-8").split("## Commands with no dashboard panel")[1]
    section = section.split("\n## ")[0]
    for command, entry in generator.parity().items():
        assert (f"`{command}`" in section) == (entry["status"] != "real-panel"), command


def test_works_today_stays_inside_what_the_readme_calls_usable() -> None:
    generator = _generator()
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    usable = " ".join(readme.split("**Usable today:**")[1].split("\n- ")[0].split())
    for area, commands in generator.WORKS_TODAY.items():
        assert area in usable, f"README no longer lists {area!r} as usable today"
        assert sorted(set(commands) - _commands()) == [], area


def test_every_sdk_entry_imports() -> None:
    for command, symbols in _generator().SDK.items():
        assert command in _commands(), command
        for symbol in symbols:
            module, _, name = symbol.partition(":")
            found: object = importlib.import_module(module)
            for part in name.split("."):
                found = getattr(found, part)


def test_the_page_names_nothing_private() -> None:
    page = PAGE.read_text(encoding="utf-8")
    for pattern in (
        r"(?<![\w/])#\d", r"design/", r"\.claude", r"novafabric-private",
        r"\bADR[- ]?\d", r"\bNF-\d", r"\bFR-\d", r"\bP[0-3]\b", r"\bcap-\d", r"\bUC\d",
    ):
        assert re.findall(pattern, page) == [], pattern


def test_the_readme_and_the_docs_index_link_to_the_page() -> None:
    assert "](docs/capabilities.md)" in (ROOT / "README.md").read_text(encoding="utf-8")
    assert "](capabilities.md)" in (ROOT / "docs" / "README.md").read_text(encoding="utf-8")


def test_a_limited_panel_is_marked() -> None:
    parity = json.loads(
        (ROOT / "ui/dashboard/src/components/dashboard/commands/commandParity.json")
        .read_text(encoding="utf-8"))
    limited = parity["nova rebuild-metadata-db"]["limited"]
    assert "NOVA_OCS_BACKEND" in limited
    row = next(
        line for line in PAGE.read_text(encoding="utf-8").splitlines()
        if line.startswith("| `nova rebuild-metadata-db` |"))
    assert "limited" in row and "NOVA_OCS_BACKEND" in PAGE.read_text(encoding="utf-8")


def _row(command: str) -> list[str]:
    """The cells of *command*'s row: command, summary, maturity, dashboard, route, Python."""
    line = next(
        line for line in PAGE.read_text(encoding="utf-8").splitlines()
        if line.startswith(f"| `nova {command}` |") and line.count("|") > 6
    )
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", line)[1:-1]]


def test_a_command_that_says_it_is_not_implemented_is_planned() -> None:
    refusing = {
        path.removeprefix("nova ") for path, command in walk_commands()
        if (command.help or "").lstrip().startswith("NOT IMPLEMENTED")
    }
    assert {"erasure request", "erasure status"} <= refusing
    planned = {name for name in _commands() if _row(name)[2] == "planned"}
    assert planned == refusing
    assert "No command on this page is planned" not in PAGE.read_text(encoding="utf-8")


def test_the_python_entry_points_do_the_commands_job() -> None:
    sdk = _generator().SDK
    # The ungated `promote_asset` reaches `production`; the command does not.
    assert sdk["promote direct"] == ("novafabric.registry.service:promote_asset_direct",)
    # `verify_seal_dir` does not read the capsule's files, so it passes a changed capsule.
    assert sdk["verify"] == ("novafabric.trust.novaseal.capsule_verify:verify_capsule",)
    # The default backend signs nothing, and `NovaSeal` is not the Sigstore one.
    assert "seal sign" not in sdk
    # `validate_spec` reads asset YAML only, not a capsule or a replay directory.
    assert "validate" not in sdk
    # `import_capsule_dir` finds nothing in a single capsule directory.
    assert "novafabric.lineage:index_capsule_lineage" in sdk["lineage import"]


def test_operations_are_paired_with_the_command_that_does_their_job() -> None:
    serve = _generator().operations()["serve"]
    server = _generator().operations()["server"]
    for operation, commands in {
        "GET /api/runs/search": ["search"],
        "GET /api/dashboard-widgets/{widget_id}/export": ["dashboard export"],
        "POST /api/admin/reindex-runs": ["ingest-capsule"],
        "GET /api/reports/api-key-inventory": ["server api-key list"],
        "POST /api/admin/flush-jwks-cache": [],
        "POST /api/db/upgrade": [],
        "GET /api/policy/explain": ["policy explain"],
        "GET /api/compliance/audit/map": [],
        "GET /api/lineage/edges": [],
    }.items():
        assert serve[operation] == commands, operation
    assert "audit map" in serve["POST /api/compliance/audit/report"]
    assert server["POST /v0/replays"] == ["replay"]
    assert server["GET /v0/usage"] == ["server usage export"]
    assert server["GET /v0/lineage/nodes"] == []
    assert "`GET /api/runs/search` (with `scope=content`)" in _row("search")[4]


def test_a_shared_limit_is_written_once() -> None:
    notes = [
        line for line in PAGE.read_text(encoding="utf-8").splitlines()
        if line.startswith("**Limited:**")
    ]
    assert len([line for line in notes if "NOVA_KG_QUEUE_DB" in line]) == 1
    reasons = [line.split(" — ", 1)[1] for line in notes]
    assert len(reasons) == len(set(reasons))
