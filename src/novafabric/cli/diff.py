from __future__ import annotations

import json
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import typer
from rich.console import Console

from novafabric._capsule_fs import read_capsule_member_or_none
from novafabric._oneline import printable
from novafabric._stored_record import StoredRecordError, named_record
from novafabric.cli._capsule_ref import CapsuleRefError, resolve_capsule_ref
from novafabric.cli._cycle_diff import run_cycle_diff
from novafabric.cli._markup import safe
from novafabric.cli._output import emit_json
from novafabric.eval.regression_diff import (
    DEFAULT_ALPHA,
    DEFAULT_BETA,
    DEFAULT_P0,
    DEFAULT_P1,
    significance_diff,
)
from novafabric.eval.score_store import scores_at
from novafabric.eval.scores import (
    ScoreValueType,
    caveats_of,
    effective_scores,
)
from novafabric.registry.service import (
    AssetNotFoundError,
    asset_spec,
    get_asset,
    latest_selector_note,
)

if TYPE_CHECKING:
    from novafabric.diff._report import DiffReport


class DiffOutputFormat(str, Enum):
    text = "text"
    json = "json"
    github_annotation = "github-annotation"

console = Console(emoji=False)


def _plain(text: str) -> None:
    """Print recorded values verbatim: no markup, and no Rich highlighting.

    Group labels and capsule paths are recorded or user-chosen strings. With
    colour on (FORCE_COLOR, a TTY) Rich's highlighter split them with escape
    sequences at every bracket and digit, so ``(no variant)`` was not the text
    the terminal received.
    """
    console.print(printable(text), markup=False, highlight=False)


#: Group label for a capsule that recorded no ADR-0116 variant block.
_NO_VARIANT_GROUP = "(no variant)"
#: Group label for a capsule that recorded no (valid) ADR-0126 deployment_environment.
_NO_ENVIRONMENT_GROUP = "(no environment)"
#: Recorded dimensions ``--group-by`` can partition a capsule diff by.
GROUP_BY_DIMENSIONS: tuple[str, ...] = ("variant", "environment")
#: Exit code of ``--assert-no-regressions`` (and ``--assert-same-shape``) when the
#: comparison was made and found a difference. It means nothing else (ADR-0303).
EXIT_DIFFERENCES = 1
#: Exit code when the comparison cannot be made: a capsule ref that does not
#: resolve, a capsule.yaml/env.lock that cannot be read (ADR-0303 Am. 2), an
#: asset ref not in the registry, or a usage error. A CI gate must be
#: able to tell "the runs differ" from "there was nothing to compare" (ADR-0303).
EXIT_CANNOT_COMPARE = 2
#: Exit code when ``--environment`` excludes a capsule: the requested comparison
#: cannot be made, which is not the same as "changes found" (exit 1).
EXIT_ENVIRONMENT_MISMATCH = EXIT_CANNOT_COMPARE


def _recorded_environment(capsule: Path) -> str | None:
    """ADR-0126 typed ``deployment_environment`` recorded in ``capsule.yaml``.

    Read-only and record-only: the same reader the policy input uses, so a
    missing, malformed, or rule-violating value is ``None`` — never inferred.
    """
    from novafabric.policy._environment import (  # noqa: PLC0415
        deployment_environment_from_capsule,
    )

    return deployment_environment_from_capsule(capsule)


def _environment_group(capsule: Path) -> str:
    """Group key for ``--group-by environment``: the recorded value or a placeholder."""
    return _recorded_environment(capsule) or _NO_ENVIRONMENT_GROUP


def _validate_environment_filter(environment: str) -> str:
    """Reject a ``--environment`` value no capsule could ever have recorded."""
    from novafabric.capture.deployment_env import ENVIRONMENT_VALUE_PATTERN  # noqa: PLC0415

    if not ENVIRONMENT_VALUE_PATTERN.match(environment):
        raise typer.BadParameter(
            f"invalid environment {environment!r}: must match "
            f"{ENVIRONMENT_VALUE_PATTERN.pattern} (ADR-0126 value rule)",
            param_hint="'--environment'",
        )
    return environment


def _environment_exclusions(
    environment: str, capsules: tuple[Path, Path]
) -> list[tuple[Path, str | None]]:
    """Capsules (with what they recorded) that did NOT record ``environment``."""
    excluded: list[tuple[Path, str | None]] = []
    for capsule in capsules:
        recorded = _recorded_environment(capsule)
        if recorded != environment:
            excluded.append((capsule, recorded))
    return excluded


def _variant_group(capsule: Path) -> str:
    """Read-only ADR-0116 group key ``experiment_id/variant_id`` from capsule.yaml.

    Operates purely on recorded attribution — never assigns, defaults, or
    mutates anything. A capsule without a ``variant`` block (or with a
    malformed one) groups under ``(no variant)``.
    """
    import yaml

    from novafabric import _bounded_yaml  # noqa: PLC0415

    try:
        manifest = _bounded_yaml.safe_load(
            read_capsule_member_or_none(capsule / "capsule.yaml", operation="nova diff") or ""
        )
    except (OSError, yaml.YAMLError):
        return _NO_VARIANT_GROUP
    block = manifest.get("variant") if isinstance(manifest, dict) else None
    if not isinstance(block, dict):
        return _NO_VARIANT_GROUP
    experiment_id = block.get("experiment_id")
    variant_id = block.get("variant_id")
    if not isinstance(experiment_id, str) or not isinstance(variant_id, str):
        return _NO_VARIANT_GROUP
    return f"{experiment_id}/{variant_id}"


