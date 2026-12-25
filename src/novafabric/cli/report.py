from __future__ import annotations

from enum import Enum
from typing import Annotated, Optional

import typer
from rich.console import Console

from novafabric.cli._markup import safe as escape
from novafabric.report.generator import generate_report, generate_report_pdf

console = Console(emoji=False)


def _write_report(output: str, data: str | bytes) -> None:
    """Write the rendered report to *output*, or exit 1 with a one-line reason.

    A directory, a missing parent or an unwritable path used to end in a Python
    traceback (``IsADirectoryError``, ``FileNotFoundError``, ``PermissionError``). Text
    is written as UTF-8 whatever the locale: the HTML page declares ``charset=utf-8``.
    The path is printed escaped, because Rich reads ``[...]`` in it as markup.
    """
    payload = data.encode("utf-8") if isinstance(data, str) else data
    try:
        with open(output, "wb") as fh:
            fh.write(payload)
    except OSError as exc:
        reason = exc.strerror or exc.__class__.__name__
        console.print(f"[red]Cannot write the report to {escape(output)}: {escape(reason)}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(f"[green]Report written to {escape(output)}[/green]")


class ReportFormat(str, Enum):
    markdown = "markdown"
    json = "json"
    html = "html"
    pdf = "pdf"


def report_cmd(
    format_: Annotated[
        ReportFormat,
        typer.Option("--format", "-f", help="Output format."),
    ] = ReportFormat.markdown,
    output: Optional[str] = typer.Option(None, "--output", "-o", help="Write to file"),
) -> None:
    """Generate an asset inventory report.

    Scope: registry-wide.

    \b
    Examples:
      # Print a markdown report to stdout
      nova report

      # Export as JSON
      nova report --format json

      # Self-contained HTML with an assets-by-type chart (ADR-0201)
      nova report --format html --output inventory.html

      # PDF (requires the optional WeasyPrint extra "novafabric compliance")
      nova report --format pdf --output inventory.pdf
    """
    if format_ is ReportFormat.pdf:
        if not output:
            console.print("[red]--output is required for --format pdf[/red]")
            raise typer.Exit(code=1)
        try:
            pdf = generate_report_pdf()
        except RuntimeError as exc:
            # Escaped: the install hint names the compliance extra in square
            # brackets, which Rich read as a style tag and dropped from the command.
            console.print(f"[red]{escape(str(exc))}[/red]")
            raise typer.Exit(code=1) from exc
        _write_report(output, pdf)
        return

    content = generate_report(format_.value)
    if output:
        _write_report(output, content)
    else:
        # Plain stdout, never the Rich console: it wraps at the terminal width and
        # reads `[...]` as markup, so piped HTML/JSON would differ from -o (cli-b-17).
        typer.echo(content)
