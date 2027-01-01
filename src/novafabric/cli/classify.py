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
"""CLI for the AI system risk-tier classifier (ADR-0056).

Commands:
  nova classify run              — classify a system from flags or a YAML file
  nova classify list-vocabularies — list available vocabulary versions
  nova classify from-capsule     — classify from captured capsule metadata
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import typer
import yaml
from pydantic import ValidationError
from rich.console import Console
from rich.table import Table

from novafabric import _bounded_yaml
from novafabric import _paths as _nf_paths
from novafabric._capsule_fs import read_required_capsule_member
from novafabric._safe_path import is_safe_path_segment
from novafabric.cli._markup import safe as escape
from novafabric.cli._path_arg import require_local_path
from novafabric.governance import AISystemRecord, ClassificationResult, RiskTierClassifier
from novafabric.governance.capsule_record import CapsuleSystemError, record_from_manifest
from novafabric.governance.classifier import _DEFAULT_VOCAB_DIR
from novafabric.registry.runs_cache import run_id_of

app = typer.Typer(
    name="classify",
    help="Classify an AI system's risk tier (EU AI Act, NIST AI RMF, OMB M-24-10).",
    no_args_is_help=True,
)

console = Console(emoji=False)

_TIER_COLOUR: dict[str, str] = {
    "prohibited": "red",
    "high_risk": "yellow",
    "limited_risk": "cyan",
    "minimal_risk": "green",
}

_IMPACT_COLOUR: dict[str, str] = {
    "critical": "red",
    "high": "yellow",
    "medium": "cyan",
    "low": "green",
}


def _refuse(message: str) -> typer.Exit:
    """Report unusable input. Exit 2: exit 1 is the "prohibited tier" verdict."""
    console.print(f"x {message}", markup=False, highlight=False)
    return typer.Exit(code=2)


def _load_yaml(text: str | bytes, source: str) -> Any:
    try:
        return _bounded_yaml.safe_load(text)
    except (yaml.YAMLError, ValueError) as exc:  # ValueError: bad UTF-8, bad date
        mark = getattr(exc, "problem_mark", None)
        where = f" (line {mark.line + 1})" if mark is not None else ""
        raise _refuse(f"{source} is not valid YAML{where}.") from exc


def _build_record(data: dict[str, Any]) -> AISystemRecord:
    try:
        return AISystemRecord.model_validate(data)
    except ValidationError as exc:
        fields = ", ".join(sorted({str(e["loc"][0]) for e in exc.errors() if e["loc"]}))
        raise _refuse(f"Invalid input field(s): {fields}") from exc


def _render_result(result: ClassificationResult, name: str) -> None:
    """Render a :class:`ClassificationResult` as a rich table."""
    tier_colour = _TIER_COLOUR.get(result.eu_ai_act_tier, "white")
    impact_colour = _IMPACT_COLOUR.get(result.nist_rmf_impact, "white")

    table = Table(title=f"Risk Classification — {escape(name)}", show_header=True)
    table.add_column("Framework", style="bold")
    table.add_column("Result")

    table.add_row(
        "EU AI Act — Tier",
        f"[{tier_colour}]{result.eu_ai_act_tier.upper()}[/{tier_colour}]",
    )
    table.add_row("EU AI Act — Role", result.eu_ai_act_role)

    if result.eu_ai_act_annex_iii_items:
        items_text = "\n".join(
            escape(f"  [{i.item_id}] {i.description}") for i in result.eu_ai_act_annex_iii_items
        )
        table.add_row("EU AI Act — Matched Items", items_text)

    table.add_row(
        "NIST AI RMF — Impact",
        f"[{impact_colour}]{result.nist_rmf_impact.upper()}[/{impact_colour}]",
    )

    if result.omb_flags:
        table.add_row("OMB M-24-10 — Flags", ", ".join(result.omb_flags))
    else:
        table.add_row("OMB M-24-10 — Flags", "[dim](none)[/dim]")

    table.add_row("Vocabulary version", result.vocabulary_version)
    console.print(table)
    console.print()
    console.print("[bold]Rationale[/bold]")
    console.print(result.rationale, markup=False)


@app.command("run")
def classify_run(
    input: Optional[Path] = typer.Option(
        None, "--input", "-i", help="YAML file describing the AI system"
    ),
    name: Optional[str] = typer.Option(None, "--name", help="AI system name"),
    domain: Optional[str] = typer.Option(None, "--domain", help="Use-case domain"),
    context: Optional[str] = typer.Option(None, "--context", help="Deployment context"),
    description: Optional[str] = typer.Option(
        None, "--description", help="Free-text description of the system"
    ),
    uses_biometrics: bool = typer.Option(
        False,
        "--biometrics/--no-biometrics",
        help=(
            "The system uses biometric data. Ignored with --input "
            "(set uses_biometrics in the YAML)."
        ),
    ),
    affects_rights: bool = typer.Option(
        False,
        "--affects-rights/--no-affects-rights",
        help=(
            "The system affects fundamental rights. Ignored with --input "
            "(set affects_fundamental_rights in the YAML)."
        ),
    ),
    is_general_purpose: bool = typer.Option(
        False,
        "--general-purpose/--no-general-purpose",
        help=(
            "The system is a general-purpose AI model. Ignored with --input "
            "(set is_general_purpose in the YAML)."
        ),
    ),
    role: str = typer.Option(
        "deployer",
        "--role",
        help="Operator role: provider or deployer. Ignored with --input (set operator_role).",
    ),
    subject_count: Optional[int] = typer.Option(
        None,
        "--subject-count",
        help=(
            "Estimated number of persons affected. Ignored with --input "
            "(set subject_count_estimate)."
        ),
    ),
    output_json: bool = typer.Option(False, "--json", help="Output raw JSON"),
) -> None:
    """Classify an AI system's risk tier.

    Assesses risk against EU AI Act Annex III prohibited/high-risk lists,
    NIST AI RMF impact levels, and OMB M-24-10 minimum practices.

    Scope: single system description (from flags or YAML file).

    \b
    Examples:
      # Classify from command-line flags
      nova classify run --name "My Agent" --domain "customer support" --context "chatbot"

      # Classify from a YAML file
      nova classify run --input system.yaml
    """
    if input is not None:
        if not input.exists():
            console.print(f"[red]x[/red] File not found: {escape(str(input))}", soft_wrap=True)
            raise typer.Exit(code=2)
        try:
            raw = input.read_bytes()
        except OSError as exc:
            raise _refuse(f"Cannot read {input}: {exc.strerror}") from exc
        data = _load_yaml(raw, str(input))
        if not isinstance(data, dict):
            console.print("[red]x[/red] Input YAML did not parse as a mapping.")
            raise typer.Exit(code=2)
        # CLI flags override file values when supplied explicitly
        if name is not None:
            data["name"] = name
        if domain is not None:
            data["use_case_domain"] = domain
        if context is not None:
            data["deployment_context"] = context
        if description is not None:
            data["description"] = description
        # A key the record does not have is a description we would silently
        # drop (``uses_biometric``), and the result would read as a clean tier.
        unknown = sorted(str(k) for k in data if k not in AISystemRecord.model_fields)
        if unknown:
            console.print(
                f"x Unknown field(s) in {input}: {', '.join(unknown)}. "
                f"Known fields: {', '.join(AISystemRecord.model_fields)}",
                markup=False,
                highlight=False,
            )
            raise typer.Exit(code=2)
        record = _build_record(data)
    else:
        # Build from flags — all three required
        missing = []
        if not name:
            missing.append("--name")
        if not domain:
            missing.append("--domain")
        if not context:
            missing.append("--context")
        if missing:
            console.print(
                f"[red]x[/red] Required: {escape(', '.join(missing))} "
                "(or use --input to supply a YAML file)"
            )
            raise typer.Exit(code=2)

        record = _build_record(
            {
                "name": name,
                "description": description or f"{name} operating in {domain}",
                "use_case_domain": domain,
                "deployment_context": context,
                "uses_biometrics": uses_biometrics,
                "affects_fundamental_rights": affects_rights,
                "is_general_purpose": is_general_purpose,
                "operator_role": role,
                "subject_count_estimate": subject_count,
            }
        )

    classifier = RiskTierClassifier()
    result = classifier.classify(record)

    if output_json:
        typer.echo(result.model_dump_json(indent=2))
    else:
        _render_result(result, record.name)

    if result.eu_ai_act_tier == "prohibited":
        raise typer.Exit(code=1)


@app.command("list-vocabularies")
def list_vocabularies() -> None:
    """List available EU AI Act and NIST AI RMF vocabulary versions.

    Scope: global.

    \b
    Examples:
      nova classify list-vocabularies
    """
    vocab_dir = _DEFAULT_VOCAB_DIR
    table = Table(title="Available Vocabularies", show_header=True)
    table.add_column("Framework", style="bold")
    table.add_column("Version file")
    table.add_column("Path")

    for framework_dir in sorted(vocab_dir.iterdir()):
        if not framework_dir.is_dir():
            continue
        for vocab_file in sorted(framework_dir.glob("*.yaml")):
            try:
                with open(vocab_file) as fh:
                    meta = _bounded_yaml.safe_load(fh)
                version = meta.get("version", "?")
                reference = meta.get("reference", meta.get("regulation", ""))
            except Exception:
                version = "?"
                reference = ""
            table.add_row(
                framework_dir.name,
                f"{version} — {reference}",
                str(vocab_file.relative_to(vocab_dir.parent)),
            )

    console.print(table)


def _resolve_capsule(capsule_id: str, data_dir: Optional[Path]) -> Path:  # noqa: UP045
    """The capsule directory for *capsule_id* (an id, or a path to a capsule).

    With ``--data-dir`` the id is looked up under ``<data-dir>/capsules/`` (unchanged).
    Without it, under the store ``nova capture`` writes
    (:func:`novafabric._paths.default_capsule_dir`) — the old ``~/novafabric-data``
    default is a directory capture never writes. An existing directory holding a
    ``capsule.yaml`` is used as given.
    """
    as_path = Path(capsule_id).expanduser()
    if data_dir is None and (as_path / "capsule.yaml").is_file():
        return as_path
    if not is_safe_path_segment(capsule_id):
        return as_path  # never joined to the store: "./<id>" would be the store's copy
    root = data_dir / "capsules" if data_dir is not None else _nf_paths.default_capsule_dir()
    return root / capsule_id


@app.command("from-capsule")
def from_capsule(
    capsule_id: str = typer.Argument(
        ..., help="Run capsule ID to classify from, or the path to a capsule directory"
    ),
    data_dir: Optional[Path] = typer.Option(  # noqa: UP045
        None,
        "--data-dir",
        help=(
            "Data root holding a capsules/ directory. Default: the capsules "
            "`nova capture` writes ($NOVAFABRIC_CAPSULE_DIR, else "
            "$NOVAFABRIC_HOME/capsules)."
        ),
    ),
    output_json: bool = typer.Option(False, "--json", help="Output raw JSON"),
) -> None:
    """Classify an AI system from captured capsule metadata.

    Reads the ``asset`` block of the capsule's ``capsule.yaml``. ``asset.domain``
    and ``asset.description`` are required: without them the command exits 2 and
    classifies nothing. ``nova capture`` does not write this block.

    Scope: single capsule.

    \b
    Examples:
      nova classify from-capsule 01HXAY7M5JZ8R7K4P9DPBYK2WX
      nova classify from-capsule path/to/my-capsule/
    """
    require_local_path(data_dir, "--data-dir")
    capsule_dir = _resolve_capsule(capsule_id, data_dir)
    if not capsule_dir.exists():
        console.print(
            f"[red]x[/red] Capsule directory not found: {escape(str(capsule_dir))}", soft_wrap=True
        )
        raise typer.Exit(code=2)

    # Present but unusable (a link, FIFO, directory): CapsuleRequiredFileError
    # (exit 2 with an error line), never a classification of an empty manifest.
    manifest_text = read_required_capsule_member(
        capsule_dir / "capsule.yaml", operation="nova classify"
    )
    if manifest_text is None:
        console.print(
            f"[red]x[/red] capsule.yaml not found in: {escape(str(capsule_dir))}", soft_wrap=True
        )
        raise typer.Exit(code=2)

    manifest = _load_yaml(manifest_text, "capsule.yaml")

    if not isinstance(manifest, dict):
        console.print("[red]x[/red] capsule.yaml did not parse as a mapping.")
        raise typer.Exit(code=2)

    try:
        record = record_from_manifest(manifest, run_id_of(manifest, capsule_dir.name))
    except CapsuleSystemError as exc:
        raise _refuse(str(exc)) from exc

    classifier = RiskTierClassifier()
    result = classifier.classify(record)
    result = result.model_copy(update={"classification_capsule_id": capsule_dir.name})

    if output_json:
        typer.echo(result.model_dump_json(indent=2))
    else:
        _render_result(result, record.name)

    if result.eu_ai_act_tier == "prohibited":
        raise typer.Exit(code=1)