def _capsule_diff(
    ref_a: str,
    ref_b: str,
    output_format: DiffOutputFormat,
    assert_no_regressions: bool,
    group_by: str | None = None,
    graph_shape: bool = False,
    assert_same_shape: bool = False,
    environment: str | None = None,
) -> None:
    from novafabric.diff._engine import CapsuleFileError, DiffEngine
    from novafabric.diff._format import (
        _annotation_data,
        approximate_alignment_messages,
        format_github_annotations,
        format_text,
        malformed_line_messages,
        not_captured_messages,
    )

    resolved: list[Path] = []
    for ref in (ref_a, ref_b):
        try:
            resolved.append(resolve_capsule_ref(ref))
        except CapsuleRefError as exc:
            # markup=False: the message quotes the user's ref, which may contain "[".
            console.print(str(exc), style="red", markup=False)
            raise typer.Exit(code=EXIT_CANNOT_COMPARE) from exc
    capsule_a, capsule_b = resolved
    from novafabric._capsule_incomplete import incomplete_capsule_warning  # noqa: PLC0415

    for capsule in resolved:
        incomplete = incomplete_capsule_warning(capsule, "nova diff")
        if incomplete is not None:
            typer.echo(incomplete, err=True)  # stderr: never mixed into --format json

    # ADR-0126 P2: --environment admits only capsules that recorded that value.
    # Fail closed — a capsule with no recorded environment is excluded too.
    if environment is not None:
        excluded = _environment_exclusions(environment, (capsule_a, capsule_b))
        for capsule, recorded in excluded:
            shown = repr(recorded) if recorded is not None else "no deployment_environment"
            typer.echo(
                f"--environment {environment}: {capsule} recorded {shown}; "
                "both capsules must have recorded it",
                err=True,
            )
        if excluded:
            raise typer.Exit(code=EXIT_ENVIRONMENT_MISMATCH)

    # ADR-0116 / ADR-0126: read-only grouping by a recorded dimension.
    groups: dict[str, str] | None = None
    if group_by == "variant":
        groups = {
            str(capsule_a): _variant_group(capsule_a),
            str(capsule_b): _variant_group(capsule_b),
        }
    elif group_by == "environment":
        groups = {
            str(capsule_a): _environment_group(capsule_a),
            str(capsule_b): _environment_group(capsule_b),
        }
    groups_key, cross_key = (
        ("environment_groups", "cross_environment")
        if group_by == "environment"
        else ("variant_groups", "cross_arm")
    )

    try:
        report = DiffEngine().compare(capsule_a, capsule_b)
    except CapsuleFileError as exc:
        # ADR-0303 Am. 2: a capsule with an entry that cannot be read is
        # "cannot compare" (2) in every format, gate or not — the same as a ref
        # that does not resolve. stderr, so stdout carries no partial report.
        typer.echo(
            f"cannot compare: {exc}. Repair or re-capture the capsule (exit 2).",
            err=True,
        )
        raise typer.Exit(code=EXIT_CANNOT_COMPARE) from exc
    # A skipped record line is never silent (ADR-0303 Am. 1): stderr in every
    # output format, so it reaches a CI log without corrupting JSON on stdout.
    # Likewise a pairing that is not exact.
    for message in (
        *malformed_line_messages(report),
        *approximate_alignment_messages(report),
        *not_captured_messages(report),
    ):
        typer.echo(f"warning: {message}", err=True)

    # The comparison reads what is on disk now; say when that is not what was sealed.
    from novafabric.trust.trust_flags import pair_trust  # noqa: PLC0415

    trust = pair_trust(capsule_a, capsule_b, str(capsule_a), str(capsule_b))
    trust_warnings = trust.get("trust_warnings", [])
    for message in trust_warnings:
        # An incomplete capture already has its own warning line above.
        if ": capture_incomplete:" not in message:
            typer.echo(f"warning: {message}", err=True)

    from novafabric.compliance.export._seal_guard import (  # noqa: PLC0415
        note_removed_seal_not_checked,
    )

    for capsule in (capsule_a, capsule_b):
        note_removed_seal_not_checked(capsule)

    # ADR-0124 P3: opt-in agent-graph shape pre-check. Absent both flags, nothing
    # below changes — the default output stays byte-identical.
    shape = None
    if graph_shape or assert_same_shape:
        from novafabric.diff.graph_shape import (
            compare_graph_shapes,
            malformed_source_messages,
        )

        shape = compare_graph_shapes(capsule_a, capsule_b)
        # Skipped graph-source lines are never silent either (ADR-0303 Am. 2).
        for message in malformed_source_messages(shape):
            typer.echo(f"warning: graph shape: {message}", err=True)

    if output_format == "json":
        # Machine-readable output must bypass Rich: console.print soft-wraps at
        # terminal width, inserting newlines inside long JSON string values
        # (e.g. absolute capsule paths) and corrupting the document.
        if groups is not None:
            payload: dict[str, Any] = {
                groups_key: groups,
                cross_key: len(set(groups.values())) > 1,
                "diff": report.as_dict(),
                **trust,
            }
            if shape is not None:
                payload["graph_shape"] = shape.to_document()
            if environment is not None:
                payload["environment_filter"] = environment
            if assert_no_regressions:
                payload["assert_no_regressions"] = _gate_document(report)
            typer.echo(json.dumps(payload, indent=2))
        else:
            doc = {**report.as_dict(), **trust}
            if shape is not None:
                doc["graph_shape"] = shape.to_document()
            if environment is not None:
                doc["environment_filter"] = environment
            if assert_no_regressions:
                doc["assert_no_regressions"] = _gate_document(report)
            typer.echo(json.dumps(doc, indent=2))
    elif output_format == "github-annotation":
        typer.echo(format_github_annotations(report))
        for message in trust_warnings:
            typer.echo(f"::warning title=nova diff::{_annotation_data(message)}")
        if shape is not None:
            from novafabric.diff.graph_shape import format_graph_shape_annotations

            typer.echo("\n".join(format_graph_shape_annotations(shape)))
    else:
        if environment is not None:
            _plain(f"Environment filter: both capsules recorded {environment} (ADR-0126)")
        if groups is not None:
            group_a, group_b = groups[str(capsule_a)], groups[str(capsule_b)]
            if group_by == "environment":
                title = "Environment groups (ADR-0126, recorded deployment_environment):"
                within, cross = "Within-environment diff", "Cross-environment diff"
            else:
                title = "Variant groups (ADR-0116, recorded attribution):"
                within, cross = "Within-arm diff", "Cross-arm diff"
            _plain(title)
            _plain(f"  {group_a}: {capsule_a}")
            _plain(f"  {group_b}: {capsule_b}")
            if group_a == group_b:
                _plain(f"{within} (both capsules in group {group_a}):")
            else:
                _plain(f"{cross}: {group_a} → {group_b}")
            console.print("")
        # markup=False: output paths are workload-chosen file names, and Rich read
        # ``outputs/[bold]x.txt`` as markup and printed ``outputs/x.txt``.
        _plain(format_text(report))
        if shape is not None:
            from novafabric.diff.graph_shape import format_graph_shape_text

            console.print("")
            _plain(format_graph_shape_text(shape))

    if assert_no_regressions:
        # Checked before has_changes: over an incomplete read neither "the runs
        # differ" nor "they do not" is established (ADR-0303 Am. 1). Whether the
        # comparison is incomplete is DiffReport.is_complete alone.
        if not report.is_complete:
            typer.echo(
                f"--assert-no-regressions: cannot compare: {_why_incomplete(report)}", err=True
            )
            raise typer.Exit(code=EXIT_CANNOT_COMPARE)
        if report.has_changes:
            _say_gate_failed(report.differing_sections, output_format)
            raise typer.Exit(code=EXIT_DIFFERENCES)
    if assert_same_shape and shape is not None:
        # Checked before the verdict, as for --assert-no-regressions: a shape
        # built over partial records establishes neither "same" nor "changed"
        # (ADR-0303 Am. 2).
        if shape.status != "unavailable" and not shape.is_complete:
            typer.echo(
                "--assert-same-shape: cannot compare: malformed graph-source lines were "
                "skipped, so the shapes cover only the records that parsed (exit 2). "
                "Repair or re-capture the capsule.",
                err=True,
            )
            raise typer.Exit(code=EXIT_CANNOT_COMPARE)
        if not shape.same_shape:
            # Fail closed: 1 = shapes differ; 2 = a graph could not be built, so
            # "same shape" cannot be verified.
            raise typer.Exit(
                code=EXIT_CANNOT_COMPARE if shape.status == "unavailable" else EXIT_DIFFERENCES
            )


