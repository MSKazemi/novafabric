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

"""``nova eval card`` and ``nova eval score`` sub-commands (NF-002/NF-010, ADR-0099).

Experimental. Surfaces the evidence-grade evaluation substrate:

    nova eval card new --source code --card-id exact-match --name "Exact Match" --out card.json
    nova eval card sign card.json                     # → signature block + digest (local keyring)
    nova eval card register card.json                 # → into the eval-card registry (signed-gated)
    nova eval card show  <card_id>@<version>          # → card JSON + digest
    nova eval card verify <card_id>@<version>         # → signature_ok / calibration → exit code
    nova eval card verify <ref> --trusted-key signer.pub --require-signature   # pinned key

    nova eval score add  --card <card_id>@<v> --subject <sha256:…> --value 0.82 \
                         --value-type numeric --source judge --name faithfulness \
                         --scores-file scores.jsonl
    nova eval score list --scores-file scores.jsonl [--source judge] [--json]

Sealing a Score into a Run Capsule attestation (``--reseal``) is a separate slice —
these commands operate on the eval-card registry and a plain ``scores.jsonl`` file.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import ValidationError
from rich.console import Console
from rich.table import Table

from novafabric.capsule._manifest_write import SealedCapsuleError, sealed_capsule_containing
from novafabric.cli._markup import safe as escape
from novafabric.cli._output import emit_json
from novafabric.cli.score_config import config_app
from novafabric.eval.card import (
    Calibration,
    CardVerification,
    EvalCard,
    JudgeModel,
    card_digest,
    sign_card,
    verification_record,
    verify_card,
)
from novafabric.eval.registry import (
    EvalCardError,
    EvalCardNotFoundError,
    asset_ref,
    card_exists,
    get_card,
    register_card,
)
from novafabric.eval.score_config import ScoreConfigViolation, validate_score_against_config
from novafabric.eval.score_config_catalog import find_config_for_score
from novafabric.eval.score_store import (
    ScoreStoreError,
    broken_seal_message,
    capsule_scores,
    names_capsule_log,
    score_target,
    scores_at,
)
from novafabric.eval.scores import (
    SCORES_FILENAME,
    Score,
    ScoreSource,
    ScoreValueType,
    append_score,
    score_records,
)
from novafabric.trust.keyring import KeyNotFoundError, ensure_keypair, fingerprint_of

console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)

card_app = typer.Typer(name="card", help="Manage signed eval cards.", no_args_is_help=True)
score_app = typer.Typer(
    name="score", help="Record and list evidence-grade scores.", no_args_is_help=True
)
score_app.add_typer(config_app, name="config")


def _parse_ref(ref: str) -> tuple[str, str]:
    if "@" not in ref:
        raise typer.BadParameter(
            f"Invalid card ref {ref!r}: expected card_id@version", param_hint="ref"
        )
    card_id, version = ref.rsplit("@", 1)
    return card_id, version


def _resolve_scores_path(scores_file: Path | None, capsule: Path | None) -> Path:
    """Resolve where scores.jsonl lives.

    A ``--capsule`` dir writes ``<capsule>/scores.jsonl`` so the score is covered by
    the capsule Merkle root and sealed into any Evidence Bundle built from that capsule
    (NF-002 req 10) — the existing seal path hashes every capsule file, no seal change
    needed. ``--scores-file`` targets a standalone file instead.
    """
    if capsule is not None:
        return capsule / SCORES_FILENAME
    if scores_file is not None:
        return scores_file
    raise typer.BadParameter("provide --capsule <dir> or --scores-file <path>")


def _coerce_value(raw: str, value_type: ScoreValueType) -> bool | float | str:
    if value_type is ScoreValueType.NUMERIC:
        try:
            return float(raw)
        except ValueError as exc:
            raise typer.BadParameter(f"--value {raw!r} is not numeric") from exc
    if value_type is ScoreValueType.BOOLEAN:
        low = raw.strip().lower()
        if low in ("true", "1", "yes", "pass"):
            return True
        if low in ("false", "0", "no", "fail"):
            return False
        raise typer.BadParameter(f"--value {raw!r} is not a boolean")
    return raw


# ── nova eval card ───────────────────────────────────────────────────────────


@card_app.command("new")
def card_new(
    source: Annotated[ScoreSource, typer.Option(help="Evaluator kind.")],
    card_id: Annotated[str, typer.Option("--card-id", help="Stable evaluator id.")],
    name: Annotated[str, typer.Option(help="Human-readable name.")],
    version: Annotated[str, typer.Option(help="Semantic version.")] = "0.1.0",
    judge_model: Annotated[
        str | None, typer.Option(help="Judge model name (required for --source judge).")
    ] = None,
    endpoint_ref: Annotated[
        str, typer.Option(help="Judge endpoint reference, e.g. env:VAR (no hardcoded URL).")
    ] = "env:NOVA_JUDGE_ENDPOINT",
    prompt_version: Annotated[str | None, typer.Option(help="Judge prompt version.")] = None,
    rubric: Annotated[str | None, typer.Option(help="Judge rubric text.")] = None,
    dataset: Annotated[str | None, typer.Option(help="Dataset version / ref.")] = None,
    human_agreement: Annotated[
        float | None,
        typer.Option(
            help="Judge-vs-human agreement; recorded as calibration only with --n > 0 (judge only)."
        ),
    ] = None,
    n: Annotated[
        int, typer.Option(help="Judge calibration sample size (with --human-agreement).")
    ] = 0,
    metric: Annotated[
        str, typer.Option(help="Agreement metric of the judge calibration.")
    ] = "cohen_kappa",
    out: Annotated[Path | None, typer.Option(help="Card JSON out (default stdout).")] = None,
) -> None:
    """Create a new (unsigned) eval card."""
    judge = None
    calibration = None
    if source is ScoreSource.JUDGE:
        if judge_model is None:
            raise typer.BadParameter("judge cards require --judge-model")
        judge = JudgeModel(name=judge_model, endpoint_ref=endpoint_ref)
        if human_agreement is not None and n > 0:
            calibration = Calibration(human_agreement=human_agreement, n=n, metric=metric)
    try:
        card = EvalCard(
            card_id=card_id,
            name=name,
            version=version,
            source=source,
            judge_model=judge,
            prompt_version=prompt_version,
            rubric=rubric,
            dataset_version=dataset,
            calibration=calibration,
        )
    except ValueError as exc:
        console.print(f"[red]Invalid card:[/red] {escape(exc)}")
        raise typer.Exit(code=1) from exc
    payload = card.model_dump_json(exclude_none=True, indent=2)
    if out is None:
        emit_json(payload)
    else:
        out.write_text(payload + "\n", encoding="utf-8")
        err_console.print(f"[green]Wrote[/green] {escape(out)}  digest={escape(card_digest(card))}")


@card_app.command("sign")
def card_sign(
    card_file: Annotated[Path, typer.Argument(help="Path to a card JSON file.")],
    identity: Annotated[
        str | None, typer.Option(help="Keyring identity (default: <user>@<host>).")
    ] = None,
    out: Annotated[Path | None, typer.Option(help="Signed card out (default: overwrite).")] = None,
) -> None:
    """Sign a card with the local Ed25519 keyring and print its digest."""
    card = _load_card(card_file)
    private_key, fingerprint = ensure_keypair(identity)
    signed = sign_card(card, private_key, key_id=fingerprint)
    target = out or card_file
    if out is None:  # a named --out is checked for every command
        from novafabric.cli._sealed_output import check_chosen_output  # noqa: PLC0415

        check_chosen_output(target, flag="--out")
    target.write_text(signed.model_dump_json(exclude_none=True, indent=2) + "\n", encoding="utf-8")
    console.print(
        f"[green]Signed[/green] {escape(target)}  key_id={escape(fingerprint)}  "
        f"digest={escape(card_digest(signed))}"
    )


@card_app.command("register")
def card_register(
    card_file: Annotated[Path, typer.Argument(help="Path to a signed card JSON file.")],
) -> None:
    """Register a signed card into the eval-card registry."""
    card = _load_card(card_file)
    try:
        digest = register_card(card)
    except EvalCardError as exc:
        console.print(f"[red]Registration refused:[/red] {escape(exc)}")
        raise typer.Exit(code=1) from exc
    console.print(f"[green]Registered[/green] {escape(asset_ref(card))}\n  digest={escape(digest)}")


@card_app.command("show")
def card_show(
    ref: Annotated[str, typer.Argument(help="card_id@version")],
) -> None:
    """Print a registered card and its digest."""
    card_id, version = _parse_ref(ref)
    try:
        card = get_card(card_id, version)
    except EvalCardNotFoundError as exc:
        console.print(f"[red]{escape(exc)}[/red]")
        raise typer.Exit(code=1) from exc
    emit_json(card.model_dump_json(exclude_none=True))
    err_console.print(f"digest={escape(card_digest(card))}")


def _load_card(card_file: Path) -> EvalCard:
    try:
        return EvalCard.model_validate_json(card_file.read_text(encoding="utf-8"))
    except ValidationError as exc:
        raise typer.BadParameter(
            f"{card_file} is not an eval card ({exc.error_count()} validation error(s))"
        ) from exc


def _load_pinned_key(path: Path) -> Ed25519PublicKey:
    """Load the one Ed25519 public key in *path* for ``card verify --trusted-key``.

    Reuses the evidence trust-list loader (regular file only, bounded read, every
    block an Ed25519 ``PUBLIC KEY``). A file holding more than one key is refused:
    the flag pins exactly one key. Any failure exits 2 — an unusable pin is never
    downgraded to the local keyring.
    """
    # Lazy, as in `nova verify`: keeps the evidence verifier off the CLI import path.
    from novafabric.evidence.bundle_verify import TrustedKeysError, load_trusted_public_keys

    try:
        blocks = load_trusted_public_keys(path)
    except TrustedKeysError as exc:
        console.print(
            f"[red]Error:[/red] cannot use --trusted-key: {escape(str(exc))}; nothing was created.",
            soft_wrap=True,
        )
        raise typer.Exit(code=2) from None
    if len(blocks) != 1:
        console.print(
            f"[red]Error:[/red] cannot use --trusted-key: {escape(str(path))} holds "
            f"{len(blocks)} public keys; pass a file with exactly one.",
            soft_wrap=True,
        )
        raise typer.Exit(code=2)
    key = serialization.load_pem_public_key(blocks[0])
    if not isinstance(key, Ed25519PublicKey):  # the loader already refuses this
        console.print(
            f"[red]Error:[/red] {escape(str(path))} is not an Ed25519 public key.", soft_wrap=True
        )
        raise typer.Exit(code=2)
    return key


@card_app.command("verify")
def card_verify(
    ref: Annotated[str, typer.Argument(help="card_id@version")],
    identity: Annotated[
        str | None,
        typer.Option(help="Keyring identity to verify with (unpinned; not with --trusted-key)."),
    ] = None,
    trusted_key: Annotated[
        Path | None,
        typer.Option(
            "--trusted-key",
            help="PEM file holding the one Ed25519 public key the card must be signed by. "
            "Verifies against exactly that key; the local keyring is not read.",
        ),
    ] = None,
    require_signature: Annotated[
        bool,
        typer.Option(
            "--require-signature",
            help="Refuse (exit 2) unless --trusted-key pins the signer's key.",
        ),
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON instead of text.")] = False,
) -> None:
    """Verify a registered card's signature and calibration (non-zero on failure)."""
    # Flag checks come first, before the registry is opened: a refused call reads
    # and writes nothing.
    if trusted_key is not None and identity is not None:
        console.print(
            "[red]Error:[/red] --trusted-key and --identity are exclusive: "
            "--trusted-key verifies against the pinned key only.",
            soft_wrap=True,
        )
        raise typer.Exit(code=2)
    if require_signature and trusted_key is None:
        console.print(
            "[red]Error:[/red] --require-signature needs --trusted-key PATH: a signature "
            "checked against the local keyring only shows that a key on this machine signed "
            "it. Nothing was created.",
            soft_wrap=True,
        )
        raise typer.Exit(code=2)
    pinned = _load_pinned_key(trusted_key) if trusted_key is not None else None
    card_id, version = _parse_ref(ref)
    try:
        card = get_card(card_id, version)
    except EvalCardNotFoundError as exc:
        console.print(f"[red]{escape(exc)}[/red]")
        raise typer.Exit(code=1) from exc
    if pinned is not None and as_json:
        record = verification_record(ref, card, pinned)
        emit_json(json.dumps(record))
        if not record["ok"]:
            raise typer.Exit(code=1)
        return
    if pinned is not None:
        pinned_fp = fingerprint_of(pinned)
        pinned_result = verify_card(card, pinned)
        console.print(
            f"signature_ok={escape(pinned_result.signature_ok)}  "
            f"calibration_present={escape(pinned_result.calibration_present)}  "
            f"digest={escape(pinned_result.digest)}"
        )
        if pinned_result.signature_ok:
            console.print(f"valid under pinned key {escape(pinned_fp)}")
        elif card.signature is None:
            console.print("card is unsigned")
        else:
            console.print(
                f"signature does not verify under pinned key {escape(pinned_fp)} "
                f"(card names key_id {escape(card.signature.key_id)})",
                soft_wrap=True,
            )
        if not pinned_result.ok:
            raise typer.Exit(code=1)
        return
    # create=False: verifying must never mint a signing key. With the default, a
    # mistyped --identity (or a machine with no keyring yet) wrote a fresh private
    # key into the keyring, which a later `card sign --identity` then used silently.
    try:
        private_key, fingerprint = ensure_keypair(identity, create=False)
    except KeyNotFoundError as exc:
        console.print(
            f"[yellow]No local key[/yellow]: {escape(str(exc))} — cannot verify locally; "
            "nothing was created.",
            soft_wrap=True,
        )
        raise typer.Exit(code=2) from exc
    if card.signature is not None and card.signature.key_id != fingerprint:
        console.print(
            f"[yellow]key_id mismatch[/yellow]: card signed by {escape(card.signature.key_id)}, "
            f"local key is {escape(fingerprint)} — cannot verify locally"
        )
        raise typer.Exit(code=2)
    if as_json:
        record = verification_record(ref, card, private_key.public_key(), pinned=False)
        emit_json(json.dumps(record))
        if not record["ok"]:
            raise typer.Exit(code=1)
        return
    result: CardVerification = verify_card(card, private_key.public_key())
    console.print(
        f"signature_ok={escape(result.signature_ok)}  "
        f"calibration_present={escape(result.calibration_present)}  "
        f"digest={escape(result.digest)}"
    )
    if result.signature_ok:
        # A keyring key is not a trust anchor: say so rather than imply "verified".
        console.print(
            f"valid under local key {escape(fingerprint)}, not pinned "
            "(pass --trusted-key to verify against a pinned key)",
            soft_wrap=True,
        )
    if not result.ok:
        raise typer.Exit(code=1)


