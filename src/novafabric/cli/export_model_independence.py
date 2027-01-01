"""nova export-model-independence — model-validation-independence evidence (ADR-0159 D2 / NF-276).

Read-only. Reads the shipped ADR-0058 maker-checker records for a model — the registry
``promotion_proposals`` written by ``nova promote propose/approve`` and, for any ``--capsule-id``,
the DSSE bundles written by ``nova seal propose/approve`` (outcome taken from the shipped
``verify_sod``) — and renders whether the validator identity differs from the developer identity.
It asserts only that independence was *recorded*, never that validation was *sufficient*; there is
no rating. A single-identity approval, an open proposal, a bypass, or an unverifiable record is
reported as ``missing`` with the reason — never fabricated.

Exit codes: 0 — rendered (including ``missing`` fields); 2 — a store is unreadable/corrupt or the
model id is malformed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer
from rich.console import Console

from novafabric.cli._markup import safe as escape
from novafabric.cli._path_arg import require_directory, require_local_path, require_sqlite_database

if TYPE_CHECKING:
    from novafabric.compliance.export.finance.model_independence import MakerCheckerRecord

console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)

_MARK = {"complete": "[green]✓[/green]", "partial": "[yellow]◐[/yellow]", "missing": "[red]✗[/red]"}


def export_model_independence_cmd(
    model: Annotated[
        str,
        typer.Option("--model", help="Model/asset id: name or name@version."),
    ],
    capsule_ids: Annotated[
        list[str] | None,
        typer.Option(
            "--capsule-id",
            help=(
                "Also read the NovaSeal DSSE maker-checker bundle for this capsule: its run id "
                "or the capsule directory path (repeatable)."
            ),
        ),
    ] = None,
    db: Annotated[
        Path | None,
        typer.Option(
            "--db",
            help="Registry database (default: $NOVAFABRIC_DB_PATH or "
            "$NOVAFABRIC_HOME/registry.db).",
        ),
    ] = None,
    data_dir: Annotated[
        Path | None,
        typer.Option(
            "--data-dir",
            help="NovaSeal promote-bundle data directory. Default: $NOVAFABRIC_HOME, else "
            "$XDG_DATA_HOME/novafabric, else ~/.local/share/novafabric.",
        ),
    ] = None,
    policy_db: Annotated[
        Path | None,
        typer.Option(
            "--policy-db",
            help=(
                "NovaSeal promote-policy SQLite database. Default: the NovaSeal Merkle "
                "log (NOVAFABRIC_SEAL_DB_PATH, then merkle_db in novaseal.yaml, then "
                "$NOVAFABRIC_HOME/novaseal-merkle.db), where nova policy sign writes."
            ),
        ),
    ] = None,
    json_out: Annotated[
        bool,
        typer.Option("--json", help="Emit the independence file as JSON."),
    ] = False,
) -> None:
    """Render ADR-0058 maker-checker validator-vs-developer independence evidence.

    Asserts only that independence was recorded — never that validation was
    sufficient, never a rating or compliance determination.

    \b
    Examples:
      nova export-model-independence --model credit-scorer@2.1
      nova export-model-independence --model credit-scorer --json
      nova export-model-independence --model credit-scorer --capsule-id <capsule-id>
    """
    require_local_path(db, "--db")
    from novafabric._paths import registry_db_path, seal_data_dir, seal_fallback_data_dirs
    from novafabric.compliance.export.finance.model_independence import (
        build_model_independence_file,
    )
    from novafabric.compliance.export.finance.model_independence_collect import (
        MakerCheckerSourceError,
        collect_registry_records,
        collect_seal_record,
    )
    from novafabric.promote.policy_location import (
        PolicyDbLocationError,
        default_policy_db,
    )

    resolved_policy_db = policy_db
    if capsule_ids and resolved_policy_db is None:
        try:
            resolved_policy_db = default_policy_db()
        except PolicyDbLocationError as exc:
            err_console.print(f"[red]Error:[/red] {escape(str(exc))} (--policy-db)")
            raise typer.Exit(2) from exc

    # A mistyped --data-dir or --policy-db looks like "no approval".
    require_directory(data_dir, "--data-dir", must_exist=True)
    if policy_db is not None:
        require_sqlite_database(policy_db, named_by="--policy-db", what="policy database")

    seal_dir = data_dir or seal_data_dir()
    # A named --data-dir is read on its own.
    older_dirs = seal_fallback_data_dirs(seal_dir) if data_dir is None else ()
    records: list[MakerCheckerRecord] = []
    try:
        records.extend(collect_registry_records(db or registry_db_path(), model))
        for capsule_ref in capsule_ids or []:
            assert resolved_policy_db is not None  # resolved above whenever capsule_ids
            rec = collect_seal_record(
                _run_id_or_exit(capsule_ref),
                data_dir=seal_dir,
                fallback_dirs=older_dirs,
                policy_db=resolved_policy_db,
                capsule_dir=_capsule_dir_or_absent(capsule_ref),
            )
            if rec is not None:
                records.append(rec)
            else:
                # stderr: the file on stdout keeps its shape, and says nothing of this id.
                err_console.print(
                    "[yellow]Warning:[/yellow] no maker-checker record is stored for "
                    f"--capsule-id {escape(capsule_ref)}; nothing about it is in this file.",
                    soft_wrap=True,
                )
    except ValueError as exc:
        err_console.print(f"[red]Invalid model id:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from exc
    except MakerCheckerSourceError as exc:
        err_console.print(f"[red]Unreadable maker-checker record:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from exc

    records = _with_this_commands_trust_hint(records)
    mif = build_model_independence_file(model_id=model, records=records)

    if json_out:
        print(json.dumps(mif.model_dump(mode="json"), indent=2))
        raise typer.Exit(0)

    ind = mif.independence
    s = mif.summary
    # regime in parens, not "[...]", which rich would parse as markup.
    console.print(
        f"Model-validation independence ({escape(mif.regime)})  model: {escape(mif.model_id)}   "
        f"records complete={escape(s['complete'])} missing={escape(s['missing'])}"
    )
    reason = f"  ({escape(ind.reason)})" if ind.reason else ""
    console.print(
        f"  {_MARK[ind.status]} {'independence':<24} "
        f"{escape(ind.status)}{reason}"
    )
    for r in mif.records:
        rec = r.record
        who = f"maker={rec.maker or '-'} checker={rec.checker or '-'}"
        why = f"  ({escape(r.reason)})" if r.reason else ""
        console.print(
            f"    {_MARK[r.status]} {escape(rec.record_ref)}  {escape(rec.subject)}  "
            f"{escape(who)}{why}"
        )
    console.print(f"[dim]{escape(mif.banner)}[/dim]")
    raise typer.Exit(0)


def _no_trust_root_hint() -> str:
    """Why a seal record did not verify when no promote trust root is set, for THIS command.

    ``verify_sod``'s own text tells the reader to pass ``--ca-bundle`` or
    ``--insecure-self-signed``: right for ``nova seal verify``, but this command has
    neither flag, so only the environment variables can configure the trust root here.
    """
    from novafabric.promote.predicates import PROMOTE_CA_BUNDLE_ENV, PROMOTE_INSECURE_ENV

    return (
        "no promote trust root is configured, so the signer's identity cannot be checked "
        "(the certificate inside an envelope is chosen by whoever signed it). Set "
        f"{PROMOTE_CA_BUNDLE_ENV}=<pem>; for local development only, "
        f"{PROMOTE_INSECURE_ENV}=1 accepts any self-signed signer"
    )


def _with_this_commands_trust_hint(
    records: list[MakerCheckerRecord],
) -> list[MakerCheckerRecord]:
    """*records* with the verifier's no-trust-root advice replaced by :func:`_no_trust_root_hint`.

    The verifier's text is taken from the same check it ran (``PromoteTrust.require``),
    so only that exact advice is replaced; every other failure reason is kept as is.
    """
    from novafabric.promote.predicates import (
        EnvelopeError,
        PromoteTrust,
        UntrustedSignerError,
    )

    try:
        PromoteTrust.resolve().require()
        return records
    except UntrustedSignerError as exc:
        verifier_text = str(exc)
    except EnvelopeError:  # an unreadable CA bundle: the verifier names the variable's path
        return records
    hint = _no_trust_root_hint()
    return [
        rec.model_copy(
            update={"verification_failure": rec.verification_failure.replace(verifier_text, hint)}
        )
        if rec.verification_failure and verifier_text in rec.verification_failure
        else rec
        for rec in records
    ]


def _run_id_or_exit(capsule_ref: str) -> str:
    """The run id the bundle store keys *capsule_ref* by (a path gives its capsule's id); exit 2
    for a path that names no capsule."""
    from novafabric.cli._capsule_ref import CapsuleRefError, capsule_run_id

    try:
        return capsule_run_id(capsule_ref)
    except CapsuleRefError as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))} (--capsule-id)")
        raise typer.Exit(2) from exc


def _capsule_dir_or_absent(capsule_id: str) -> Path:
    """The capsule *capsule_id* names, or a path that does not exist.

    ``verify_sod`` recomputes the proposal's signed capsule digest from it (review
    cli-b-01), so an approval of since-changed or missing content reads as unverified.
    """
    from novafabric import _paths
    from novafabric._safe_path import capsule_ref_path
    from novafabric.cli._capsule_ref import CapsuleRefError, resolve_capsule_ref

    try:
        return resolve_capsule_ref(capsule_id)
    except CapsuleRefError:
        return capsule_ref_path(capsule_id, _paths.default_capsule_dir())