def _read_outcomes(path: Path, metric: str) -> list[int]:
    """Read a boolean metric from a scores.jsonl (or capsule dir) as a 0/1 sequence."""
    # A capsule's scores are read as capsule members: never through a link.
    try:
        all_scores = scores_at(path)
    except ValueError as exc:  # unreadable (a link, FIFO) or invalid score log
        raise typer.BadParameter(str(exc)) from exc
    scores = [s for s in effective_scores(all_scores) if s.name == metric]
    if not scores:
        raise typer.BadParameter(f"no scores named {metric!r} in {path}")
    outcomes: list[int] = []
    for s in scores:
        if s.value_type is not ScoreValueType.BOOLEAN:
            raise typer.BadParameter(
                f"metric {metric!r} must be a boolean pass/fail score for --significance"
            )
        outcomes.append(1 if s.value else 0)
    for note in caveats_of(scores):
        typer.echo(f"Note ({path}): {note}", err=True)
    return outcomes


def _run_significance(
    baseline: Path | None,
    candidate: Path | None,
    metric: str,
    p0: float,
    p1: float,
    alpha: float,
    beta: float,
    as_json: bool,
) -> None:
    """NF-007: statistically-grounded regression diff over stored scores (zero-token)."""
    if baseline is None or candidate is None:
        raise typer.BadParameter("--significance requires --baseline and --candidate")
    base = _read_outcomes(baseline, metric)
    cand = _read_outcomes(candidate, metric)
    try:
        diff = significance_diff(base, cand, metric=metric, p0=p0, p1=p1, alpha=alpha, beta=beta)
    except ValueError as exc:  # invalid p0/p1/alpha/beta from the SPRT primitive
        raise typer.BadParameter(str(exc)) from exc
    if as_json:
        emit_json(diff.model_dump_json())
    else:
        bw = diff.baseline.wilson
        cw = diff.candidate.wilson
        console.print(f"metric: {safe(metric)}")
        console.print(f"baseline:  {safe(diff.baseline.successes)}/{safe(diff.baseline.n)}  "
                      f"wilson=[{bw[0]:.3f}, {bw[1]:.3f}]")
        console.print(f"candidate: {safe(diff.candidate.successes)}/{safe(diff.candidate.n)}  "
                      f"wilson=[{cw[0]:.3f}, {cw[1]:.3f}]")
        color = "red" if diff.is_regression() else "green"
        console.print(
            f"SPRT verdict: [{safe(color)}]{safe(diff.sprt.verdict.value)}[/{safe(color)}]  "
            f"llr={diff.sprt.llr:.2f}"
        )
    code = diff.exit_code()
    if code != 0:
        raise typer.Exit(code=code)


#: The parameters ``--cycles`` reads. Every other one is refused with it, so an option
#: added for another mode is refused too instead of being ignored.
_CYCLES_PARAMETERS = frozenset(
    {
        "ref_a", "ref_b", "cycles", "previous_bundles", "current_bundles", "public_key",
        "bundle_key", "output_format", "json_flag", "assert_no_regressions",
    }
)


