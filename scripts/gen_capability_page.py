#!/usr/bin/env python3
"""Render ``docs/capabilities.md``: what NovaFabric can do, and through which interface.

Usage:
    python scripts/gen_capability_page.py           # rewrite the page
    python scripts/gen_capability_page.py --check   # exit 1 if the page is stale

Sources, all in this repository:

* the ``nova`` command tree (names, summaries and ``--help`` panels),
* ``commandParity.json``, the dashboard's class for each command,
* ``scripts/capability_operations.json``: every operation of ``api/openapi-dashboard.yaml``
  and ``api/openapi.yaml``, with the commands that do the same job (reviewed by hand;
  an empty list means no command does),
* :data:`WORKS_TODAY` and :data:`SDK` below.

Deterministic: same sources in, byte-identical page out.
``tests/docs/test_capability_page.py`` fails on drift, on a command or operation that is
missing, and on a label that no longer matches its source.
"""

from __future__ import annotations

import argparse
import json
import re
from functools import lru_cache
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PAGE = REPO / "docs" / "capabilities.md"
PARITY = REPO / "ui/dashboard/src/components/dashboard/commands/commandParity.json"
OPERATIONS = REPO / "scripts" / "capability_operations.json"

#: Area named in the "Usable today" line of README "Status" -> its commands. Every other
#: command is labelled experimental.
WORKS_TODAY: dict[str, tuple[str, ...]] = {
    "local capture": ("capture",),
    "replay": ("replay",),
    "diff": ("diff",),
    "lineage (SQLite)": (
        "lineage blast-radius", "lineage import", "lineage provenance", "lineage replay-chain"),
    "signed Evidence Bundles": ("export-evidence",),
    "secret scanning and redaction": ("redact", "scan-secrets"),
    "the asset registry": ("inspect", "list", "promote direct", "register", "rollback"),
    "policy and approval gates": (
        "approve", "policy explain", "policy list", "policy sign", "policy test",
        "promote approve", "promote propose"),
    "the standard evaluation suites": ("eval list", "eval run"),
}

#: Command -> the public Python entry points (``module:name``) that do the same job,
#: as named in ``docs/python-api.md``.
SDK: dict[str, tuple[str, ...]] = {
    "capture": (
        "novafabric.capture.orchestrator:CaptureOrchestrator.run", "novafabric.sdk.agent:agent"),
    "replay": ("novafabric.replay:ReplayEngine.run",),
    "diff": ("novafabric.diff:DiffEngine.compare",),
    "lineage blast-radius": ("novafabric.lineage:LineageStore.blast_radius",),
    "lineage import": (
        "novafabric.lineage:index_capsule_lineage", "novafabric.lineage:import_capsule_dir"),
    "lineage provenance": ("novafabric.lineage:LineageStore.provenance",),
    "lineage replay-chain": ("novafabric.lineage:LineageStore.replay_chain",),
    "register": ("novafabric.registry.service:register_asset",),
    "list": ("novafabric.registry.service:list_assets",),
    "inspect": ("novafabric.registry.service:get_asset",),
    "promote direct": ("novafabric.registry.service:promote_asset_direct",),
    "report": ("novafabric.report.generator:generate_report",),
    "verify": ("novafabric.trust.novaseal.capsule_verify:verify_capsule",),
    "score submit": ("novafabric.scores:submit",),
}

#: Commands that send their request to a running ``nova server``. Any other command
#: listed beside a ``nova server`` operation does the same job on the stores directly.
CALLS_SERVER = ("server flush-jwks-cache", "server revoke-token")

#: An operation that does a command's job only when called a certain way.
ROUTE_NOTES = {"GET /api/runs/search": "with `scope=content`"}

_INTERNAL_PAREN = re.compile(
    r"\s*\((?:[^()]|\([^()]*\))*?"
    r"(?:ADR[- ]?\d|\bNF-|\bFR-|\bcap-\d|\bP\d|\bDB-|\bUC\d|[Ee]xperimental|[Ss]pec )"
    r"(?:[^()]|\([^()]*\))*\)"
)
_INTERNAL_WORD = re.compile(
    r"\s*\b(?:ADR[- ]?\d+(?:\s+D\d+)?|NF-\d+(?:/\d+)?|FR-\d+|cap-\d+)\b:?")


def parity() -> dict[str, dict[str, str]]:
    """The dashboard parity registry, keyed without the ``nova`` prefix."""
    data = json.loads(PARITY.read_text(encoding="utf-8"))
    return {name.removeprefix("nova "): entry for name, entry in data.items()}


def operations() -> dict[str, dict[str, list[str]]]:
    """``{"serve" | "server": {"METHOD /path": [commands]}}``."""
    table: dict[str, dict[str, list[str]]] = json.loads(OPERATIONS.read_text(encoding="utf-8"))
    return table


def _public(text: str) -> str:
    """*text* without the maintainers' record numbers."""
    return _INTERNAL_WORD.sub("", _INTERNAL_PAREN.sub("", text)).strip()


