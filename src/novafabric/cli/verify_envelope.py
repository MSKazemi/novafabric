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

"""``nova verify-envelope`` — verify a DSSE outer envelope (NF-029/030/031, ADR-0096).

A one-stop helper that verifies any NovaFabric DSSE envelope (Evidence Bundle wrap,
in-toto capsule Statement, or SLSA provenance) with a local Ed25519 public key — the
same verdict a third party gets from stock `cosign verify-blob-attestation`. Reads the
envelope JSON, recomputes the DSSE PAE, and checks the Ed25519 signature via the single
DSSE verifier in :mod:`novafabric.evidence.intoto`.
"""

from __future__ import annotations

import enum
import json
import re
from pathlib import Path
from typing import Annotated, Any, Optional

import typer
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from rich.console import Console

from novafabric._bounded_read import read_regular_bytes
from novafabric._oneline import visible
from novafabric.cli._markup import safe
from novafabric.compliance.incident.handover import HandoverError
from novafabric.compliance.incident.handover_check import (
    FileResult,
    cause_lines,
    check_approvals,
    check_files,
    is_handover,
    link_limit,
    render_report,
)
from novafabric.evidence.intoto import DSSE_PAYLOAD_TYPE, binds_empty_input, dsse_verify
from novafabric.evidence.selection import RepeatedKeyError, _unique_keys
from novafabric.evidence.signing import signing_key_id

console = Console(emoji=False)


class OutputFormat(str, enum.Enum):
    text = "text"
    report = "report"


_KEY_ID = re.compile(r"sha256:[0-9a-fA-F]{64}")


def _load_public_key(key_path: Path) -> Ed25519PublicKey:
    """Load an Ed25519 public key from a PEM file (accepts a private-key PEM too)."""
    try:
        data = read_regular_bytes(key_path)
    except OSError as exc:
        raise typer.BadParameter(f"cannot read {key_path}: {exc.strerror}") from None
    try:
        loaded: object = serialization.load_pem_public_key(data)
    except ValueError:
        try:
            priv = serialization.load_pem_private_key(data, password=None)
        except (ValueError, TypeError):
            raise typer.BadParameter(f"{key_path} is not a PEM key") from None
        loaded = priv.public_key()
    if not isinstance(loaded, Ed25519PublicKey):
        raise typer.BadParameter(f"{key_path} is not an Ed25519 key")
    return loaded


def _shape_error(env: object) -> str | None:
    """Why ``env`` is not a DSSE envelope :func:`dsse_verify` can read, or ``None``.

    ``dsse_verify`` indexes the parsed JSON directly, so a list, a non-string
    ``payloadType``/``payload`` or a non-object signature raised ``TypeError``
    or ``AttributeError`` — a traceback rather than a failed verification.
    """
    if not isinstance(env, dict):
        return "not a DSSE envelope: the JSON is not an object"
    if not isinstance(env.get("payloadType"), str) or not isinstance(env.get("payload"), str):
        return "not a DSSE envelope: payloadType and payload must be strings"
    signatures = env.get("signatures")
    if (
        not isinstance(signatures, list)
        or not signatures
        or not isinstance(signatures[0], dict)
        or not isinstance(signatures[0].get("sig"), str)
    ):
        return "not a DSSE envelope: signatures[0] must be an object with a 'sig' string"
    return None


def _print_handover_claims(statement: dict[str, Any]) -> None:
    """Say whose words an incident handover holds, so a pass is not read as covering them."""
    predicate = statement.get("predicate")
    for line in cause_lines(statement):
        console.print(f"  {safe(line)}", soft_wrap=True)
    links = predicate.get("links") if isinstance(predicate, dict) else None
    if not isinstance(links, list) or not links:
        return
    console.print(
        "  links are the signer's claims: the signature covers their text; "
        "their targets were not checked",
        soft_wrap=True,
    )
    for link in links:
        if isinstance(link, dict):
            console.print(
                f"    {safe(visible(link.get('kind')))}: {safe(visible(link.get('ref')))}"
                f"{safe(link_limit(link.get('kind')))}",
                soft_wrap=True,
            )