def _options_not_for_cycles(ctx: typer.Context) -> list[str]:
    """The options given on this command line that ``--cycles`` would not read."""
    given: list[str] = []
    for parameter in ctx.command.params:
        if parameter.name is None or parameter.name in _CYCLES_PARAMETERS:
            continue
        source = ctx.get_parameter_source(parameter.name)
        if source is not None and source.name != "DEFAULT":
            given.append(parameter.opts[0])
    return given


def _resolve_output_format(
    ctx: typer.Context, output_format: DiffOutputFormat, json_flag: bool
) -> DiffOutputFormat:
    """``--json`` is exactly ``--output-format json``; asking for JSON and another
    explicitly given format at once is a usage error (exit 2, ADR-0303)."""
    if not json_flag:
        return output_format
    # By name: typer vendors its own click, whose ParameterSource is not click's.
    source = ctx.get_parameter_source("output_format")
    explicit = source is not None and source.name != "DEFAULT"
    if explicit and output_format != DiffOutputFormat.json:
        raise typer.BadParameter(
            f"--json is shorthand for --output-format json and conflicts with "
            f"--output-format {output_format.value}",
            param_hint="'--json'",
        )
    return DiffOutputFormat.json


def diff_cmd(
    ctx: typer.Context,
    ref_a: Annotated[str | None, typer.Argument(help="name@version, capsule, or run id")] = None,
    ref_b: Annotated[str | None, typer.Argument(help="name@version, capsule, or run id")] = None,
    output_format: Annotated[
        DiffOutputFormat,
        typer.Option(
            "--output-format",
            help=(
                "Output format: text, json or github-annotation. Applies to capsule "
                "and name@version asset diffs alike; --media and --significance take "
                "text or json."
            ),
        )
    ] = DiffOutputFormat.text,
    assert_no_regressions: Annotated[
        bool,
        typer.Option("--assert-no-regressions", help="Exit 1 on a difference, 2 if it cannot tell"),
    ] = False,
    group_by: Annotated[
        str | None,
        typer.Option(
            "--group-by",
            help=(
                "Group the capsules under comparison by a recorded dimension "
                "before diffing: 'variant' (ADR-0116, recorded experiment_id/"
                "variant_id; labels cross-arm or within-arm) or 'environment' "
                "(ADR-0126, experimental; recorded deployment_environment; labels "
                "cross-environment or within-environment). Read-only; capsule "
                "paths only; text/json output only."
            ),
        ),
    ] = None,
    environment: Annotated[
        str | None,
        typer.Option(
            "--environment",
            help=(
                "Experimental (ADR-0126): only compare capsules that recorded this "
                "deployment_environment (e.g. production). Exit 2 if either capsule "
                "recorded another value or none. Capsule paths only."
            ),
        ),
    ] = None,
    significance: Annotated[
        bool, typer.Option("--significance", help="Statistical regression diff (NF-007).")
    ] = False,
    baseline: Annotated[
        Path | None, typer.Option(help="Baseline scores.jsonl or capsule dir (--significance).")
    ] = None,
    candidate: Annotated[
        Path | None, typer.Option(help="Candidate scores.jsonl or capsule dir (--significance).")
    ] = None,
    metric: Annotated[str, typer.Option(help="Boolean metric name for the gate.")] = "task_pass",
    p0: Annotated[float, typer.Option(help="Acceptable pass-rate H0.")] = DEFAULT_P0,
    p1: Annotated[float, typer.Option(help="Regression-threshold pass-rate H1.")] = DEFAULT_P1,
    alpha: Annotated[float, typer.Option(help="False-positive budget.")] = DEFAULT_ALPHA,
    beta: Annotated[float, typer.Option(help="False-negative budget.")] = DEFAULT_BETA,
    json_flag: Annotated[
        bool,
        typer.Option(
            "--json",
            help="Same as --output-format json, in every mode (capsule, asset, --media, "
            "--significance).",
        ),
    ] = False,
    media: Annotated[
        bool,
        typer.Option("--media", help="Compare the two capsules' media parts (NF-170)."),
    ] = False,
    perceptual: Annotated[
        bool,
        typer.Option("--perceptual", help="Also compare media by pHash (--media; opt-in)."),
    ] = False,
    hamming_threshold: Annotated[
        int,
        typer.Option(
            "--hamming", min=0, max=64, help="Near-duplicate distance for --perceptual."
        ),
    ] = 10,
    graph_shape: Annotated[
        bool,
        typer.Option(
            "--graph-shape",
            help=(
                "Experimental (ADR-0124): add a graph_shape block — rebuild both "
                "capsules' agent execution graphs and report 'same shape' or the "
                "node/edge deltas. Capsule diffs only."
            ),
        ),
    ] = False,
    assert_same_shape: Annotated[
        bool,
        typer.Option(
            "--assert-same-shape",
            help=(
                "Experimental (ADR-0124): implies --graph-shape; exit 1 if the "
                "agent-graph shapes differ, 2 if either graph is unavailable or "
                "its reconstruction skipped a malformed source line."
            ),
        ),
    ] = False,
    cycles: Annotated[
        bool,
        typer.Option(
            "--cycles",
            help=(
                "Experimental: the two arguments are signed assessment cycle files, the "
                "earlier one first. Both and all their Evidence Bundles must verify, "
                "otherwise nothing is compared (exit 2)."
            ),
        ),
    ] = False,
    previous_bundles: Annotated[
        list[Path] | None,
        typer.Option(
            "--previous-bundles",
            help="Evidence Bundle of the earlier cycle, or a directory of .zip bundles "
            "(--cycles; repeatable).",
        ),
    ] = None,
    current_bundles: Annotated[
        list[Path] | None,
        typer.Option(
            "--current-bundles",
            help="Evidence Bundle of the later cycle, or a directory of .zip bundles "
            "(--cycles; repeatable).",
        ),
    ] = None,
    public_key: Annotated[
        list[Path] | None,
        typer.Option(
            "--public-key",
            help="PEM public key allowed to sign a cycle file (--cycles; repeatable).",
        ),
    ] = None,
    bundle_key: Annotated[
        list[Path] | None,
        typer.Option(
            "--bundle-key",
            help="PEM public key allowed to sign a bundle (--cycles; repeatable). "
            "Required: the --public-key keys do not count here.",
        ),
    ] = None,
) -> None:
    """Compare two asset versions, two run capsules or two assessment cycles.

    Accepts either asset refs (name@version) or capsule directory paths.
    Both arguments must be the same type — two asset refs or two capsule paths.

    Scope: two assets, two capsules or (--cycles) two signed assessment cycles.

    \b
    Examples:
      # Compare two capsule directories
      nova diff runs/run-01/ runs/run-02/

      # Compare two registered asset versions
      nova diff my-agent@v1.0 my-agent@v1.1

      # Statistical regression diff over stored scores (exit 3 on a significant regression)
      nova diff --significance --baseline base/ --candidate cand/ --metric task_pass

      # Group two capsules by their recorded A/B variant (ADR-0116, record-only)
      nova diff --group-by variant runs/arm-a/ runs/arm-b/

      # Production vs staging, labelled by recorded environment (ADR-0126)
      nova diff --group-by environment runs/prod-01/ runs/staging-01/

      # Only diff if both capsules were recorded in production (exit 2 otherwise)
      nova diff --environment production runs/run-01/ runs/run-02/

      # Fail CI if any difference is found
      nova diff --assert-no-regressions my-agent@v1.0 my-agent@v1.1

      # Field-level asset spec diff as JSON (keys as in `nova asset diff`)
      nova diff my-agent@v1.0 my-agent@v1.1 --output-format json

      # Shape-change pre-check over the agent execution graphs (ADR-0124);
      # exit 1 if the control-flow shape differs, 2 if a graph is unavailable
      nova diff runs/run-01/ runs/run-02/ --graph-shape
      nova diff runs/run-01/ runs/run-02/ --assert-same-shape

      # Compare the two runs' media parts by exact hash, then by pHash (NF-170)
      nova diff --media runs/run-01/ runs/run-02/
      nova diff --media --perceptual runs/run-01/ runs/run-02/ --json

      # Compare two signed assessment cycles after verifying both (experimental)
      nova diff --cycles q1.json q2.json --previous-bundles q1/ \\
        --current-bundles q2/ --public-key signer.pub.pem --bundle-key bundles.pub.pem

    \b
    Exit codes (capsule and asset diffs):
      0  no difference, or a difference with no gate flag (the diff only reports)
      1  --assert-no-regressions found a difference -- a changed, added or
         removed entry in any section -- or --assert-same-shape found a
         shape change. 1 means nothing else.
      2  the comparison could not be made: an approximate alignment (two long
         runs) that listed no difference, under --assert-no-regressions; a
         capsule ref that does not resolve,
         an unreadable or malformed capsule.yaml or env.lock (with or without
         a gate flag), an asset ref not in the registry, a usage error,
         --environment excluded a capsule, --assert-same-shape could not
         build a graph or read malformed graph-source lines (model-calls,
         tool-calls or trace.jsonl; checked before the shape verdict), or
         --assert-no-regressions read a capsule with malformed record lines
         (they are skipped, counted and warned about on stderr, so the
         comparison is incomplete; checked before any difference), or, with no
         other difference found, --assert-no-regressions read a capture that
         did not finish or that lost a model or tool call
         (capture-health.json), a recorded asset with an unresolved version, content
         that cannot be compared, or an approximate alignment
      3  --significance found a significant regression (SPRT accept_h1)
    --media: 0 whatever it finds, 2 if it cannot run. With
    --assert-no-regressions it exits 1 when any media part differs, and 2 when
    that cannot be established (malformed model-call lines, or, with no
    difference, a capture that did not finish or lost a model call).
    --cycles: 2 if a cycle or a bundle does not verify. --assert-no-regressions
    then exits 1 on a change or a gap, 2 if only unknown items are listed.
    """
    output_format = _resolve_output_format(ctx, output_format, json_flag)
    cycle_inputs = (previous_bundles, current_bundles, public_key, bundle_key)
    if cycles:
        refused = _options_not_for_cycles(ctx)
        if output_format == DiffOutputFormat.github_annotation:
            refused.append("--output-format github-annotation")
        if refused:
            raise typer.BadParameter(
                f"--cycles cannot be combined with {', '.join(refused)}",
                param_hint="'--cycles'",
            )
        if ref_a is None or ref_b is None:
            raise typer.BadParameter("--cycles needs two signed cycle files")
        if not (previous_bundles and current_bundles and public_key and bundle_key):
            raise typer.BadParameter(
                "--cycles needs --previous-bundles, --current-bundles, --public-key "
                "and --bundle-key",
                param_hint="'--cycles'",
            )
        raise typer.Exit(
            code=run_cycle_diff(
                Path(ref_a),
                Path(ref_b),
                previous_bundles=previous_bundles,
                current_bundles=current_bundles,
                public_keys=public_key,
                bundle_keys=bundle_key,
                as_json=output_format == DiffOutputFormat.json,
                gate=assert_no_regressions,
            )
        )
    if any(cycle_inputs):
        raise typer.BadParameter(
            "--previous-bundles, --current-bundles, --public-key and --bundle-key "
            "apply to --cycles only",
            param_hint="'--cycles'",
        )
    if (media or significance) and output_format == DiffOutputFormat.github_annotation:
        raise typer.BadParameter(
            "--output-format github-annotation is not supported with --media or "
            "--significance (use text or json)",
            param_hint="'--output-format'",
        )
    as_json = output_format == DiffOutputFormat.json
    if environment is not None:
        environment = _validate_environment_filter(environment)
        if media or significance:
            raise typer.BadParameter(
                "--environment cannot be combined with --media or --significance",
                param_hint="'--environment'",
            )
    if (media or significance) and (graph_shape or assert_same_shape):
        raise typer.BadParameter(
            "--graph-shape/--assert-same-shape cannot be combined with --media or --significance",
            param_hint="'--graph-shape'",
        )

    # NF-170 media diff — capsule paths only, and a distinct output shape.
    if media:
        _run_media_diff(
            ref_a, ref_b, perceptual, hamming_threshold, output_format, assert_no_regressions
        )
        return

    # NF-007 statistical regression diff — a distinct mode with no positional refs.
    if significance:
        _run_significance(baseline, candidate, metric, p0, p1, alpha, beta, as_json)
        return
    if ref_a is None or ref_b is None:
        raise typer.BadParameter("provide two refs to compare, or use --significance")

    # ADR-0116: --group-by is a read-only convenience over recorded attribution.
    if group_by is not None and group_by not in GROUP_BY_DIMENSIONS:
        raise typer.BadParameter(
            f"unsupported --group-by dimension {group_by!r}: "
            f"supported: {', '.join(GROUP_BY_DIMENSIONS)}",
            param_hint="'--group-by'",
        )
    if group_by is not None and output_format == DiffOutputFormat.github_annotation:
        raise typer.BadParameter(
            "--group-by is not supported with --output-format github-annotation "
            "(use text or json)",
            param_hint="'--group-by'",
        )

    # Route to capsule diff if neither arg looks like an asset ref (name@version)
    if "@" not in ref_a or "@" not in ref_b:
        _capsule_diff(
            ref_a, ref_b, output_format, assert_no_regressions,
            group_by=group_by,
            graph_shape=graph_shape,
            assert_same_shape=assert_same_shape,
            environment=environment,
        )
        return

    if graph_shape or assert_same_shape:
        raise typer.BadParameter(
            "--graph-shape/--assert-same-shape apply to capsule diffs only "
            "(asset refs carry no agent execution graph)",
            param_hint="'--graph-shape'",
        )

    if group_by is not None:
        raise typer.BadParameter(
            "--group-by applies to capsule diffs only (asset refs carry no "
            "variant attribution or deployment environment)",
            param_hint="'--group-by'",
        )
    if environment is not None:
        raise typer.BadParameter(
            "--environment applies to capsule diffs only (an asset has no "
            "deployment environment)",
            param_hint="'--environment'",
        )

    _asset_diff(ref_a, ref_b, output_format, assert_no_regressions)