# ── nova eval score ──────────────────────────────────────────────────────────


@score_app.command("add")
def score_add(
    card: Annotated[str, typer.Option(help="Eval card ref card_id@version.")],
    subject: Annotated[str, typer.Option(help="sha256:<hex> of the scored span/capsule.")],
    value: Annotated[str, typer.Option(help="Score value (coerced per --value-type).")],
    scores_file: Annotated[
        Path | None, typer.Option("--scores-file", help="Path to scores.jsonl.")
    ] = None,
    capsule: Annotated[
        Path | None, typer.Option(help="Capsule dir (sealed: score store).")
    ] = None,
    value_type: Annotated[
        ScoreValueType, typer.Option(help="boolean|categorical|numeric.")
    ] = ScoreValueType.NUMERIC,
    source: Annotated[
        ScoreSource, typer.Option(help="human|heuristic|code|judge.")
    ] = ScoreSource.JUDGE,
    name: Annotated[str, typer.Option(help="Metric name.")] = "score",
    subject_kind: Annotated[str, typer.Option(help="span|capsule.")] = "span",
    run_id: Annotated[str | None, typer.Option(help="Optional run/capsule ULID.")] = None,
    validate_scores: Annotated[
        bool,
        typer.Option(
            "--validate-scores",
            help="Validate against a registered score config for --name (ADR-0117; "
            "default off — no matching config still appends a free score).",
        ),
    ] = False,
) -> None:
    """Append an evidence-grade Score to a scores.jsonl file.

    With ``--capsule``, an unsealed capsule gets the line in its ``scores.jsonl``; a
    sealed one is not changed and the line goes to the score store under
    ``$NOVAFABRIC_HOME/scores``, where every score reader finds it. Any other file in a
    sealed capsule is refused, with nothing written. Refuses if the card ref does
    not resolve to a registered eval card (req 2), or — with ``--validate-scores`` — if
    the value violates the score config governing ``--name`` (ADR-0117 D2).
    """
    # A capsule's own scores.jsonl names the capsule.
    if capsule is None and scores_file is not None and names_capsule_log(scores_file):
        capsule = scores_file.parent
    try:
        target = score_target(capsule) if capsule is not None else None
    except ScoreStoreError as exc:
        raise typer.BadParameter(str(exc)) from exc
    path = None if target is not None else _resolve_scores_path(scores_file, None)
    log_file = path if target is None else target.capsule_log
    sealed = None if log_file is None else sealed_capsule_containing(log_file)
    if sealed is not None:
        raise typer.BadParameter(
            f"{log_file} is in the sealed capsule {sealed}; nothing was written. "
            "Use --capsule with the capsule directory, or a file outside it."
        )
    card_id, version = _parse_ref(card)
    try:
        eval_card = get_card(card_id, version)
    except EvalCardNotFoundError as exc:
        console.print(
            f"[red]{escape(exc)}[/red] — register it first with `nova eval card register`"
        )
        raise typer.Exit(code=1) from exc
    digest = card_digest(eval_card)
    if not card_exists(digest):
        console.print(f"[red]eval card digest {escape(digest)} not registered[/red]")
        raise typer.Exit(code=1)
    try:
        score = Score(
            subject=subject,
            subject_kind=subject_kind,
            name=name,
            value=_coerce_value(value, value_type),
            value_type=value_type,
            source=source,
            evaluator_id=eval_card.card_id,
            eval_card_digest=digest,
            run_id=run_id,
        )
    except ValueError as exc:
        console.print(f"[red]Invalid score:[/red] {escape(exc)}")
        raise typer.Exit(code=1) from exc
    if validate_scores:
        config = find_config_for_score(name)
        if config is not None:
            try:
                validate_score_against_config(score, config)
            except ScoreConfigViolation as exc:
                console.print(f"[red]Score config violation:[/red] {escape(exc)} — not appended")
                raise typer.Exit(code=1) from exc
    try:
        if target is not None:
            target.append(score)
        else:
            assert path is not None
            append_score(path, score)
    except (SealedCapsuleError, ScoreStoreError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    where = path if target is None else target.location
    console.print(
        f"[green]Recorded[/green] {escape(score.score_id)}  "
        f"{escape(name)}={escape(score.value)}  → {escape(where)}"
    )


@score_app.command("list")
def score_list(
    scores_file: Annotated[
        Path | None, typer.Option("--scores-file", help="Path to scores.jsonl.")
    ] = None,
    capsule: Annotated[
        Path | None, typer.Option(help="Capsule dir; reads <capsule>/scores.jsonl.")
    ] = None,
    source: Annotated[ScoreSource | None, typer.Option(help="Filter by source.")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON instead of a table.")] = False,
) -> None:
    """List Scores in a scores.jsonl file (or a capsule's score log)."""
    if capsule is None and scores_file is not None and names_capsule_log(scores_file):
        capsule = scores_file.parent
    # An absent log in an existing capsule is empty; a path that is not there is a mistake.
    if capsule is not None and not capsule.is_dir():
        raise typer.BadParameter(f"not a capsule directory: {capsule}")
    if capsule is None and scores_file is not None and not scores_file.exists():
        raise typer.BadParameter(f"no such scores file: {scores_file}")
    try:
        # --capsule names a capsule; a typed file may be a capsule's own log.
        scores = (
            capsule_scores(capsule)
            if capsule is not None
            else scores_at(_resolve_scores_path(scores_file, None))
        )
    except ValueError as exc:  # unreadable (a link, FIFO) or invalid score log
        raise typer.BadParameter(str(exc)) from exc
    broken = None if capsule is None else broken_seal_message(capsule)
    if broken is not None:  # stderr: --json output stays the list of scores
        typer.echo(f"seal_invalid: {broken}", err=True)
    if as_json:
        emit_json(json.dumps(score_records(scores, source)))
        return
    if source is not None:
        scores = [s for s in scores if s.source is source]
    table = Table(title=f"scores ({len(scores)})")
    for col in ("score_id", "name", "value", "type", "source", "eval_card_digest"):
        table.add_column(col, overflow="fold")
    for s in scores:
        value = f"{s.value} (withdrawal)" if s.withdrawn else str(s.value)
        origin = f"{s.source.value} (imported)" if s.imported else s.source.value
        table.add_row(
            escape(s.score_id),
            escape(s.name),
            escape(value),
            s.value_type.value,
            origin,
            s.eval_card_digest,
        )
    err_console.print(table)
