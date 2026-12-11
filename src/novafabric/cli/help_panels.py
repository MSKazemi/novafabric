"""Help panels: how ``nova --help`` groups the top-level commands.

``nova --help`` used to print all top-level commands in one flat ``Commands``
box, in the order ``main.py`` happened to register them. This module sorts them
into a fixed set of panels with Typer's own ``rich_help_panel`` attribute, and
:func:`order_by_panel` lists them panel by panel in the order below.

Placement in the root listing is the only thing it changes. No command is
renamed, removed, hidden or re-aliased, and no flag or default moves. A
sub-command's own ``--help`` is unchanged too: the root reads the panel when it
lists its children, and nothing else does.

**Adding a top-level command:** put its name in exactly one panel below.
``tests/cli/test_help_panels.py`` fails for a visible command with no panel, a
name listed in two panels, and a panel entry that names no registered command.
``docs/cli-reference.md`` shows the same panels in the same order and is checked
against this table by ``tests/docs/test_cli_reference_help_panels.py``.

The plain (non-Rich) help has no panels, but it lists commands in the same
order, so related commands still sit together there.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

import typer
from typer.models import CommandInfo, DefaultPlaceholder, TyperInfo

__all__ = [
    "HELP_PANELS",
    "apply_help_panels",
    "help_panel_of",
    "order_by_panel",
    "panel_for",
]

#: Every top-level ``nova`` command, grouped into ordered help panels. Each
#: panel lists its commands in the order ``nova --help`` shows them.
HELP_PANELS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Capture & replay",
        (
            "capture",
            "session",
            "new-run-id",
            "run",
            "api-proxy",
            "mcp-proxy",
            "daemon",
            "capture-ui",
            "media",
            "collector",
            "replay",
            "replay-equivalence",
        ),
    ),
    (
        "Inspect & compare",
        (
            "diff",
            "diagnose",
            "query",
            "view",
            "trend",
            "search",
            "insights",
            "cost",
            "pricing",
            "energy",
            "toolschema",
        ),
    ),
    (
        "Lineage & provenance",
        (
            "lineage",
            "lineage-store",
            "graph",
            "memory",
            "memstore",
            "kg",
            "provenance",
            "model",
            "dataset",
            "export-rocrate",
            "export-rocrate-science",
            "export-c2pa",
        ),
    ),
    (
        "Trust & evidence",
        (
            "seal",
            "verify",
            "verify-envelope",
            "merkle-tree",
            "export-evidence",
            "evidence",
            "export",
            "export-blob",
            "import",
            "scan-secrets",
            "redact",
            "redaction-xray",
            "trust-radar",
            "trust-path",
            "ledger",
            "mcp",
        ),
    ),
    (
        "Evaluation & assurance",
        (
            "eval",
            "experiment",
            "score",
            "annotate",
            "comment",
            "assure",
            "assure-case",
            "assure-coverage",
            "assure-baseline",
            "assure-run",
            "assure-impact",
            "assure-alarm",
            "assure-canary",
            "drift",
            "safety-case",
        ),
    ),
    (
        "Registry & promotion",
        (
            "register",
            "suggest-register",
            "list",
            "inspect",
            "asset",
            "report",
            "promote",
            "approve",
            "rollback",
            "unregister",
            "prompt",
            "label",
            "policy",
        ),
    ),
    (
        "Compliance & governance",
        (
            "classify",
            "audit",
            "incident",
            "forensics",
            "export-compliance",
            "export-examiner",
            "euaiact",
            "aibom",
            "export-annex-iv",
            "export-nis2",
            "export-ropa",
            "export-aibom",
            "export-hipaa-proof",
            "export-nist-rmf",
            "export-model-risk",
            "export-model-independence",
            "export-retention",
            "export-adverse-action",
            "export-cat",
            "export-public-annex-viii",
            "export-transparency-register",
            "export-public-disclosure",
            "export-foia",
            "export-whistleblower",
            "export-citizen-explanation",
            "export-public-incident",
            "export-election-disclosure",
            "export-accessibility-claim",
            "export-control-attestation",
            "export-rai-scorecard",
            "export-part11",
            "export-system-card",
        ),
    ),
    (
        "Sector & agent evidence",
        (
            "a2a-card",
            "a2a-objects",
            "passport",
            "hitl",
            "safety",
            "insurance",
            "science",
            "settlement",
            "embodied",
        ),
    ),
    (
        "Data governance & retention",
        (
            "retention",
            "hold",
            "capsule",
            "storage",
            "preservation",
            "migrate-format",
            "erasure",
            "pii",
            "subject-proof",
            "dsar",
            "consent",
        ),
    ),
    (
        "Server & operations",
        (
            "serve",
            "dashboard",
            "server",
            "login",
            "logout",
            "events",
            "jobs",
            "audit-log",
            "backup",
            "restore",
            "db",
            "rebuild-metadata-db",
            "ingest-capsule",
            "migrate",
            "migrate-schema",
            "migrate-to-postgres",
        ),
    ),
    (
        "Setup & diagnostics",
        (
            "init",
            "doctor",
            "validate",
            "schema",
            "support-bundle",
        ),
    ),
)


def _rank() -> Mapping[str, tuple[int, int, str]]:
    """``name -> (panel index, position in panel, panel title)``.

    A name listed twice keeps its first panel here; the test suite rejects the
    duplicate, so this never has to choose at run time.
    """
    rank: dict[str, tuple[int, int, str]] = {}
    for panel_index, (title, names) in enumerate(HELP_PANELS):
        for position, name in enumerate(names):
            rank.setdefault(name, (panel_index, position, title))
    return rank


_RANK = _rank()


def panel_for(name: str) -> str | None:
    """The help panel ``name`` belongs to, or ``None`` if it has none."""
    entry = _RANK.get(name)
    return entry[2] if entry else None


def order_by_panel(names: Iterable[str]) -> list[str]:
    """``names`` in help order: panel by panel, then by position in the panel.

    Names without a panel keep their relative order and come last. Typer prints
    such a command in its default ``Commands`` panel, which is what makes a
    missing panel visible in ``nova --help`` as well as in the test suite.
    """
    listed = list(names)
    known = sorted((n for n in listed if n in _RANK), key=lambda n: _RANK[n][:2])
    return known + [n for n in listed if n not in _RANK]


def _unwrap(value: object) -> str | None:
    """``value`` as a string, or ``None`` when it is unset.

    Typer stores a value nobody set as a :class:`DefaultPlaceholder` (wrapping
    the default, usually ``None``), not as ``None`` itself, and the placeholder
    can survive onto the built click command. Both forms count as unset here.
    """
    inner: object = value.value if isinstance(value, DefaultPlaceholder) else value
    return inner if isinstance(inner, str) else None


def help_panel_of(command: object) -> str | None:
    """The panel a built command is listed under, or ``None`` if it has none."""
    return _unwrap(getattr(command, "rich_help_panel", None))


def apply_help_panels(app: typer.Typer) -> None:
    """Set ``rich_help_panel`` on each of ``app``'s top-level registrations.

    Only the panel attribute is written: names, callbacks, help text, options
    and ``hidden`` stay exactly as registered. A registration whose name has no
    panel is left alone and shows under ``Commands``.
    """
    infos: list[CommandInfo | TyperInfo] = [*app.registered_commands, *app.registered_groups]
    for info in infos:
        name = _unwrap(info.name)
        panel = panel_for(name) if name else None
        if panel is not None:
            info.rich_help_panel = panel