def _asset_diff_document(
    ref_a: str, ref_b: str, spec_a: dict[str, Any], spec_b: dict[str, Any]
) -> dict[str, Any]:
    """Field-level diff of two asset specs, as one JSON document.

    The keys are those of ``nova asset diff --output-format json`` (``ref_a``,
    ``ref_b``, ``identical``, ``added``, ``removed``, ``changed``), so the same
    comparison has one shape whichever command produced it, plus ``has_changes``,
    the property ``--assert-no-regressions`` reads (ADR-0303). A key present on
    one side only is added or removed even when its value is ``null``.
    """
    from novafabric.registry.spec_diff import spec_field_diff  # noqa: PLC0415

    added, removed, changed = spec_field_diff(spec_a, spec_b)
    has_changes = bool(added or removed or changed)
    return {
        "ref_a": ref_a,
        "ref_b": ref_b,
        "has_changes": has_changes,
        "identical": not has_changes,
        "added": added,
        "removed": removed,
        "changed": changed,
    }


def _asset_diff_messages(doc: dict[str, Any]) -> list[str]:
    """One line per differing spec field, in key order: added, removed, changed."""
    messages = [f"{k}: (absent) → {v!r}" for k, v in doc["added"].items()]
    messages += [f"{k}: {v!r} → (absent)" for k, v in doc["removed"].items()]
    messages += [f"{k}: {c['from']!r} → {c['to']!r}" for k, c in doc["changed"].items()]
    return messages


