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
"""nova rebuild-metadata-db — recover metadata DB from chain log (FR-04).

Uses checkpoint-based replay: reads the latest .checkpoint.ndjson per
(tenant, run_id) and fetches only delta commits since the last checkpoint.
Completes in minutes from the checkpoint, not hours from ListObjectsV2.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console

from novafabric.cli._markup import safe
from novafabric.cli._path_arg import require_local_path

app = typer.Typer(name="rebuild-metadata-db", add_completion=False)
console = Console(emoji=False)


@app.callback(invoke_without_command=True)
def rebuild_metadata_db(
    prefix: Annotated[
        str,
        typer.Option(
            help="Tenant or tenant/run_id to scan, matched on whole components "
            "(acme never includes acme-eu; empty = all tenants).",
        ),
    ] = "",
    target_db: Annotated[
        str,
        typer.Option(
            help="Path to output SQLite database.  Defaults to nova-metadata-rebuild.db.",
        ),
    ] = "nova-metadata-rebuild.db",
    backend: Annotated[
        str,
        typer.Option(
            help="Storage backend: s3 | minio | ceph_rgw. azure_blob and gcs have no "
            "bucket setting yet; local is refused.",
            envvar="NOVA_OCS_BACKEND",
        ),
    ] = "local",
    data_dir: Annotated[
        Optional[str],
        typer.Option(
            help="Not supported: no object-store backend reads a local directory "
            "(the `local` backend is in-memory). Exits 2; kept so older scripts "
            "fail loudly instead of rebuilding nothing.",
            hidden=True,
        ),
    ] = None,
) -> None:
    """Rebuild the metadata database from the manifest chain log.

    Disaster-recovery path: replays the checkpoint and delta logs to
    reconstruct the metadata DB in minutes without touching capsule files.

    Scope: global (affects the whole metadata store).

    The source must be the WORM store that holds the chain log; the default
    `local` backend is an in-memory test adapter and is refused (exit 2).
    NOVA_S3_BUCKET names the bucket; minio and ceph_rgw also need
    NOVA_S3_ENDPOINT_URL. The gcs and azure_blob backends have no
    bucket or container setting yet.

    \b
    Examples:
      # Rebuild every tenant from an S3 Object Lock bucket
      NOVA_S3_BUCKET=nova-capsules nova rebuild-metadata-db --backend s3

      # One tenant from MinIO
      NOVA_S3_BUCKET=nova-capsules NOVA_S3_ENDPOINT_URL=http://minio:9000 \\
        nova rebuild-metadata-db --backend minio --prefix acme --target-db acme.db
    """
    require_local_path(data_dir, "--data-dir")
    require_local_path(target_db, "--target-db")
    from novafabric.object_capsule_store._failure import store_failure_text
    from novafabric.object_capsule_store.backend_router import make_adapter
    from novafabric.object_capsule_store.rebuild import (
        RebuildListingError,
        RebuildSourceError,
        require_durable_source,
    )
    from novafabric.object_capsule_store.rebuild import rebuild_metadata_db as _rebuild

    if data_dir is not None:
        # It used to be forwarded as make_adapter(data_dir=...): ignored by the
        # in-memory `local` adapter (an empty "Done") and a TypeError everywhere else.
        console.print(
            "[red]Error:[/red] --data-dir is not supported: no object-store backend "
            "reads a local directory. Rebuild from the WORM store that holds the chain "
            "log (--backend s3|minio|ceph_rgw|azure_blob|gcs).",
            highlight=False,
        )
        raise typer.Exit(code=2)
    try:
        adapter = make_adapter(backend=backend)
    except Exception as exc:
        console.print(
            f"[red]Error initialising backend {safe(repr(backend))}: "
            f"{safe(store_failure_text(exc))}[/red]"
        )
        raise typer.Exit(code=1) from exc
    try:
        require_durable_source(adapter)
    except RebuildSourceError as exc:
        console.print(f"[red]Error:[/red] {safe(exc)}", highlight=False)
        raise typer.Exit(code=2) from exc

    target_path = Path(target_db)
    prefix_display = prefix or "(all)"
    console.print(
        f"[bold]Rebuilding metadata DB[/bold] prefix={safe(repr(prefix_display))} "
        f"→ {safe(target_path)}"
    )

    try:
        report = _rebuild(adapter=adapter, prefix=prefix, target_db=str(target_path))
    except RebuildListingError as exc:
        console.print(
            f"[red]Error:[/red] {safe(exc)}. {safe(target_path)} was not written.",
            highlight=False,
            soft_wrap=True,
        )
        raise typer.Exit(code=1) from exc

    console.print(f"  capsules found : {report.capsules_found:,}")
    console.print(f"  elapsed        : {report.time_to_replay_seconds:.2f}s")
    if report.integrity_warnings:
        console.print(
            f"  [yellow]warnings ({len(report.integrity_warnings)})[/yellow]:"
        )
        for w in report.integrity_warnings[:20]:
            console.print(f"    [yellow]• {safe(w)}[/yellow]")
        if len(report.integrity_warnings) > 20:
            console.print(f"    … and {safe(len(report.integrity_warnings) - 20)} more")
    else:
        console.print("  [green]no integrity warnings[/green]")
    if report.failures:
        console.print(
            f"[red]Incomplete:[/red] {safe(report.failures)} chain(s) or commit(s) could not "
            f"be rebuilt; {safe(target_path)} is missing capsules (see the warnings).",
            highlight=False,
            soft_wrap=True,
        )
        raise typer.Exit(code=1)
    console.print(f"[green]Done.[/green] Database written to {safe(target_path)}")
