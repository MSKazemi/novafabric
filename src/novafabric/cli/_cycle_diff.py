"""``nova diff --cycles``: compare two signed assessment cycles (experimental).

The comparison and every check are
:func:`novafabric.evidence.assessment_cycle.diff_cycles`. This module only finds the
files and prints the result. Whatever cannot be read or verified ends the command
before anything is written to stdout, so a script never sees part of a comparison.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import typer

from novafabric._oneline import visible

#: A signed cycle file: the largest payload the library accepts, plus its signatures.
_MAX_CYCLE_FILE_BYTES = 17 * 1024 * 1024
#: A PEM public key is well under 1 KiB; this only stops a wrong path from filling memory.
_MAX_KEY_BYTES = 64 * 1024
#: Names printed for one bundle directory; the rest are counted.
_MAX_NAMES = 10


def _read(path: Path, limit: int, what: str) -> bytes:
    # is_file() first: opening a FIFO would wait for a writer for ever.
    if not path.is_file():
        raise ValueError(f"{what} {path}: not a regular file")
    with path.open("rb") as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{what} {path}: larger than {limit} bytes")
    return data


def _key(path: Path, what: str) -> bytes:
    from novafabric.evidence.signing import verify_with_pem  # noqa: PLC0415

    pem = _read(path, _MAX_KEY_BYTES, what)
    try:
        verify_with_pem(pem, b"", b"")  # raises for a key that cannot verify anything
    except ValueError as exc:
        raise ValueError(f"{what} {path}: not an Ed25519 public key in PEM format") from exc
    return pem


def _envelope(path: Path) -> dict[str, Any]:
    try:
        document = json.loads(_read(path, _MAX_CYCLE_FILE_BYTES, "cycle file"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError(f"cycle file {path}: not valid JSON") from exc
    if not isinstance(document, dict):
        raise ValueError(f"cycle file {path}: not a signed cycle (not a JSON object)")
    return document


def _json_text(document: dict[str, Any]) -> str:
    """Indented JSON with each character :func:`visible` would escape written as ``\\uXXXX``.

    The values read back unchanged. ``json.dumps`` alone leaves DEL, the C1 controls
    and the bidi overrides raw, and a terminal may act on them.
    """
    text = json.dumps(document, indent=2, ensure_ascii=False)
    return "".join(
        char if char == "\n" or visible(char) == char else json.dumps(char)[1:-1]
        for char in text
    )


def _bundle_files(paths: Sequence[Path]) -> list[Path]:
    """Each path, with a directory replaced by the ``*.zip`` files directly in it.

    What else a directory holds is named on stderr: a bundle saved as ``X.ZIP`` would
    otherwise only show up as "not supplied".
    """
    found: list[Path] = []
    for path in paths:
        if path.is_dir():
            entries = sorted(path.iterdir())
            inside = [p for p in entries if p.suffix == ".zip"]
            others = [p.name + "/" * p.is_dir() for p in entries if p.suffix != ".zip"]
            if others:
                more = len(others) - _MAX_NAMES
                names = ", ".join(others[:_MAX_NAMES]) + (f" and {more} more" if more > 0 else "")
                typer.echo(visible(f"note: not read in {path}: {names}"), err=True)
            if not inside:
                raise ValueError(f"bundle directory {path}: no .zip file in it")
            found += inside
        else:
            found.append(path)
    for path in found:
        if not path.is_file():
            raise ValueError(f"bundle {path}: not a regular file")
    return found


def run_cycle_diff(
    previous: Path,
    current: Path,
    *,
    previous_bundles: Sequence[Path],
    current_bundles: Sequence[Path],
    public_keys: Sequence[Path],
    bundle_keys: Sequence[Path],
    as_json: bool,
    gate: bool,
) -> int:
    """Verify and compare two cycles, print the result and return the exit code.

    0: compared. 1: *gate* and a change or a gap is listed. 2: nothing was compared, or
    *gate* and nothing is listed but something is unknown or not comparable.
    """
    from novafabric.evidence.assessment_cycle import diff_cycles  # noqa: PLC0415

    try:
        cycle_pems = [_key(p, "public key") for p in public_keys]
        bundle_pems = [_key(p, "bundle key") for p in bundle_keys]
        diff = diff_cycles(
            _envelope(previous),
            _bundle_files(previous_bundles),
            _envelope(current),
            _bundle_files(current_bundles),
            trusted_cycle_signers=cycle_pems,
            trusted_bundle_signers=bundle_pems,
        )
    except (OSError, ValueError) as exc:  # AssessmentCycleError is a ValueError
        typer.echo(f"error: cycles not compared: {visible(exc)}", err=True)
        return 2

    if as_json:
        typer.echo(_json_text({**diff.model_dump(mode="json"), "equivalent": diff.equivalent}))
    else:
        typer.echo(diff.render_text(), nl=False)  # names in it are already escaped
    if not gate:
        return 0
    if diff.changes or diff.gaps:
        return 1
    return 2 if diff.uncertainties else 0