def _why_incomplete(report: DiffReport) -> str:
    """The gate's wording for a report that is not complete; it decides nothing."""
    if report.malformed_line_count:
        return (
            f"{report.malformed_line_count} malformed record line(s) were skipped, so the "
            "runs were not fully compared (exit 2). Repair or re-capture the capsule."
        )
    if report.approximate_without_changes:
        return (
            "the alignment is approximate and listed no difference, which does not "
            "establish that the runs agree (exit 2)."
        )
    if report.records_not_captured:
        from novafabric.diff._format import not_captured_messages  # noqa: PLC0415

        return (
            f"{'; '.join(not_captured_messages(report))}. No difference found does not "
            "establish that the runs agree (exit 2). Re-capture the run."
        )
    if report.incomplete_captures:
        sides = " and ".join(side.upper() for side in report.incomplete_captures)
        return (
            f"the capture of run {sides} did not finish, so records may be missing and "
            "no difference found does not establish that the runs agree (exit 2). "
            "Re-capture the run."
        )
    if report.assets_not_comparable:
        return (
            f"{len(report.assets_not_comparable)} recorded asset(s) have an unresolved "
            "version, so the runs cannot be shown to agree (exit 2)."
        )
    if report.withheld_not_compared:
        return (
            f"content was withheld ({', '.join(report.withheld_not_compared)}), so the runs "
            "cannot be shown to agree (exit 2)."
        )
    from novafabric.diff._withheld import (  # noqa: PLC0415
        NOT_REPORTED,
        REPLY_NOT_RECORDED,
        TOOL_CALLS_NOT_RECORDED,
    )

    unreported = sum(
        1
        for pair in report.model_call_pairs
        if pair.get("content_not_comparable") == NOT_REPORTED
    )
    if unreported:
        return (
            f"{unreported} imported model call(s) leave out a compared field "
            f"({NOT_REPORTED}), so the runs cannot be shown to agree (exit 2)."
        )

    unrecorded = sum(
        1
        for pair in report.model_call_pairs
        if pair.get("content_not_comparable") == TOOL_CALLS_NOT_RECORDED
    )
    if unrecorded:
        return (
            f"{unrecorded} model call(s) asked for tool calls that were not recorded "
            f"({TOOL_CALLS_NOT_RECORDED}), so the runs cannot be shown to agree (exit 2)."
        )
    unanswered = sum(
        1
        for pair in report.model_call_pairs
        if pair.get("content_not_comparable") == REPLY_NOT_RECORDED
    )
    if unanswered:
        return (
            f"{unanswered} model call(s) have no recorded reply ({REPLY_NOT_RECORDED}), "
            "so the runs cannot be shown to agree (exit 2)."
        )
    return (
        f"the content of {report.content_not_comparable_count} call(s) is held as keyed "
        "digests that cannot be compared (a digest from another installation, or no "
        "digest) (exit 2)."
    )


