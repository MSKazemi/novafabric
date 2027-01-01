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
import os
from pathlib import Path, PurePosixPath
from typing import Annotated, Optional

import typer
from rich.console import Console

from novafabric._oneline import printable
from novafabric.cli._capsule_check import echo_skipped_lines, require_readable_capsule
from novafabric.cli._markup import safe
from novafabric.cli._output import emit_json

console = Console(emoji=False)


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
    scores.jsonl (source stamped inspect-ai). Fields with no Score target are
    preserved in extensions/org.inspect/import.json, or named there in
    "omitted" and not copied when they can hold prompts, outputs or other free
    text. None is silently dropped. A conformance summary is printed.

    Nothing is written into a sealed capsule: its scores go to the score store,
    and the import record and dataset facet are not written, which the command
    says. A directory inside a sealed capsule, and a capsule that is a symlink or
    holds one, are refused.

    One capsule takes one import: a second one would replace the first one's
    import record, so it is refused and nothing is written. So is an import that
    would replace a dataset facet while a legal hold or WORM lock is on the capsule.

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
    from novafabric.capsule._manifest_write import is_sealed, sealed_capsule_containing
    from novafabric.cli._sealed_output import held_output_reason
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
        ScoreTurnBusyError,
        append_capsule_score,
        score_target,
        score_turn,
    )
    from novafabric.eval.scores import SCORES_FILENAME

    # Refuse a planted link before the first write, not at whichever write meets it.
    if capsule.is_symlink():
        raise CapsuleLinkError(f"capsule {capsule} is a symlink; import-inspect never follows one")
    if capsule.is_dir():
        refuse_capsule_links(capsule, operation="import-inspect")
    sealed = is_sealed(capsule)
    outer = None if sealed else sealed_capsule_containing(capsule)
    if outer is not None:
        raise typer.BadParameter(
            f"{capsule} is in the sealed capsule {outer}. Nothing was written."
        )

    # The record is one file: a second import replaced the first one's ledger.
    # A link is not a record: refused above, and replaced, not followed, below.
    def refuse_second_import() -> None:
        earlier = capsule / IMPORT_RECORD_PATH
        if not sealed and earlier.is_file() and not earlier.is_symlink():
            raise typer.BadParameter(
                f"{capsule} already holds an Inspect import ({IMPORT_RECORD_PATH}); "
                "import into another capsule directory. Nothing was written."
            )

    refuse_second_import()

    try:
        result = import_inspect_log(log)
    except (FileNotFoundError, InspectLogError) as exc:
        raise typer.BadParameter(str(exc)) from exc

    # NF-028 tie-in: the dataset facet (no hashes in Inspect logs → unknown).
    name = result.provenance.dataset_name
    facet = DatasetProvenanceFacet(name=name, status="unknown") if name else None
    if result.scores:
        try:
            score_target(capsule)  # a sealed capsule's scores go to the store
        except ScoreStoreError as exc:
            raise typer.BadParameter(str(exc)) from exc

    if facet is not None and not sealed:
        reason = held_output_reason(
            capsule / facet_relpath(facet.name),
            capsule=capsule,
            instead="Import into another capsule directory.",
        )
        if reason is not None:
            raise typer.BadParameter(reason, param_hint="'--capsule'")

    record_path = capsule / IMPORT_RECORD_PATH
    record_rel = PurePosixPath(IMPORT_RECORD_PATH)
    log_path = str(capsule if sealed else capsule / SCORES_FILENAME)
    if not sealed:
        capsule.mkdir(parents=True, exist_ok=True)  # the turn is on the directory
    try:
        with score_turn(capsule):
            # Again: another import may have finished since the first look.
            refuse_second_import()
            if not sealed:
                for parent in reversed(record_rel.parents[:-1]):
                    make_capsule_dir(capsule, parent, operation="import-inspect")
            for score in result.scores:
                log_path = append_capsule_score(capsule, score)

            if not sealed:
                # Preserve the honesty ledger under the org.inspect extension namespace.
                record = json.dumps(result.model_dump(exclude={"scores"}), indent=2, default=str)
                replace_capsule_file(
                    capsule, record_rel, record.encode("utf-8"), operation="import-inspect"
                )
                if facet:
                    write_facet(capsule, facet)
    except ScoreTurnBusyError as exc:
        raise typer.BadParameter(str(exc)) from exc

    prov = result.provenance
    console.print(
        f"Imported [bold]{len(result.scores)}[/bold] score(s) from Inspect log "
        f"[bold]{safe(prov.task or log.name)}[/bold] (model: {safe(prov.model or '-')}) "
        f"into {safe(log_path)}"
    )
    kept = (
        f"{len(result.unmapped)} unmapped field(s) not written, "
        f"{len(result.omitted)} content field(s) omitted (not copied)"
        if sealed
        else f"{len(result.unmapped)} unmapped field(s) preserved, "
        f"{len(result.omitted)} content field(s) omitted (not copied) — "
        f"see {record_path}"
    )
    console.print(
        f"Conformance: mapping v{safe(prov.mapping_version)}, "
        f"log version {safe(prov.log_version)}; {safe(kept)}"
    )
    if sealed:
        console.print(
            "The capsule is sealed: the import record and dataset facet were not "
            "written. Import before sealing to keep them."
        )


