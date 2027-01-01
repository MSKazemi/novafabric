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
"""``nova incident`` — first-class incident record + Art. 73 deadline clock.

Experimental (ADR-0088, gap-010).  Fully offline/local-mode: the record lives
in ``$NOVAFABRIC_HOME/incidents.db``.
"""

from __future__ import annotations

import base64
import enum
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import typer

from novafabric._oneline import visible
from novafabric._safe_path import publish_text
from novafabric.compliance.incident.aim_export import (
    build_aim_report,
    build_nis2_report_from_incident,
)
from novafabric.compliance.incident.clock import DeadlineClock
from novafabric.compliance.incident.dora_export import build_dora_report
from novafabric.compliance.incident.handover import CauseBasis, StatedCause, build_handover
from novafabric.compliance.incident.models import (
    Incident,
    IncidentNotFoundError,
    IncidentSeverity,
    IncidentStatus,
    IncidentTransitionError,
)
from novafabric.compliance.incident.store import IncidentStore
from novafabric.evidence.signing import LocalSigner

incident_app = typer.Typer(
    help=(
        "Record and track AI incidents with EU AI Act Art. 73 deadline "
        "awareness (experimental). Deadline outputs are operational aids, "
        "not legal advice."
    ),
    no_args_is_help=True,
)

_DISCLAIMER = "Note: deadlines are operational aids, not legal advice (ADR-0088)."


class ExportFormat(str, enum.Enum):
    """Incident report export targets."""

    AIM = "aim"
    NIS2 = "nis2"
    DORA = "dora"