def _gate_document(report: DiffReport) -> dict[str, Any]:
    """``--assert-no-regressions`` in the ``json`` output: its result, and why."""
    if not report.is_complete:
        return {
            "result": "cannot_compare",
            "failed_on": [],
            "reason": _why_incomplete(report),
        }
    failed_on = report.differing_sections
    return {"result": "fail" if failed_on else "pass", "failed_on": failed_on}


def _say_gate_failed(failed_on: list[dict[str, Any]], output_format: DiffOutputFormat) -> None:
    """Name the differences that made the gate exit 1; ``json`` carries them itself."""
    if output_format == DiffOutputFormat.json:
        return
    parts = []
    for row in failed_on:
        counts = [f"{row[kind]} {kind}" for kind in ("changed", "added", "removed") if row[kind]]
        parts.append(f"{row['section'].replace('_', ' ')} ({', '.join(counts)})")
    typer.echo(
        f"--assert-no-regressions: failed: the two sides differ in {'; '.join(parts)} (exit 1).",
        err=True,
    )


def _asset_diff(
    ref_a: str, ref_b: str, output_format: DiffOutputFormat, assert_no_regressions: bool
) -> None:
    """``nova diff name@version name@version``: compare two registered asset specs.

    Honours ``--output-format`` like the capsule path. ``text`` and
    ``github-annotation`` print to stdout; ``json`` prints one document
    (:func:`_asset_diff_document`) with no Rich wrapping. It always printed text,
    so a CI step asking for JSON got a document it could not parse.
    """
    from novafabric.diff._format import _annotation_data  # noqa: PLC0415

    def parse_ref(ref: str) -> tuple[str, str]:
        n, v = ref.rsplit("@", 1)
        return n, v

    name_a, version_a = parse_ref(ref_a)
    name_b, version_b = parse_ref(ref_b)

    try:
        asset_a = get_asset(name_a, version_a)
        asset_b = get_asset(name_b, version_b)
        spec_a, spec_b = asset_spec(asset_a), asset_spec(asset_b)
    except AssetNotFoundError as exc:
        console.print(str(exc), style="red", markup=False)
        raise typer.Exit(code=EXIT_CANNOT_COMPARE) from exc
    except StoredRecordError as exc:
        typer.echo(f"error: {named_record(exc)}", err=True)
        raise typer.Exit(code=EXIT_CANNOT_COMPARE) from None

    for name, version, asset in ((name_a, version_a, asset_a), (name_b, version_b, asset_b)):
        note = latest_selector_note(name, version, asset["version"])
        if note:
            typer.echo(note, err=True)

    doc = _asset_diff_document(ref_a, ref_b, spec_a, spec_b)
    messages = _asset_diff_messages(doc)
    failed_on = (
        [{"section": "spec"} | {k: len(doc[k]) for k in ("changed", "added", "removed")}]
        if doc["has_changes"]
        else []
    )
    if assert_no_regressions:
        doc["assert_no_regressions"] = {
            "result": "fail" if failed_on else "pass",
            "failed_on": failed_on,
        }

    if output_format == DiffOutputFormat.json:
        typer.echo(json.dumps(doc, indent=2))
    elif output_format == DiffOutputFormat.github_annotation:
        level = "error" if doc["has_changes"] else "notice"
        lines = [
            f"::{level} title=NovaFabric Diff::{_annotation_data(f'Asset spec field {m}')}"
            for m in messages
        ]
        if not doc["has_changes"]:
            lines.append("::notice title=NovaFabric Diff::No differences found.")
        typer.echo("\n".join(lines))
    elif not doc["has_changes"]:
        console.print("[green]No differences found.[/green]")
    else:
        # markup=False: spec keys and values are user-written, and Rich read a
        # "[bold]" in one as markup (and crashed on "[/x]").
        _plain(f"--- {ref_a}")
        _plain(f"+++ {ref_b}")
        console.print()
        for message in messages:
            _plain(f"  {message}")

    if assert_no_regressions and doc["has_changes"]:
        _say_gate_failed(failed_on, output_format)
        raise typer.Exit(code=EXIT_DIFFERENCES)


