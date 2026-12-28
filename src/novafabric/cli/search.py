"""`nova search` — full-text search over redacted capsule content (ADR-0204).

Experimental. Local-first: reads the registry DB and capsule directory
directly — no server, no network. The index only ever contains
post-redaction capsule text (the corpus is a strict subset of the secret
scanner's targets), and user query input is always quoted before it reaches
the FTS5 MATCH grammar — operators like ``OR``/``NEAR``/``-`` match
literally.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Annotated, Optional

import typer

from novafabric._oneline import printable
from novafabric._paths import default_capsule_dir, registry_db_path
from novafabric.cli._path_arg import require_local_path, require_sqlite_database
from novafabric.query.content_index import (
    ContentIndexUnavailableError,
    ContentSearchError,
    EmptyQueryError,
    PartialRuns,
    has_indexed_runs,
    partly_indexed_runs,
    reindex,
    search_content,
    search_record,
)

_STREAMS = "model-call-messages|tool-call-arguments|trace|capsule-yaml"


def _partial_runs_text(partial: PartialRuns) -> str:
    listed = ", ".join(partial.run_ids)
    more = partial.total - len(partial.run_ids)
    if more:
        listed += f" and {more} more"
    return f"{partial.total} run(s) are only partly indexed: {listed}."


def _echo_incomplete(partial: PartialRuns) -> None:
    if partial.total:
        typer.echo(
            f"Results are incomplete: {_partial_runs_text(partial)} "
            "Text left out of the index is not searched."
        )


def _unreadable_capsule_dir(base: Path) -> str | None:
    """Why *base* cannot be listed for a reindex sweep, or None when it can."""
    try:
        with os.scandir(base):
            return None
    except FileNotFoundError:
        return "does not exist"
    except NotADirectoryError:
        return "is not a directory"
    except OSError as exc:
        return f"cannot be listed ({exc.strerror or type(exc).__name__})"


def search_cmd(
    text: Annotated[
        Optional[str],
        typer.Argument(
            help="Search text. All terms must match (AND); a trailing '*' "
            "makes a term a prefix. FTS5 operators (OR, NEAR, -, :) are "
            "matched literally.",
        ),
    ] = None,
    limit: Annotated[
        int,
        typer.Option("--limit", min=1, max=200, help="Max runs returned."),
    ] = 20,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit JSON (same shape as the API items)."),
    ] = False,
    since: Annotated[
        Optional[str],
        typer.Option("--since", help="Only runs created at/after this ISO time."),
    ] = None,
    until: Annotated[
        Optional[str],
        typer.Option("--until", help="Only runs created at/before this ISO time."),
    ] = None,
    status: Annotated[
        Optional[str],
        typer.Option("--status", help="Filter by run status."),
    ] = None,
    stream: Annotated[
        Optional[str],
        typer.Option("--stream", help=f"Restrict to one stream: {_STREAMS}."),
    ] = None,
    reindex_flag: Annotated[
        bool,
        typer.Option(
            "--reindex",
            help="Backfill/repair the content index from the capsule "
            "directory instead of searching (idempotent).",
        ),
    ] = False,
    reindex_all: Annotated[
        bool,
        typer.Option(
            "--all",
            help="With --reindex: force re-extraction of every capsule, "
            "even ones already indexed, rebuild the index so that removed text "
            "is gone from it, and compact the local databases (stop every "
            "server first).",
        ),
    ] = False,
    capsule_dir: Annotated[
        Optional[Path],
        # readable=False: Typer's Path check (readable=True by default) would turn an
        # unreadable directory into a generic usage error before the reindex guard
        # below can say what is wrong and that nothing was changed.
        typer.Option(
            "--capsule-dir", help="Capsule directory (default: standard).", readable=False
        ),
    ] = None,
    db_path: Annotated[
        Optional[Path],
        typer.Option("--db-path", help="Registry DB path (default: standard)."),
    ] = None,
) -> None:
    """Search the redacted text of local run capsules (experimental, ADR-0204)."""
    from novafabric.registry.store import (  # noqa: PLC0415
        get_connection,
        get_read_connection,
        init_schema,
    )

    require_local_path(capsule_dir, "--capsule-dir")
    require_sqlite_database(db_path)
    opener = get_connection if reindex_flag else get_read_connection
    conn = opener(db_path or registry_db_path())
    try:
        init_schema(conn)

        if reindex_flag:
            base = capsule_dir or default_capsule_dir()
            problem = _unreadable_capsule_dir(base)
            if problem is not None:
                # The sweep garbage-collects every indexed run whose capsule it
                # does not find, so a directory it cannot list would read as
                # "every capsule was deleted" and empty the index.
                typer.echo(
                    f"Error: capsule directory {base} {problem}; nothing was reindexed "
                    "or removed (pass --capsule-dir, or check NOVAFABRIC_CAPSULE_DIR).",
                    err=True,
                )
                raise typer.Exit(code=2)
            noted = None
            if reindex_all:
                from novafabric.retention import derived  # noqa: PLC0415

                noted = derived.scrub_note()  # read before anything is compacted
            try:
                stats = reindex(conn, base, force=reindex_all)
            except ContentIndexUnavailableError as exc:
                typer.echo(f"Error: {exc}", err=True)
                raise typer.Exit(code=1) from exc
            typer.echo(
                f"Reindexed {stats.indexed} capsule(s), removed {stats.removed} "
                f"stale run(s), skipped {stats.skipped_docs} doc(s)."
            )
            for err in stats.errors:
                typer.echo(f"  warning: {err}", err=True)
            if reindex_all:
                # The repair step: the other local databases are compacted too.
                for failure in derived.rewrite_beside(
                    db_path or registry_db_path(), noted=noted if stats.compacted else None
                ):
                    typer.echo(
                        f"  warning: deleted text may remain in {failure}; stop what"
                        " is using it and run this again",
                        err=True,
                    )
            partial = partly_indexed_runs(conn)
            if partial.total:
                typer.echo(
                    f"{_partial_runs_text(partial)} An indexed run is not read "
                    "again: after raising a limit, use --reindex --all."
                )
            return

        if text is None or not text.strip():
            typer.echo(
                "Error: provide search text, or --reindex to rebuild the index.",
                err=True,
            )
            raise typer.Exit(code=2)

        try:
            # One run past the limit shows whether the list was cut.
            hits = search_content(
                conn,
                text,
                limit=limit + 1,
                since=since,
                until=until,
                status=status,
                stream=stream,
            )
            truncated = len(hits) > limit
            hits = hits[:limit]
            partial = partly_indexed_runs(conn, since=since, until=until, status=status)
        except ContentIndexUnavailableError as exc:
            typer.echo(f"Error: {exc}", err=True)
            raise typer.Exit(code=1) from exc
        except EmptyQueryError as exc:
            typer.echo("Error: empty query.", err=True)
            raise typer.Exit(code=2) from exc
        except ContentSearchError as exc:
            typer.echo(f"Error: {exc}", err=True)
            raise typer.Exit(code=1) from exc

        if json_output:
            typer.echo(
                json.dumps(
                    search_record(hits, truncated, partial),
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return

        if not hits:
            if not has_indexed_runs(conn):
                typer.echo(
                    "No matches: no capsule is indexed yet. Run `nova search --reindex` "
                    "first (`nova capture` does not index; `nova serve` does)."
                )
                return
            typer.echo("No matches in the indexed text." if partial.total else "No matches.")
            _echo_incomplete(partial)
            return
        for h in hits:
            meta = " ".join(
                p for p in [h.created_at or "", h.status or ""] if p
            )
            typer.echo(printable(f"{h.run_id}  {meta}".rstrip()))
            for m in h.matches:
                loc = f"{m.stream}:{m.ref}" + (
                    f":{m.line_no}" if m.line_no is not None else ""
                )
                typer.echo(f"  {printable(loc)}")
                typer.echo(f"    {printable(m.snippet)}")
            if h.matches_truncated:
                typer.echo("  … more matches in this run (truncated)")
            typer.echo("")
        if truncated:
            typer.echo(
                f"More runs match than the {limit} shown; raise --limit (max 200) "
                "or narrow the search."
            )
        _echo_incomplete(partial)
    finally:
        conn.close()