def _print_files(files: list[FileResult] | None) -> None:
    if files is None:
        console.print(
            "  bundle files: not checked (give each file with --bundle)", soft_wrap=True
        )
        return
    for f in files:
        console.print(
            f"  bundle file {safe(f.status.value)}: {safe(visible(f.name))}: {safe(f.detail)}",
            soft_wrap=True,
        )
    if all(f.ok for f in files):
        console.print(
            "  bundle files: all the files the signer named and no other; what is inside "
            "them was not checked (run `nova verify` on each)",
            soft_wrap=True,
        )
    else:
        console.print(
            "[red]✗ bundle check FAILED[/red]: these are not exactly the files the signer named",
            soft_wrap=True,
        )


def _print_approvals(statement: dict[str, Any], results: list[FileResult] | None) -> None:
    predicate = statement.get("predicate")
    named = predicate.get("approvals") if isinstance(predicate, dict) else None
    if results is None:
        if named:
            console.print(
                "  approval signatures: not checked (give each approval file with --approval)",
                soft_wrap=True,
            )
        return
    for f in results:
        console.print(
            f"  approval file {safe(f.status.value)}: {safe(visible(f.name))}: {safe(f.detail)}",
            soft_wrap=True,
        )
    if not all(f.ok for f in results):
        console.print("[red]✗ approval check FAILED[/red]", soft_wrap=True)