def _run_media_diff(
    ref_a: str | None,
    ref_b: str | None,
    perceptual: bool,
    threshold: int,
    output_format: DiffOutputFormat,
    assert_no_regressions: bool,
) -> None:
    """NF-170: compare two capsules' media parts by exact hash, optionally also by pHash.

    Perceptual comparison needs an image decoder, which is **not** a declared dependency
    (ADR-0148 status note). When one is unavailable the command says so and exits ``2``, rather
    than returning exact-only results under a ``--perceptual`` flag — that would report "no
    near-duplicates" about a check that never ran.

    Without ``--assert-no-regressions`` it reports and exits ``0`` whatever the
    classifications; with it, :func:`_media_gate` decides the exit code.
    """
    from novafabric.diff.media import (  # noqa: PLC0415
        MediaDiffError,
        diff_media,
        pillow_decoder,
    )

    if ref_a is None or ref_b is None:
        raise typer.BadParameter("--media needs two capsule paths")

    decoder = None
    if perceptual:
        try:
            pillow_decoder(b"")
        except MediaDiffError as exc:
            if "not installed" in str(exc):
                console.print(f"[red]--perceptual unavailable:[/red] {safe(exc)}")
                raise typer.Exit(2) from exc
            decoder = pillow_decoder  # a decode failure here just means the probe bytes were bad
        else:  # pragma: no cover - the empty probe never decodes successfully
            decoder = pillow_decoder

    try:
        result = diff_media(
            ref_a, ref_b, perceptual=perceptual, decoder=decoder, threshold=threshold
        )
    except MediaDiffError as exc:
        console.print(f"[red]Could not diff media:[/red] {safe(exc)}")
        raise typer.Exit(2) from exc

    gate = (
        _media_gate(Path(ref_a), Path(ref_b), result.counts) if assert_no_regressions else None
    )
    if output_format == DiffOutputFormat.json:
        document = result.model_dump(exclude_none=True)
        if gate is not None:
            document["assert_no_regressions"] = gate
        print(json.dumps(document, indent=2))
        _exit_media_gate(gate, output_format)

    counts = result.counts
    console.print(
        f"Media diff — {result.parts_a} part(s) vs {result.parts_b}, pairing {result.pairing}"
        + (f", perceptual (hamming <= {threshold})" if result.perceptual else "")
    )
    console.print("  " + (", ".join(f"{v}: {n}" for v, n in sorted(counts.items())) or "no parts"))
    for pair in result.pairs:
        if pair.verdict == "identical":
            continue
        detail = f" (hamming {pair.hamming})" if pair.hamming is not None else ""
        console.print(f"    [{safe(pair.index)}] {safe(pair.verdict)}{safe(detail)}")
        if pair.perceptual_unavailable:
            console.print(f"        [dim]{safe(pair.perceptual_unavailable)}[/dim]")
    _exit_media_gate(gate, output_format)


def _media_gate(dir_a: Path, dir_b: Path, counts: dict[str, int]) -> dict[str, Any]:
    """``--assert-no-regressions`` for ``--media``: its result, and why.

    As for the capsule diff: malformed lines are checked before differences, lost
    records after them. A difference that was found stands; "no difference" over
    a partial read does not.
    """
    from novafabric._capsule_incomplete import (  # noqa: PLC0415
        health_report_unwritten,
        incomplete_capsule_kind,
        torn_jsonl_streams,
        unparseable_whole_lines,
    )
    from novafabric.diff._engine import (  # noqa: PLC0415
        CapsuleFileError,
        _calls_not_captured,
        _load_yaml,
    )

    def cannot_compare(reason: str) -> dict[str, Any]:
        return {"result": "cannot_compare", "failed_on": [], "reason": f"{reason} (exit 2)."}

    stream = "model-calls.jsonl"
    skipped = sum(unparseable_whole_lines(d, stream)[0] for d in (dir_a, dir_b))
    if skipped:
        return cannot_compare(
            f"{skipped} malformed line(s) in {stream} were skipped, so not every media part "
            "was compared. Repair or re-capture the capsule"
        )
    row = {
        "section": "media",
        "changed": counts.get("changed", 0) + counts.get("near-duplicate", 0),
        "added": counts.get("added", 0),
        "removed": counts.get("removed", 0),
    }
    if row["changed"] or row["added"] or row["removed"]:
        return {"result": "fail", "failed_on": [row]}

    def partial(capsule: Path) -> bool:
        try:
            manifest = _load_yaml(capsule / "capsule.yaml")
        except CapsuleFileError:
            return True
        return (
            incomplete_capsule_kind(capsule) is not None
            or stream in torn_jsonl_streams(capsule)
            or bool(_calls_not_captured(capsule).keys() & {"model_calls", "report_unreadable"})
            or health_report_unwritten(manifest) is not None
        )

    sides = [side for side, d in (("A", dir_a), ("B", dir_b)) if partial(d)]
    if sides:
        return cannot_compare(
            f"model calls of run {' and '.join(sides)} may be missing, so no difference "
            "found does not establish that the media agree. Re-capture the run"
        )
    return {"result": "pass", "failed_on": []}


def _exit_media_gate(gate: dict[str, Any] | None, output_format: DiffOutputFormat) -> None:
    """Exit for ``--media``: ``0`` with no gate or a pass, else the gate's code."""
    if gate is None or gate["result"] == "pass":
        raise typer.Exit(0)
    if gate["result"] == "cannot_compare":
        typer.echo(f"--assert-no-regressions: cannot compare: {gate['reason']}", err=True)
        raise typer.Exit(EXIT_CANNOT_COMPARE)
    _say_gate_failed(gate["failed_on"], output_format)
    raise typer.Exit(EXIT_DIFFERENCES)