def _parse_ts(value: str, param_name: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise typer.BadParameter(
            f"{param_name} must be ISO 8601 (e.g. 2026-06-12T10:00:00+00:00)"
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


@incident_app.command("open")
def incident_open_cmd(
    title: str = typer.Option(..., "--title", help="Short human description"),
    classification: str = typer.Option(
        ...,
        "--classification",
        help=(
            "Incident taxonomy value (cap-005 vocabulary); keywords 'death', "
            "'widespread', 'critical_infrastructure' select stricter Art. 73 "
            "deadlines"
        ),
    ),
    severity: IncidentSeverity = typer.Option(
        ..., "--severity", help="critical|high|medium|low"
    ),
    occurred_at: str = typer.Option(
        ..., "--occurred-at", help="ISO 8601 UTC timestamp of the incident event"
    ),
    aware_at: str | None = typer.Option(
        None,
        "--aware-at",
        help="ISO 8601 UTC timestamp of operator awareness (Art. 73 clock anchor)",
    ),
    run_ids: list[str] = typer.Option(
        [], "--run-id", help="Linked run-capsule ID (repeatable)"
    ),
) -> None:
    """Open a new incident record.

    Scope: local incident store under NOVAFABRIC_HOME.

    \b
    Examples:
      nova incident open --title "Tool misuse in prod agent" \\
        --classification unauthorized_tool_use --severity high \\
        --occurred-at 2026-06-10T08:00:00+00:00 --run-id run-abc123
    """
    try:
        incident = Incident(
            title=title,
            classification=classification,
            severity=severity,
            occurred_at=_parse_ts(occurred_at, "--occurred-at"),
            aware_at=_parse_ts(aware_at, "--aware-at") if aware_at else None,
            run_ids=list(run_ids),
        )
    except ValueError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    with IncidentStore() as store:
        store.create(incident)
    typer.echo(f"Opened incident {incident.id} (status={incident.status.value})")
    typer.echo(_DISCLAIMER)


@incident_app.command("list")
def incident_list_cmd() -> None:
    """List incidents with status and most-pressing deadline.

    Scope: local incident store under NOVAFABRIC_HOME.

    \b
    Examples:
      nova incident list
    """
    now = datetime.now(timezone.utc)
    with IncidentStore(read=True) as store:
        incidents = store.list_all()
    if not incidents:
        typer.echo("No incidents recorded.")
        return
    for inc in incidents:
        pressing = DeadlineClock.compute(inc, now=now)[0]
        flag = "OVERDUE" if pressing.overdue else f"{pressing.days_remaining}d left"
        typer.echo(
            f"{inc.id}  [{inc.status.value:8}]  {inc.severity.value:8}  "
            f"{flag:>10}  {visible(inc.title)}"
        )
    typer.echo(_DISCLAIMER)


@incident_app.command("status")
def incident_status_cmd(
    incident_id: str = typer.Argument(..., help="Incident identifier"),
) -> None:
    """Show the full incident record and its Art. 73 deadline table.

    Scope: local incident store under NOVAFABRIC_HOME.

    \b
    Examples:
      nova incident status inc-0123abcd4567
    """
    now = datetime.now(timezone.utc)
    with IncidentStore(read=True) as store:
        try:
            incident = store.get(incident_id)
        except IncidentNotFoundError as exc:
            typer.echo(f"Error: incident not found: {incident_id}", err=True)
            raise typer.Exit(1) from exc
    typer.echo(f"id:             {incident.id}")
    # Typed by whoever opened the incident, over the API too: no control codes to the terminal.
    typer.echo(f"title:          {visible(incident.title)}")
    typer.echo(f"classification: {visible(incident.classification)}")
    typer.echo(f"severity:       {incident.severity.value}")
    typer.echo(f"status:         {incident.status.value}")
    typer.echo(f"occurred_at:    {incident.occurred_at.isoformat()}")
    aware_text = (
        incident.aware_at.isoformat()
        if incident.aware_at
        else "(unset — clock falls back to occurred_at)"
    )
    typer.echo(f"aware_at:       {aware_text}")
    typer.echo(f"run_ids:        {', '.join(map(visible, incident.run_ids)) or '(none)'}")
    typer.echo(f"attestation:    {visible(incident.attestation_ref or '(none)')}")
    typer.echo("")
    typer.echo("Art. 73 reporting deadlines:")
    for d in DeadlineClock.compute(incident, now=now):
        state = "OVERDUE" if d.overdue else f"{d.days_remaining} day(s) remaining"
        typer.echo(f"  {d.obligation.value:40} {d.deadline.isoformat()}  {state}")
        typer.echo(f"      basis: {d.basis}")
    typer.echo(_DISCLAIMER)


@incident_app.command("export")
def incident_export_cmd(
    incident_id: str = typer.Argument(..., help="Incident identifier"),
    format_: ExportFormat = typer.Option(
        ExportFormat.AIM, "--format", help="Report target: aim|nis2|dora"
    ),
    output: Path | None = typer.Option(
        None, "--output", help="Output path (default: incident-<id>-<format>.json)"
    ),
) -> None:
    """Render an incident report (OECD AIM, NIS2, or EU DORA) from the stored record.

    Writing an `aim` or `nis2` export transitions an `open` incident to `reported`. The `dora`
    format is a **DRAFT projection** (``transmitted: false``, ADR-0159 D5) and does **not**
    transition the incident — it transmits nothing.

    Scope: local incident store under NOVAFABRIC_HOME; writes one JSON file.

    \b
    Examples:
      nova incident export inc-0123abcd4567 --format aim
      nova incident export inc-0123abcd4567 --format nis2 --output report.json
      nova incident export inc-0123abcd4567 --format dora
    """
    with IncidentStore(read=True) as store:
        try:
            incident = store.get(incident_id)
        except IncidentNotFoundError as exc:
            typer.echo(f"Error: incident not found: {incident_id}", err=True)
            raise typer.Exit(1) from exc
        if format_ is ExportFormat.AIM:
            payload = build_aim_report(incident)
        elif format_ is ExportFormat.DORA:
            payload = build_dora_report(
                incident, now=datetime.now(timezone.utc)
            ).model_dump(mode="json")
        else:
            payload = build_nis2_report_from_incident(incident).model_dump()
        path = output or Path(f"incident-{incident.id}-{format_.value}.json")
        if output is None:  # a named --output is checked for every command
            from novafabric.cli._sealed_output import check_chosen_output  # noqa: PLC0415

            check_chosen_output(path)
        text = json.dumps(payload, indent=2, default=str) + "\n"
        try:
            publish_text(path, text, chosen=output is not None, encoding=None)
        except OSError as exc:
            # A missing parent directory, a directory at --output, or no write
            # permission used to escape as a traceback. The incident is NOT
            # transitioned: nothing was written to report.
            reason = exc.strerror or type(exc).__name__
            typer.echo(f"Error: cannot write {path}: {reason}", err=True)
            raise typer.Exit(1) from exc
        # DORA is a non-transmitted DRAFT — never transition the incident on it.
        if format_ is not ExportFormat.DORA and incident.status is IncidentStatus.OPEN:
            try:
                store.transition(
                    incident.id, IncidentStatus.REPORTED,
                    expected=IncidentStatus.OPEN, actor="cli",
                )
            except IncidentTransitionError as exc:
                typer.echo(f"Status not changed: {exc}", err=True)
            else:
                typer.echo(f"Incident {incident.id}: open -> reported")
    typer.echo(f"Wrote {format_.value} report to {path}")
    typer.echo(_DISCLAIMER)


@incident_app.command("handover")
def incident_handover_cmd(
    incident_id: str = typer.Argument(..., help="Incident identifier"),
    bundles: list[Path] = typer.Option(
        ...,
        "--bundle",
        exists=True,
        dir_okay=False,
        help="Evidence Bundle ZIP of a linked run (repeatable)",
    ),
    links: Optional[list[str]] = typer.Option(
        None,
        "--link",
        help="KIND=REF, signed as your claim and not checked (repeatable). KIND: "
        "decision, approval, investigation, pull_request or retest",
    ),
    cause: Optional[str] = typer.Option(
        None,
        "--cause",
        help="A cause in your words, one line, signed as your claim and not checked",
    ),
    cause_basis: Optional[CauseBasis] = typer.Option(
        None,
        "--cause-basis",
        help="With --cause: hypothesis (the default), or supported, which needs --cause-evidence",
    ),
    cause_evidence: Optional[list[str]] = typer.Option(
        None,
        "--cause-evidence",
        help="With --cause: KIND=REF of evidence this handover names (repeatable). "
        "bundle=FILE_NAME, run=RUN_ID (of a run in a bundle) or link=REF (of a --link)",
    ),
    approvals: Optional[list[Path]] = typer.Option(
        None,
        "--approval",
        exists=True,
        dir_okay=False,
        help="A signed approval file from `nova seal approve` (repeatable), verified before "
        "it is named. The approver is recorded by key fingerprint, not by name",
    ),
    key: Path = typer.Option(
        ...,
        "--key",
        exists=True,
        dir_okay=False,
        help="PEM-encoded Ed25519 private key that signs the handover",
    ),
    output: Path = typer.Option(
        ..., "--output", "-o", help="Path of the signed handover (DSSE JSON) to write"
    ),
) -> None:
    """Sign which Evidence Bundles belong to an incident, for a postmortem handover.

    Writes a DSSE envelope holding the incident record (without its title or history),
    each bundle's SHA-256, run ids, signer and seal notes, and the linked runs no
    bundle covers. It copies none of a bundle's records. Words that somebody typed,
    such as the classification, a file name or a seal note, are signed as that
    party's (text_sources); one that looks like a secret, or holds an e-mail address or a
    written telephone number, is refused. Names of people are not recognised. Every bundle must
    verify and hold a linked run. The incident's status is not changed.

    It states no cause unless you give --cause. That is signed as your claim, as a
    hypothesis or as supported by the evidence you name; nothing tests it.

    With an evidence trust list (NOVAFABRIC_EVIDENCE_TRUSTED_KEYS), a bundle signed
    by any other key is refused. Without one, the handover marks each bundle
    unanchored and the command warns.

    The recipient checks it with `nova verify-envelope`, compares each bundle's
    SHA-256 and runs `nova verify` on the bundle.

    --link adds a reference such as approval=CHG-4411 or retest=RUN_ID. The signature
    covers the text you typed; nothing is fetched and nothing shows that the target
    exists or says what the link implies.

    A link is not a signature. For an approver's own, give --approval the file that
    `nova seal approve` stored. It must verify, and chain to
    NOVAFABRIC_PROMOTE_CA_BUNDLE if that is set; without it the handover says unanchored.

    Scope: local incident store under NOVAFABRIC_HOME; writes one JSON file.

    \b
    Examples:
      nova incident handover inc-0123abcd4567 --bundle evidence.zip \\
        --key ~/.novafabric/keys/signing_key.pem --output handover.json
    """
    with IncidentStore(read=True) as store:
        try:
            incident = store.get(incident_id)
        except IncidentNotFoundError as exc:
            typer.echo(f"Error: incident not found: {incident_id}", err=True)
            raise typer.Exit(1) from exc
    if cause is None and (cause_basis or cause_evidence):
        typer.echo("Error: --cause-basis and --cause-evidence need --cause", err=True)
        raise typer.Exit(1)
    stated = None
    if cause is not None:
        basis = cause_basis or CauseBasis.HYPOTHESIS
        stated = StatedCause(cause, basis, cause_evidence or ())
    approvals = approvals or []
    if output.exists() and any(output.samefile(p) for p in (key, *bundles, *approvals)):
        typer.echo("Error: --output is one of the input files", err=True)
        raise typer.Exit(1)
    try:
        signer = LocalSigner(key)
        envelope = build_handover(
            incident,
            bundles,
            signer,
            now=datetime.now(timezone.utc),
            links=links or (),
            cause=stated,
            approvals=approvals,
        )
    except (OSError, ValueError) as exc:  # HandoverError is a ValueError
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    try:
        output.write_text(json.dumps(envelope, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        typer.echo(f"Error: cannot write {output}: {reason}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"Wrote signed handover to {output} (signer {signer.keyid})")
    predicate = json.loads(base64.b64decode(envelope["payload"]))["predicate"]
    missing = predicate["runs_without_evidence"]
    if missing:
        typer.echo(f"Linked runs with no bundle here: {', '.join(map(visible, missing))}")
    unanchored = predicate["runs_with_unanchored_evidence"]
    if unanchored:
        typer.echo(
            "Warning: no evidence trust list, so nothing checked who signed the bundles. "
            f"Runs with unanchored evidence only: {', '.join(map(visible, unanchored))}",
            err=True,
        )
    notes = sum(len(entry["seal_notes"]) for entry in predicate["bundles"])
    if notes:
        typer.echo(f"Warning: {notes} seal note(s) are recorded in the handover.", err=True)
    if links:
        typer.echo(f"{len(links)} link(s) signed as your claims; none was fetched or checked.")
        if any(link.partition("=")[0] in ("approval", "decision") for link in links):
            typer.echo(
                "Warning: decision and approval links are not signatures; no approver "
                "signed them.",
                err=True,
            )
    signed = predicate.get("approvals", [])
    if signed:
        typer.echo(f"{len(signed)} signed approval(s) verified and named by digest and key.")
    if any(entry["signer_trust"] == "unanchored" for entry in signed):
        typer.echo(
            "Warning: no NOVAFABRIC_PROMOTE_CA_BUNDLE, so nothing checked who holds an "
            "approver's key: the handover says unanchored.",
            err=True,
        )
    if stated is not None:
        typer.echo(f"Cause signed as your claim ({stated.basis.value}); nothing tested it.")
    typer.echo("The signature does not show a cause, or that the record is true or complete.")