def verify_envelope_cmd(
    envelope: Annotated[Path, typer.Argument(help="Path to a DSSE envelope JSON file.")],
    key: Annotated[
        Path, typer.Option("--key", help="PEM-encoded Ed25519 public (or private) key.")
    ],
    expected_key_id: Annotated[
        Optional[str],
        typer.Option(
            "--expected-key-id",
            help="Fail unless --key has this id (sha256:<64 hex>), obtained from the "
            "signer separately from the envelope and the key.",
        ),
    ] = None,
    bundles: Annotated[
        Optional[list[Path]],
        typer.Option(
            "--bundle",
            help="With an incident handover: a bundle file you received (repeatable). "
            "Fails unless these are exactly the files the signer named.",
        ),
    ] = None,
    approval_files: Annotated[
        Optional[list[Path]],
        typer.Option(
            "--approval",
            help="With an incident handover: a signed approval file it names (repeatable). "
            "Its signature is verified here, under NOVAFABRIC_PROMOTE_CA_BUNDLE if set.",
        ),
    ] = None,
    output_format: Annotated[
        OutputFormat,
        typer.Option(
            "--format",
            help="text, or report: an incident handover as plain text (what is stated, by "
            "whom, what was checked, what it does not prove).",
        ),
    ] = OutputFormat.text,
) -> None:
    """Verify a DSSE envelope's Ed25519 signature (exit non-zero on failure).

    A run-capsule statement whose capsule digest is that of empty input fails too:
    it binds no capsule.yaml. Without --expected-key-id a pass does not say who
    holds the key.

    For an incident handover, --bundle also compares the files you received with the
    ones it names, by SHA-256. A missing, changed or additional file, a symbolic link
    and a file that cannot be read each fail. Without --bundle it says "not checked".
    --approval does the same for the signed approvals it names and verifies their
    signatures. A link of kind approval or decision is not a signature.

    \b
    Examples:
      nova verify-envelope handover.json --key signer.pub.pem \\
        --expected-key-id sha256:ID --bundle evidence.zip --format report
    """
    if expected_key_id is not None and not _KEY_ID.fullmatch(expected_key_id):
        raise typer.BadParameter(
            "expected sha256: followed by 64 hex digits", param_hint="'--expected-key-id'"
        )
    try:
        env = json.loads(envelope.read_text(encoding="utf-8"), object_pairs_hook=_unique_keys)
    except RepeatedKeyError as exc:  # it was read, and it has no one reading
        console.print(f"[red]✗ envelope verification FAILED[/red]: {safe(exc)}")
        raise typer.Exit(code=1) from exc
    except (OSError, ValueError) as exc:  # missing, unreadable or not JSON
        raise typer.BadParameter(
            f"cannot read the envelope {envelope}: {exc}", param_hint="'ENVELOPE'"
        ) from None
    public_key = _load_public_key(key)
    # Compared with the key that does the verifying, never with the envelope's own
    # ``keyid``: that field is unsigned, so anyone can write any id into it.
    if expected_key_id is not None:
        actual = signing_key_id(public_key)
        if actual != expected_key_id.lower():
            console.print(
                "[red]✗ envelope verification FAILED[/red]: key id mismatch: --key is "
                f"{safe(actual)}, expected {safe(expected_key_id.lower())}",
                soft_wrap=True,
            )
            raise typer.Exit(code=1)

    def _verify(pae: bytes, sig: bytes) -> bool:
        try:
            public_key.verify(sig, pae)
            return True
        except Exception:
            return False

    shape_error = _shape_error(env)
    if shape_error is not None:
        console.print(f"[red]✗ envelope verification FAILED[/red]: {safe(shape_error)}")
        raise typer.Exit(code=1)
    try:
        statement = dsse_verify(env, _verify)
    except (ValueError, KeyError, IndexError) as exc:
        console.print(f"[red]✗ envelope verification FAILED[/red]: {safe(exc)}")
        raise typer.Exit(code=1) from exc
    if binds_empty_input(statement):
        console.print(
            "[red]✗ envelope verification FAILED[/red]: the capsule digest is that of "
            "empty input, so the statement binds no capsule.yaml (the signature is valid)"
        )
        raise typer.Exit(code=1)

    files: list[FileResult] | None = None
    # The type is signed too: the same bytes under another one are not this statement.
    handover = env.get("payloadType") == DSSE_PAYLOAD_TYPE and is_handover(statement)
    if not handover and (bundles or approval_files or output_format is OutputFormat.report):
        console.print(
            "[red]✗ envelope check FAILED[/red]: --bundle, --approval and --format report "
            "need an incident handover, and this envelope is not one (its signature is valid)",
            soft_wrap=True,
        )
        raise typer.Exit(code=1)
    if bundles:
        try:
            files = check_files(statement, bundles)
        except HandoverError as exc:
            console.print(f"[red]✗ bundle check FAILED[/red]: {safe(exc)}", soft_wrap=True)
            raise typer.Exit(code=1) from exc
    approvals: list[FileResult] | None = None
    if approval_files:
        try:
            approvals = check_approvals(statement, approval_files)
        except HandoverError as exc:
            console.print(f"[red]✗ approval check FAILED[/red]: {safe(exc)}", soft_wrap=True)
            raise typer.Exit(code=1) from exc
    failed = not all(f.ok for f in [*(files or []), *(approvals or [])])
    if output_format is OutputFormat.report:
        report = render_report(
            statement,
            signer=public_key,
            expected_key_id=expected_key_id is not None,
            files=files,
            approvals=approvals,
        )
        typer.echo(report, nl=False)
        raise typer.Exit(code=1 if failed else 0)

    keyid = env.get("signatures", [{}])[0].get("keyid", "?")
    console.print(
        f"[green]✓ verified[/green]  payloadType={safe(env.get('payloadType'))}  "
        f"signer key id={safe(signing_key_id(public_key))}",
        soft_wrap=True,
    )
    # The envelope's own keyid is outside the signature: anyone can write any id there.
    console.print(f"  envelope keyid (unverified, not signed): {safe(keyid)}", soft_wrap=True)
    if expected_key_id is not None:
        console.print(
            f"  signer key id matches the expected id {safe(expected_key_id.lower())}",
            soft_wrap=True,
        )
    if handover:
        _print_handover_claims(statement)
        _print_files(files)
        _print_approvals(statement, approvals)
    if failed:
        raise typer.Exit(code=1)