def _cell(text: str) -> str:
    """*text* for a table cell: no column break, no accidental HTML tag."""
    parts = text.replace("``", "`").replace("|", "\\|").split("`")
    parts[::2] = [part.replace("<", "&lt;") for part in parts[::2]]
    return "`".join(parts)


def _summary(help_text: str | None) -> str:
    """The first sentence of a command's help."""
    paragraph = " ".join((help_text or "").split("\n\n")[0].replace("\b", "").split())
    first = re.split(r"(?<=[.!?])(?<!e\.g\.)(?<!i\.e\.)(?<!vs\.) (?=[A-Z`])", _public(paragraph))
    return _cell(first[0])


def _commands() -> list[tuple[str, str, str]]:
    """``(family, command, summary)`` in the order ``nova --help`` shows the families."""
    from novafabric.cli.help_panels import order_by_panel, panel_for
    from novafabric.cli.introspect import walk_commands

    walked = {path.removeprefix("nova "): command for path, command in walk_commands()}
    rank = {name: i for i, name in enumerate(order_by_panel({c.split()[0] for c in walked}))}
    return [
        (panel_for(name.split()[0]) or "Other", name, _summary(walked[name].help))
        for name in sorted(walked, key=lambda n: (rank[n.split()[0]], n))
    ]


@lru_cache(maxsize=1)
def _planned() -> frozenset[str]:
    """Commands whose own help says they are not implemented."""
    from novafabric.cli.introspect import walk_commands

    return frozenset(
        path.removeprefix("nova ") for path, command in walk_commands()
        if (command.help or "").lstrip().startswith("NOT IMPLEMENTED"))


def _maturity(command: str) -> str:
    if command in _planned():
        return "planned"
    usable = any(command in commands for commands in WORKS_TODAY.values())
    return "works today" if usable else "experimental"


_PLACE = {"console-run": "builder with Run", "builder-only": "builder only", "cli-only": "CLI only"}


def _dashboard(entry: dict[str, str]) -> str:
    if entry["status"] == "real-panel":
        limited = ", **limited**" if "limited" in entry else ""
        return f"panel (`{entry['tab']}` tab){limited}"
    return _PLACE[entry["status"]]


def _anchor(title: str) -> str:
    return re.sub(r"[^a-z0-9 -]", "", title.lower()).replace(" ", "-")


def _intro() -> list[str]:
    return [
        "# What NovaFabric can do",
        "",
        "<!-- Generated by scripts/gen_capability_page.py. Do not edit by hand. -->",
        "",
        "Every `nova` command, grouped as `nova --help` groups them, with the other",
        "interfaces that do the same job. For options and examples see the",
        "[CLI reference](cli-reference.md); for the panels, the [dashboard guide](dashboard.md);",
        "for the libraries and HTTP APIs, [Python API](python-api.md) and",
        "[REST API](api-reference.md).",
        "",
        "## How to read this page",
        "",
        "| Maturity | Meaning |",
        "|---|---|",
        "| works today | Named as usable today in the [README status](../README.md#status). "
        "Single options may still be experimental; `--help` says which. |",
        "| experimental | Ships and works, but its interface may change before the v1.0 "
        "schema freeze. |",
        "| planned | Not implemented: `nova --help` lists the command, and it refuses to run. "
        "Other planned work is in the [Roadmap](../ROADMAP.md). |",
        "",
        "| Dashboard | Meaning |",
        "|---|---|",
        "| panel | A tab of `nova serve --experimental` does this job with its own controls. "
        "A panel need not offer every option of the command; **limited** means a note under "
        "the table says what else differs. |",
        "| builder with Run | No panel. The Commands tab builds the command line for you to copy, "
        "and on a server started with `--console-read` (experimental) it can also run it and "
        "show the result. |",
        "| builder only | No panel. The Commands tab builds the command line for you to copy. |",
        "| CLI only | No panel, on purpose (the reason is [below](#cli-only)). The Commands "
        "tab has a copy form for these too: it never runs them. |",
        "",
        "**HTTP route** is an operation of `nova serve` that does the same job; it need not offer",
        "every option either. **Python** is a public entry point that does. A dash means none is",
        "recorded.",
        "",
        "The console read operations (experimental, mounted only by `nova serve --experimental",
        "--console-read`) are not in the OpenAPI document, so these tables leave their routes out.",
        "On such a server the Commands tab can run those commands, among them every one marked",
        "**builder with Run**: see",
        "[Console read operations](api-reference.md#console-read-operations-experimental).",
        "",
    ]


def _families(rows: list[tuple[str, str, str]], registry: dict[str, dict[str, str]]) -> list[str]:
    def counts(names: list[str]) -> str:
        status = [registry[name]["status"] for name in names]
        works = sum(_maturity(name) == "works today" for name in names)
        return " | ".join(str(n) for n in (
            len(names), status.count("real-panel"), status.count("console-run"),
            status.count("builder-only"),
            status.count("cli-only"), works))

    grouped: dict[str, list[str]] = {}
    for family, name, _ in rows:
        grouped.setdefault(family, []).append(name)
    return [
        "## Command families",
        "",
        "| Family | Commands | Panel | Builder with Run | Builder only | CLI only | Works today |",
        "|---|---:|---:|---:|---:|---:|---:|",
        *(f"| [{family}](#{_anchor(family)}) | {counts(names)} |"
          for family, names in grouped.items()),
        f"| **All** | {counts([name for _, name, _ in rows])} |",
        "",
    ]


