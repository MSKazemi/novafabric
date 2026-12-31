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

"""``nova eval offline`` — trace-first zero-token offline eval (NF-009, ADR-0099).

Runs a structural check over a stored capsule with **zero model calls** and prints (or
seals) a ``code`` ``Score``:

    nova eval offline --capsule <dir> --check coverage --declared-tools a,b,c [--emit-score]
    nova eval offline --capsule <dir> --check contract --schema schema.json [--field output]
    nova eval offline --capsule <dir> --check metamorphic --spec check-spec.yaml [--emit-score]

``--emit-score`` records the Score in ``<capsule>/scores.jsonl``; a sealed capsule is not
changed and the Score goes to the score store. The ``metamorphic`` check is driven by a
declarative check-spec (``schemas/features/metamorphic-check-v0.schema.json``) passed via
``--spec``.
"""

from __future__ import annotations

import json
from enum import Enum
from pathlib import Path
from typing import Annotated, Any

import jsonschema  # type: ignore[import-untyped]
import typer
import yaml
from rich.console import Console

from novafabric import _bounded_yaml
from novafabric._capsule_incomplete import is_unfinished_capture
from novafabric.cli._capsule_check import require_readable_seal
from novafabric.cli._markup import safe as escape
from novafabric.cli._output import emit_json
from novafabric.eval.offline import (
    CapsuleRecordError,
    ContractSchemaError,
    MetamorphicSpecError,
    NothingEvaluatedError,
    run_contract,
    run_coverage,
    run_metamorphic_spec,
)
from novafabric.eval.score_store import (
    ScoreStoreError,
    append_capsule_score,
    score_target,
)

console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)


class OfflineCheck(str, Enum):
    coverage = "coverage"
    contract = "contract"
    metamorphic = "metamorphic"


def _load_schema(path: Path) -> Any:
    try:
        schema_obj = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(schema_obj, (dict, bool)):
            raise ValueError("a JSON Schema is an object or a boolean")
        jsonschema.Draft202012Validator.check_schema(schema_obj)
    except jsonschema.SchemaError as exc:
        raise typer.BadParameter(
            f"{path}: not a valid JSON Schema: {exc.message}", param_hint="--schema"
        ) from exc
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(f"{path}: {exc}", param_hint="--schema") from exc
    return schema_obj


def _load_spec(path: Path) -> dict[str, Any]:
    try:
        spec_obj = _bounded_yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise typer.BadParameter(f"{path}: {exc}", param_hint="--spec") from exc
    if not isinstance(spec_obj, dict):
        raise typer.BadParameter("check-spec must be a mapping", param_hint="--spec")
    return spec_obj


def offline_cmd(
    capsule: Annotated[Path, typer.Option(help="Capsule directory to check.")],
    check: Annotated[OfflineCheck, typer.Option(help="coverage|contract|metamorphic.")],
    declared_tools: Annotated[
        str | None, typer.Option(help="Comma-separated declared tools (coverage).")
    ] = None,
    schema: Annotated[
        Path | None,
        typer.Option(
            help="JSON-schema file (contract). Validated offline: a $ref outside the "
            "file is never fetched and exits 2.",
        ),
    ] = None,
    spec: Annotated[
        Path | None,
        typer.Option(help="Metamorphic check-spec YAML/JSON (metamorphic)."),
    ] = None,
    field: Annotated[str, typer.Option(help="Record field to validate (contract).")] = "output",
    records_file: Annotated[
        str, typer.Option(help="JSONL file within the capsule (contract).")
    ] = "tool-calls.jsonl",
    emit_score: Annotated[
        bool, typer.Option("--emit-score", help="Record the Score (sealed capsule: score store).")
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Emit the Score as JSON.")] = False,
) -> None:
    """Run a zero-token structural check over a stored capsule (NF-009)."""
    if not capsule.is_dir():
        raise typer.BadParameter(f"not a capsule directory: {capsule}")
    if emit_score:
        try:
            score_target(capsule)  # refuse before the check runs
        except ScoreStoreError as exc:
            raise typer.BadParameter(str(exc)) from exc
    require_readable_seal(capsule, code=2)

    try:
        if check is OfflineCheck.coverage:
            if not declared_tools:
                raise typer.BadParameter("coverage requires --declared-tools")
            tools = [t.strip() for t in declared_tools.split(",") if t.strip()]
            if not tools:
                raise typer.BadParameter("--declared-tools names no tool")
            # With neither file there is no run here to score. A records-only directory and
            # an unfinished capture (which has its own refusal) stay with run_coverage.
            if not (
                any((capsule / n).exists() for n in ("capsule.yaml", "tool-calls.jsonl"))
                or is_unfinished_capture(capsule)
            ):
                raise typer.BadParameter(
                    "nothing was evaluated: the directory has no capsule.yaml and no "
                    "tool-calls.jsonl",
                    param_hint="--capsule",
                )
            score = run_coverage(capsule, tools)
        elif check is OfflineCheck.contract:
            if schema is None:
                raise typer.BadParameter("contract requires --schema")
            schema_obj = _load_schema(schema)
            try:
                score = run_contract(
                    capsule,
                    schema_obj,
                    field=field,
                    records_file=records_file,
                    require_evidence=True,
                )
            except ContractSchemaError as exc:
                raise typer.BadParameter(str(exc), param_hint="--schema") from exc
        else:  # metamorphic
            if spec is None:
                raise typer.BadParameter("metamorphic requires --spec")
            spec_obj = _load_spec(spec)
            try:
                score = run_metamorphic_spec(capsule, spec_obj, require_evidence=True)
            except MetamorphicSpecError as exc:
                raise typer.BadParameter(str(exc)) from exc
    except (CapsuleRecordError, NothingEvaluatedError) as exc:
        raise typer.BadParameter(str(exc), param_hint="--capsule") from exc

    if as_json:
        emit_json(score.model_dump_json(exclude_none=True))
    else:
        source = score.source.value
        console.print(
            f"{escape(score.name)} = {escape(score.value)}  (source={escape(source)}, "
            f"zero-token)"
        )

    if emit_score:
        recorded = escape(append_capsule_score(capsule, score))
        err_console.print(f"[green]Recorded[/green] {escape(score.score_id)} → {recorded}")
