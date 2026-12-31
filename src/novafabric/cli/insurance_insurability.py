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

"""``nova insurance insurability`` — NF-390 classification evidence (ADR-0170 P4, experimental).

Maps each recorded risk signal of a run to ``affirmative | silent | excluded |
unknown`` against a coverage map someone **declared**, and prints the record
(:mod:`novafabric.risk_transfer.insurability`). The declared class is copied;
a signal the map does not name is ``unknown``. NovaFabric decides nothing: no
insurability verdict, no coverage decision.

Signals come from ``--signals`` when given; otherwise from the capsule's
recorded NF-381 loss features (``facets.risk_transfer.actuarial``) that record
an occurrence. A capsule with neither has no recorded signal — which is *not
recorded*, never *no risk*.

**Read-only.** Nothing on disk changes: ``facets.risk_transfer`` has no
``insurability`` field yet (adding one is a later slice), so there is no
``--write``.

Registered on the ``insurance`` group by :mod:`novafabric.cli.main`.

**Exit codes.** ``0`` the classification was recorded (``excluded`` and
``unknown`` are recorded facts, not failures). ``2`` usage or input error: no
such capsule, unreadable/oversize/malformed input, an unknown key, a
duplicate signal, a non-digest reference, or a map entry declaring
``unknown``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import typer
import yaml
from rich.console import Console
from rich.table import Table

from novafabric import _bounded_yaml
from novafabric.cli._markup import safe as escape
from novafabric.cli.insurance import IN_MISSION_BOUNDARY, MAX_INPUT_BYTES, MAX_MANIFEST_BYTES

console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)

_MANIFEST_NAME = "capsule.yaml"
SIGNAL_SOURCE_DECLARED = "declared"
SIGNAL_SOURCE_CAPSULE = "capsule_loss_features"


class _InputError(Exception):
    """A user-facing input problem; printed and mapped to exit 2."""


def _fail(message: str) -> typer.Exit:
    err_console.print(f"[red]{escape(message)}[/red]", soft_wrap=True)
    return typer.Exit(2)


def _read_bounded(path: Path, cap: int) -> bytes:
    """Read at most ``cap`` bytes of a regular file; refuse anything larger."""
    try:
        if not path.is_file():
            raise _InputError(f"{path} is not a regular file")
        with path.open("rb") as fh:
            data = fh.read(cap + 1)
    except OSError as exc:
        raise _InputError(f"could not read {path}: {exc.strerror or exc}") from exc
    if len(data) > cap:
        raise _InputError(f"{path.name} exceeds {cap} bytes")
    return data


def _load_json(raw: bytes, name: str) -> Any:
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise _InputError(f"{name} is not valid JSON: {exc}") from exc
    except RecursionError as exc:
        raise _InputError(f"{name} is nested too deeply to read") from exc


def _read_manifest(capsule_dir: Path) -> dict[str, Any]:
    raw = _read_bounded(capsule_dir / _MANIFEST_NAME, MAX_MANIFEST_BYTES)
    try:
        data = _bounded_yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise _InputError(f"could not parse {_MANIFEST_NAME}: {exc}") from exc
    except RecursionError as exc:
        raise _InputError(f"{_MANIFEST_NAME} is nested too deeply to read") from exc
    if not isinstance(data, dict):
        raise _InputError(f"{_MANIFEST_NAME} is not a mapping")
    return data


def _capsule_signals(manifest: dict[str, Any]) -> list[Any]:
    """Signals from the capsule's recorded loss features; ``[]`` when none are recorded.

    A malformed actuarial block is an input error, not "no signals": dropping
    it would report a run with recorded loss features as one with none.
    """
    from novafabric.risk_transfer import ActuarialBlock, signals_from_loss_features

    facets = manifest.get("facets")
    facet = facets.get("risk_transfer") if isinstance(facets, dict) else None
    if facet is None:
        return []
    if not isinstance(facet, dict):
        raise _InputError("facets.risk_transfer is not a mapping")
    block = facet.get("actuarial")
    if block is None:
        return []
    if not isinstance(block, dict):
        raise _InputError("facets.risk_transfer.actuarial is not a mapping")
    actuarial = ActuarialBlock.model_validate(block)
    return list(signals_from_loss_features(actuarial.loss_features))


def _input_errors() -> tuple[type[BaseException], ...]:
    from pydantic import ValidationError

    from novafabric.risk_transfer import (
        DeterminationFieldRejectedError,
        InconsistentClassificationError,
        InvalidInsurabilityInputError,
        InvalidReferenceError,
        UnboundedFieldError,
        UnquantifiedFeatureError,
    )

    return (
        _InputError,
        ValidationError,
        ValueError,
        TypeError,
        DeterminationFieldRejectedError,
        InconsistentClassificationError,
        InvalidInsurabilityInputError,
        InvalidReferenceError,
        UnboundedFieldError,
        UnquantifiedFeatureError,
    )


def _short(ref: str | None) -> str:
    return "-" if not ref else f"{ref[:19]}…"


def insurability_cmd(
    capsule: Annotated[str, typer.Option("--capsule", help="Capsule directory or run id.")],
    coverage_map: Annotated[
        Path,
        typer.Option(
            "--map",
            help="Declared coverage map JSON: {label?, entries: [{signal, class "
            "(affirmative|silent|excluded), clause_ref?}]}. Its sha256 becomes coverage_map_ref.",
        ),
    ],
    signals: Annotated[
        Path | None,
        typer.Option(
            "--signals",
            help="Recorded risk signals JSON: {signals: [{signal, evidence_refs?}]} (or a list). "
            "Default: the capsule's facets.risk_transfer.actuarial loss features that record "
            "an occurrence.",
        ),
    ] = None,
    json_out: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
) -> None:
    """Classify recorded risk signals against a declared coverage map (NF-390) — decides nothing.

    \b
    Examples:
      nova insurance insurability --capsule run_1 --map coverage-map.json
      nova insurance insurability --capsule run_1 --map coverage-map.json \\
          --signals signals.json --json
    """
    from novafabric.cli._capsule_ref import (
        CapsuleRefError,
        capsule_path_field,
        resolve_capsule_ref,
    )
    from novafabric.risk_transfer import build_insurability, parse_signals

    try:
        capsule_dir = resolve_capsule_ref(capsule)
    except CapsuleRefError as exc:
        raise _fail(str(exc)) from exc

    try:
        manifest = _read_manifest(capsule_dir)
        map_raw = _read_bounded(coverage_map, MAX_INPUT_BYTES)
        if signals is not None:
            recorded = parse_signals(
                _load_json(_read_bounded(signals, MAX_INPUT_BYTES), signals.name)
            )
            source = SIGNAL_SOURCE_DECLARED
        else:
            recorded = _capsule_signals(manifest)
            source = SIGNAL_SOURCE_CAPSULE
        record = build_insurability(coverage_map=map_raw, signals=recorded)
    except _input_errors() as exc:
        raise _fail(f"Invalid insurability input: {exc}") from exc

    body = record.model_dump(mode="json", by_alias=True, exclude_none=True)
    counts = record.class_counts()

    if json_out:
        print(
            json.dumps(
                {
                    "insurability": body,
                    "signal_source": source,
                    "class_counts": counts,
                    **capsule_path_field(capsule_dir),
                    "in_mission_boundary": IN_MISSION_BOUNDARY,
                },
                indent=2,
            )
        )
        raise typer.Exit(0)

    console.print(f"coverage_map_ref: {escape(body['coverage_map_ref'])}")
    console.print(f"signal source: {escape(source)}")
    if not body["classifications"]:
        console.print(
            "No recorded risk signals (absent means not recorded — not that the run "
            "carries no risk)."
        )
    else:
        table = Table(title="Insurability classification (declared map; not a coverage decision)")
        for col in ("signal", "class", "basis_ref", "clause_ref", "evidence"):
            table.add_column(col)
        for item in body["classifications"]:
            table.add_row(
                escape(item["signal"]),
                item["class"],
                _short(item.get("basis_ref")),
                _short(item.get("clause_ref")),
                str(len(item.get("evidence_refs", []))),
            )
        console.print(table)
        console.print(
            "counts: "
            + ", ".join(f"{name}={counts[name]}" for name in sorted(counts))
            + " [dim](unknown = the declared map does not name the signal; it is not a "
            "finding that the risk is uninsured)[/dim]"
        )
    console.print(f"[dim]{escape(IN_MISSION_BOUNDARY)}[/dim]", soft_wrap=True)


__all__ = ["SIGNAL_SOURCE_CAPSULE", "SIGNAL_SOURCE_DECLARED", "insurability_cmd"]
