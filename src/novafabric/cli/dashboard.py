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
"""``nova dashboard`` — widgets and dashboards as portable files (ADR-0235 D3).

The CLI is the interface, not an afterthought: `non-goals.md` makes the CLI the
source of truth, and files-plus-CLI is what turns a dashboard into a reviewable
artifact in `git` rather than clicked-together state living in one browser.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, NoReturn

import typer
from rich.console import Console
from rich.table import Table
from rich.text import Text

from novafabric._safe_path import publish_text
from novafabric.capsule._held import check_held_output
from novafabric.cli._markup import safe as escape
from novafabric.cli._output import emit_json
from novafabric.dashboards import (
    DashboardError,
    DashboardStore,
    apply_path,
    default_store,
    load_document,
    source_files,
)

console = Console(emoji=False)

dashboard_app = typer.Typer(
    help="Manage dashboards and widgets as portable JSON files (experimental, ADR-0235).",
    no_args_is_help=True,
)


def _fail_lookup(store: DashboardStore, identifier: str, problem: str | None) -> NoReturn:
    """A file that is there and unreadable is reported as that, not as missing."""
    message = problem or f"no widget or dashboard {identifier!r} in {store.root}"
    console.print(f"[red]error:[/red] {escape(message)}", soft_wrap=True)
    raise typer.Exit(code=1)


@dashboard_app.command("list")
def list_cmd() -> None:
    """List the widgets and dashboards on disk.

    \b
    Examples:
      nova dashboard list
    """
    store = default_store()
    widgets, dashboards, problems = store.scan()

    if not widgets and not dashboards and not problems:
        console.print(
            f"No dashboards or widgets in {escape(str(store.root))}.\n"
            "Create one with `nova dashboard apply <file.widget.json>`."
        )
        return

    # Titles are free text from files designed to be shared (ADR-0235 D7), so
    # every cell taken from a document is a Text, never Rich markup: a title
    # of "[/]" otherwise crashes the table, and "[link=...]" would inject one.
    if dashboards:
        table = Table(title="Dashboards", show_lines=False)
        table.add_column("id")
        table.add_column("title")
        table.add_column("widgets", justify="right")
        table.add_column("missing", justify="right")
        for dash in dashboards:
            missing = store.unresolved_widget_ids(dash)
            table.add_row(
                Text(dash.id),
                Text(dash.title),
                str(len(dash.widget_ids)),
                f"[red]{len(missing)}[/red]" if missing else "0",
            )
        console.print(table)

    if widgets:
        table = Table(title="Widgets")
        table.add_column("id")
        table.add_column("title")
        table.add_column("chart")
        for widget in widgets:
            table.add_row(Text(widget.id), Text(widget.title), Text(widget.chart))
        console.print(table)

    for problem in problems:
        console.print(f"[red]error:[/red] {escape(problem)}", soft_wrap=True)
    if problems:
        raise typer.Exit(code=1)


@dashboard_app.command("show")
def show_cmd(
    identifier: Annotated[str, typer.Argument(help="Widget or dashboard id.")],
) -> None:
    """Print one widget or dashboard as JSON.

    \b
    Examples:
      nova dashboard show run-throughput
    """
    store = default_store()
    problem: str | None = None
    for getter, path in (
        (store.get_widget, store.widget_path),
        (store.get_dashboard, store.dashboard_path),
    ):
        try:
            emit_json(getter(identifier).to_json())
            return
        except DashboardError as exc:
            if path(identifier).exists():
                problem = problem or str(exc)
    _fail_lookup(store, identifier, problem)


@dashboard_app.command("apply")
def apply_cmd(
    source: Annotated[
        Path, typer.Argument(help="A .widget.json / .dashboard.json file, or a directory.")
    ],
) -> None:
    """Install widgets and dashboards from a file or directory. Idempotent.

    Every document is validated **before anything is written**, so a directory
    is never half applied.

    \b
    Examples:
      nova dashboard apply ./my-widget.widget.json
      nova dashboard apply ./dashboards/
    """
    store = default_store()
    try:
        results = apply_path(source, store)
    except DashboardError as exc:
        console.print(f"[red]refused:[/red] {escape(str(exc))}")
        console.print("[dim]nothing was written[/dim]")
        raise typer.Exit(code=1) from exc

    changed = sum(1 for _, was_changed, _ in results if was_changed)
    for path, was_changed, kind in results:
        state = "[green]written[/green]" if was_changed else "[dim]unchanged[/dim]"
        console.print(f"{state} {escape(kind)} {escape(path.name)}", soft_wrap=True)
    console.print(f"\n{len(results)} document(s), {escape(changed)} changed.")


@dashboard_app.command("export")
def export_cmd(
    identifier: Annotated[str, typer.Argument(help="Widget or dashboard id.")],
    out: Annotated[
        Path | None, typer.Option("--out", "-o", help="Write here instead of stdout.")
    ] = None,
) -> None:
    """Write one widget or dashboard out verbatim.

    Fields this build does not recognise are preserved (ADR-0235 D6), so
    exporting a file authored by a newer version does not silently drop its
    settings.

    \b
    Examples:
      nova dashboard export run-throughput -o ./run-throughput.widget.json
    """
    store = default_store()
    problem: str | None = None
    for getter, path, suffix in (
        (store.get_widget, store.widget_path, ".widget.json"),
        (store.get_dashboard, store.dashboard_path, ".dashboard.json"),
    ):
        try:
            payload = getter(identifier).to_json()
        except DashboardError as exc:
            if path(identifier).exists():
                problem = problem or str(exc)
            continue
        if out is None:
            typer.echo(payload, nl=False)
        else:
            target = out if out.suffix else out / f"{identifier}{suffix}"
            check_held_output(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            # A name made from the identifier, in a directory, is not one the user typed.
            publish_text(target, payload, chosen=bool(out.suffix))
            console.print(f"[green]wrote[/green] {escape(target)}")
        return
    _fail_lookup(store, identifier, problem)


@dashboard_app.command("validate")
def validate_cmd(
    source: Annotated[Path, typer.Argument(help="A file or directory to check.")],
) -> None:
    """Validate files without installing them.

    Checks the JSON Schema first, then hands any embedded query to the ADR-0129
    DSL — so a widget cannot express a query `nova query` would itself refuse.

    Selects and classifies files exactly as `apply` does, so a pass here means
    `apply` accepts the same input. A directory with no `*.widget.json` or
    `*.dashboard.json` file exits 1: nothing checked is not a pass.

    \b
    Examples:
      nova dashboard validate ./untrusted.widget.json
    """
    try:
        paths = source_files(source)
    except DashboardError as exc:
        console.print(f"[red]error:[/red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc

    failures = 0
    for path in paths:
        # File names and error text both come from the (untrusted) input, and a
        # schema error quotes the offending value: never let either be markup.
        name = escape(path.name)
        try:
            # load_document turns every read or parse failure (unreadable path,
            # non-UTF-8, bad JSON, an oversized integer, deep nesting) into a
            # DashboardError: one invalid file, not a traceback that skips the
            # rest of the directory.
            kind, _ = load_document(path)
        except DashboardError as exc:
            failures += 1
            console.print(f"[red]invalid[/red] {name}: {escape(str(exc))}")
        else:
            console.print(f"[green]valid[/green]   {name} ({escape(kind)})")

    if failures:
        console.print(f"\n{escape(failures)} of {len(paths)} file(s) invalid.")
        raise typer.Exit(code=1)
    console.print(f"\n{len(paths)} file(s) valid.")