def export_inspect_cmd(
    capsule: Annotated[
        Path, typer.Argument(help="Capsule directory whose scores.jsonl to export.")
    ],
    output: Annotated[
        Optional[Path],
        typer.Option(
            "--output",
            "-o",
            help=(
                "Write the Inspect log here: a name ending .eval gets an .eval archive, "
                "any other a JSON log (default: JSON on stdout)."
            ),
        ),
    ] = None,
) -> None:
    """Export a capsule's scores.jsonl as an Inspect-compatible JSON log (NF-024).

    A run that NovaFabric captured itself is written as one sample, also when it
    has no scores. A capsule with no scores and no recorded outcome exports a
    valid empty log. An empty directory, a damaged capsule.yaml or a line of
    scores.jsonl that cannot be read exits 2. If the capsule was itself
    imported from Inspect, the preserved header (task/model/run id) is restored.

    What the log leaves out or does not know is named on stderr and in the log's
    eval.metadata. An .eval output that already exists is left as it is (exit 2).

    \b
    Examples:
      nova eval export-inspect ./my-capsule -o inspect-log.json
      nova eval export-inspect ./my-capsule -o logs/run.eval
    """
    from novafabric.eval.inspect_eval_log import EVAL_LEDGER_PATH, export_eval_archive
    from novafabric.eval.inspect_interop import (
        EXPORT_NOTES_KEY,
        IMPORT_RECORD_PATH,
        InspectLogError,
        export_inspect_log,
    )
    from novafabric.eval.scores import ScoreRecordError

    if not capsule.is_dir():
        raise typer.BadParameter(f"not a capsule directory: {capsule}")

    require_readable_capsule(
        capsule,
        "nova eval export-inspect",
        code=2,
        records=("scores.jsonl", str(IMPORT_RECORD_PATH), EVAL_LEDGER_PATH),
        seal_checked=True,
    )
    skipped: dict[str, int] = {}
    notes: list[str] = []
    # Inspect picks its reader by the file name, so the name picks the format.
    archive = output is not None and output.name.endswith(".eval")
    try:
        if output is not None and archive:
            # It may be the log this capsule was imported from, which holds more.
            if os.path.lexists(output):
                typer.echo(
                    f"error: {printable(output)} already exists; nothing was written", err=True
                )
                raise typer.Exit(code=2)
            output.parent.mkdir(parents=True, exist_ok=True)
            original = export_eval_archive(capsule, output, skipped=skipped, notes=notes)
        else:
            log = export_inspect_log(capsule, skipped=skipped)
            notes = log["eval"]["metadata"][EXPORT_NOTES_KEY]
    except (InspectLogError, ScoreRecordError) as exc:
        typer.echo(f"error: {printable(exc)}", err=True)
        raise typer.Exit(code=2) from exc
    echo_skipped_lines(capsule, skipped, "the Inspect log")
    for note in notes:
        # A model name comes from the capsule, so it is not sent to the terminal raw.
        typer.echo(f"note: {printable(note)}", err=True)
    if output is not None and archive:
        console.print(f"Wrote Inspect .eval log to {safe(output)}")
        if original:
            console.print(
                "It is the imported archive, byte for byte, with its prompts and responses."
            )
        return
    payload = json.dumps(log, indent=2)
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(payload + "\n", encoding="utf-8")
        console.print(f"Wrote Inspect log ({len(log['samples'])} sample(s)) to {safe(output)}")
    else:
        emit_json(payload)
