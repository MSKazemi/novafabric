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

"""``nova eval contamination-check`` — benchmark-contamination flag (NF-028, ADR-0108).

Compares a capsule's recorded ``dataset_provenance`` facets against a configurable
known-contaminated/superseded hash registry and reports a status per dataset. Exits
``4`` when any dataset is contaminated or superseded, or when a facet cannot be read or
validated (``invalid`` — the check fails closed, so CI can gate on it), ``0`` when all
datasets are current/unknown, ``2`` on a usage error.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console
from rich.table import Table

from novafabric.cli._capsule_check import (
    require_readable_capsule,
    say_broken_seal,
    unusable_seal_problem,
)
from novafabric.cli._markup import safe as escape
from novafabric.cli._output import emit_json

console = Console()

_STATUS_STYLE = {
    "contaminated": "red",
    "superseded": "yellow",
    "current": "green",
    "unknown": "dim",
    "invalid": "red",
}


def contamination_check_cmd(
    capsule: Annotated[
        Path, typer.Argument(help="Capsule directory to check for benchmark contamination.")
    ],
    registry: Annotated[
        Optional[Path],
        typer.Option(
            "--registry",
            help="JSON registry of known-contaminated/superseded sha256 hashes "
            '({"contaminated": [...], "superseded": [...]}). Configurable; no default URL.',
        ),
    ] = None,
    as_json: Annotated[
        bool, typer.Option("--json", help="Emit the per-dataset results as JSON.")
    ] = False,
) -> None:
    """Flag a capsule run against a contaminated or superseded benchmark (NF-028).

    Exits 4 when any dataset is contaminated or superseded, or when a facet
    cannot be read or validated (reported as invalid, with a reason: the
    check fails closed), or when the capsule's seal does not verify; 0 when all
    are current/unknown; 2 on a usage error or a seal that cannot be read.

    Hashes compare as sha256:<lowercase hex> (case, prefix and whitespace are
    normalised). Invalid too: a duplicate JSON key, a subdirectory in the facet
    namespace, and a facet that is a symlink, FIFO, device or over 1 MiB.

    Scope: single capsule.

    \b
    Examples:
      nova eval contamination-check ./my-capsule
      nova eval contamination-check ./my-capsule --registry known-bad.json --json
    """
    import json as _json

    from novafabric.eval.dataset_provenance import (
        FACET_DIRNAME,
        ContaminationRegistry,
        as_dicts,
        check_contamination,
        is_flagged,
    )

    if not capsule.is_dir():
        raise typer.BadParameter(f"not a capsule directory: {capsule}")

    reg: ContaminationRegistry | None = None
    if registry is not None:
        if not registry.is_file():
            raise typer.BadParameter(f"registry file not found: {registry}")
        try:
            reg = ContaminationRegistry.from_path(registry)
        except (ValueError, OSError) as exc:
            raise typer.BadParameter(f"could not parse registry: {exc}") from exc

    results = check_contamination(capsule, reg)
    if results:  # a flagged facet keeps its exit 4, even beside a damaged manifest
        problem = None if is_flagged(results) else unusable_seal_problem(capsule)
        if problem is not None:
            typer.echo(f"error: {problem}", err=True)
            raise typer.Exit(code=2)
        sound = not say_broken_seal(capsule)
    else:
        sound = require_readable_capsule(
            capsule,
            "nova eval contamination-check",
            code=2,
            records=(FACET_DIRNAME.as_posix(),),
        )

    if as_json:
        emit_json(_json.dumps(as_dicts(results)))
    elif not results:
        console.print("[dim]No dataset_provenance facets in this capsule.[/dim]")
    else:
        table = Table(title="Benchmark contamination check")
        table.add_column("Dataset", style="bold")
        table.add_column("Version")
        table.add_column("Status")
        show_reason = any(r.reason for r in results)
        if show_reason:
            table.add_column("Reason", overflow="fold")
        for r in results:
            style = _STATUS_STYLE.get(r.status, "")
            # name and version come from the capsule's facet (or, for an invalid
            # one, its file name): print them as text. A "[/]" in a name raised
            # MarkupError before the exit code was set; "[green]" restyled it.
            row = [
                escape(r.name),
                escape(r.version or "-"),
                f"[{style}]{r.status}[/{style}]",
            ]
            if show_reason:
                row.append(escape(r.reason or ""))
            table.add_row(*row)
        console.print(table)

    if is_flagged(results) or not sound:
        raise typer.Exit(code=4)