def _family_tables(
    rows: list[tuple[str, str, str]], registry: dict[str, dict[str, str]],
) -> list[str]:
    routes: dict[str, list[str]] = {}
    for operation, commands in operations()["serve"].items():
        for command in commands:
            note = ROUTE_NOTES.get(operation)
            routes.setdefault(command, []).append(
                f"`{operation}` ({note})" if note else f"`{operation}`")
    out: list[str] = []
    family = ""
    limits: dict[str, list[str]] = {}

    def close() -> None:
        for reason, names in limits.items():
            commands = ", ".join(f"`nova {name}`" for name in names)
            out.extend(["", f"**Limited:** {commands} — {reason}"])
        limits.clear()

    for panel, name, summary in rows:
        if panel != family:
            close()
            family = panel
            out.extend([
                "", f"## {family}", "",
                "| Command | What it does | Maturity | Dashboard | HTTP route | Python |",
                "|---|---|---|---|---|---|",
            ])
        entry = registry[name]
        python = "<br>".join(f"`{s.replace(':', '.')}`" for s in SDK.get(name, ()))
        out.append(
            f"| `nova {name}` | {summary} | {_maturity(name)} | {_dashboard(entry)} "
            f"| {'<br>'.join(routes.get(name, [])) or '—'} | {python or '—'} |")
        if "limited" in entry:
            limits.setdefault(entry["limited"], []).append(name)
    close()
    return [*out, ""]


def _without_panel(
    rows: list[tuple[str, str, str]], registry: dict[str, dict[str, str]],
) -> list[str]:
    def listed(status: str) -> list[str]:
        grouped: dict[str, list[str]] = {}
        for family, name, _ in rows:
            if registry[name]["status"] == status:
                grouped.setdefault(family, []).append(f"`{name}`")
        return [f"- **{family}:** {', '.join(names)}" for family, names in grouped.items()]

    return [
        "## Commands with no dashboard panel",
        "",
        "### Builder with Run (experimental)",
        "",
        *listed("console-run"),
        "",
        "### Builder only",
        "",
        *listed("builder-only"),
        "",
        "### CLI only",
        "",
        "| Command (`nova …`) | Why it has no panel |",
        "|---|---|",
        *(f"| `{name}` | {_cell(_public(registry[name]['reason']))} |"
          for _, name, _ in rows if registry[name]["status"] == "cli-only"),
        "",
    ]


def _server_operations() -> list[str]:
    table = operations()
    out = [
        "## Server operations with no command",
        "",
        "HTTP operations that no `nova` command does. An operation counts as a command's only",
        "when the command does the same job on the same data, not when it answers a related",
        "question. The list is reviewed by hand against the OpenAPI documents in `api/`.",
        "",
    ]
    bare = [op for op, commands in table["serve"].items() if not commands]
    out += [
        "### `nova serve` (the dashboard's HTTP API)",
        "",
        f"{len(bare)} of {len(table['serve'])} operations. Some only serve the browser "
        "session itself.",
        "",
        *(f"- `{operation}`" for operation in bare),
        "",
    ]
    paired = [(op, commands) for op, commands in table["server"].items() if commands]
    bare = [op for op, commands in table["server"].items() if not commands]
    out += [
        "### `nova server` (the multi-user REST API)",
        "",
        "The command line is mostly not a client of this API: from Python, use",
        "`novafabric.client.NovaFabricClient`. Where a command does the same job, the table",
        "says whether it calls the server or only runs on the machine you call it on.",
        "",
        "| Operation | Command | How |",
        "|---|---|---|",
        *(f"| `{operation}` | {', '.join(f'`nova {c}`' for c in commands)} | "
          f"{'calls the server' if set(commands) <= set(CALLS_SERVER) else 'runs locally'} |"
          for operation, commands in paired),
        "",
        f"No command does these {len(bare)} of {len(table['server'])} operations:",
        "",
        *(f"- `{operation}`" for operation in bare),
    ]
    return out


def render() -> str:
    rows = _commands()
    registry = parity()
    lines = [
        *_intro(),
        *_families(rows, registry),
        *_family_tables(rows, registry),
        *_without_panel(rows, registry),
        *_server_operations(),
    ]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--check", action="store_true", help="exit 1 if the page is stale")
    parser.add_argument("--page", type=Path, default=PAGE)
    args = parser.parse_args(argv)
    current = args.page.read_text(encoding="utf-8") if args.page.is_file() else ""
    fresh = render()
    if fresh == current:
        return 0
    if args.check:
        print(f"{args.page} is stale: run scripts/gen_capability_page.py")
        return 1
    args.page.write_text(fresh, encoding="utf-8")
    print(f"wrote {args.page}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
