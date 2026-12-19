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

"""``nova eval import-inspect`` / ``export-inspect`` — Inspect-AI log interop (NF-024).

Score-level bridge (ADR-0108): import an Inspect AI JSON eval log's scorer
results into a capsule's ``scores.jsonl`` (provenance-stamped, unmapped fields
preserved under ``extensions/org.inspect/``), and export a capsule's score log
as an Inspect-compatible JSON log. Pure stdlib parsing — no ``inspect-ai``
dependency.
"""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
from typing import Annotated, Optional

import typer
from rich.console import Console

from novafabric.cli._markup import safe
from novafabric.cli._output import emit_json

console = Console()


def import_inspect_cmd(
    log: Annotated[
        Path, typer.Argument(help="Inspect AI eval log (JSON log format).")
    ],
    capsule: Annotated[
        Path,
        typer.Option(
            "--capsule",
            help="Capsule directory to import scores into (created if missing).",
        ),
    ],
) -> None:
    """Import an Inspect-AI JSON eval log's scores into a capsule (NF-024).

    Maps each sample scorer result to an evidence-grade Score in the capsule's
    scores.jsonl, or the score store when the capsule is sealed (source stamped
    inspect-ai). Fields with no Score target are
    preserved in extensions/org.inspect/import.json, or named there in
    "omitted" and not copied when they can hold prompts, outputs or other free
    text. None is silently dropped. A conformance summary is printed.

    A sealed capsule is refused, with nothing written, when the import would
    change a file its seal covers; other files are added and reported as not
    covered. A capsule that is a symlink, or holds one, is refused.

    \b
    Examples:
      nova eval import-inspect ./logs/hello.json --capsule ./my-capsule
    """
    from novafabric._capsule_fs import (
        CapsuleLinkError,
        make_capsule_dir,
        refuse_capsule_links,
        replace_capsule_file,
    )
    from novafabric.capsule._manifest_write import is_sealed, seal_protects
    from novafabric.eval.dataset_provenance import (
        DatasetProvenanceFacet,
        facet_relpath,
        write_facet,
    )
    from novafabric.eval.inspect_interop import (
        IMPORT_RECORD_PATH,
        InspectLogError,
        import_inspect_log,
    )
    from novafabric.eval.score_store import (
        ScoreStoreError,
        append_capsule_score,
        score_target,
    )
    from novafabric.eval.scores import SCORES_FILENAME

    # Refuse a planted link before the first write, not at whichever write meets it.
    if capsule.is_symlink():
        raise CapsuleLinkError(f"capsule {capsule} is a symlink; import-inspect never follows one")
    if capsule.is_dir():
        refuse_capsule_links(capsule, operation="import-inspect")

    try:
        result = import_inspect_log(log)
    except (FileNotFoundError, InspectLogError) as exc:
        raise typer.BadParameter(str(exc)) from exc

    # NF-028 tie-in: the dataset facet (no hashes in Inspect logs → unknown).
    name = result.provenance.dataset_name
    facet = DatasetProvenanceFacet(name=name, status="unknown") if name else None
    record_rel = PurePosixPath(IMPORT_RECORD_PATH)
    targets = [record_rel.as_posix()]
    if result.scores:
        try:
            score_target(capsule)  # a sealed capsule's scores go to the store
        except ScoreStoreError as exc:
            raise typer.BadParameter(str(exc)) from exc
        if not is_sealed(capsule):
            targets.append(SCORES_FILENAME)
    if facet:
        targets.append(facet_relpath(facet.name).as_posix())
    covered = [rel for rel in targets if seal_protects(capsule, rel)]
    if covered:
        raise typer.BadParameter(
            f"{capsule} is sealed and the import would change what the seal covers: "
            f"{', '.join(covered)}. Nothing was written."
        )

    capsule.mkdir(parents=True, exist_ok=True)
    for parent in reversed(record_rel.parents[:-1]):
        make_capsule_dir(capsule, parent, operation="import-inspect")
    log_path = str(capsule / SCORES_FILENAME)
    for score in result.scores:
        log_path = append_capsule_score(capsule, score)

    # Preserve the honesty ledger under the org.inspect extension namespace.
    record_path = capsule / IMPORT_RECORD_PATH
    record = json.dumps(result.model_dump(exclude={"scores"}), indent=2, default=str)
    replace_capsule_file(capsule, record_rel, record.encode("utf-8"), operation="import-inspect")

    if facet:
        write_facet(capsule, facet)

    prov = result.provenance
    console.print(
        f"Imported [bold]{len(result.scores)}[/bold] score(s) from Inspect log "
        f"[bold]{safe(prov.task or log.name)}[/bold] (model: {safe(prov.model or '-')}) "
        f"into {safe(log_path)}"
    )
    console.print(
        f"Conformance: mapping v{safe(prov.mapping_version)}, "
        f"log version {safe(prov.log_version)}; "
        f"{len(result.unmapped)} unmapped field(s) preserved, "
        f"{len(result.omitted)} content field(s) omitted (not copied) — "
        f"see {safe(record_path)}"
    )


def export_inspect_cmd(
    capsule: Annotated[
        Path, typer.Argument(help="Capsule directory whose scores.jsonl to export.")
    ],
    output: Annotated[
        Optional[Path],
        typer.Option("--output", "-o", help="Write the Inspect JSON log here (default: stdout)."),
    ] = None,
) -> None:
    """Export a capsule's scores.jsonl as an Inspect-compatible JSON log (NF-024).

    A capsule without scores exports a valid empty log. If the capsule was
    itself imported from Inspect, the preserved header (task/model/run id)
    is restored.

    \b
    Examples:
      nova eval export-inspect ./my-capsule -o inspect-log.json
    """
    from novafabric.eval.inspect_interop import export_inspect_log

    if not capsule.is_dir():
        raise typer.BadParameter(f"not a capsule directory: {capsule}")

    log = export_inspect_log(capsule)
    payload = json.dumps(log, indent=2)
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(payload + "\n", encoding="utf-8")
        console.print(f"Wrote Inspect log ({len(log['samples'])} sample(s)) to {safe(output)}")
    else:
        emit_json(payload)
