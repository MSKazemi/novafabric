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
"""C2PA Content Credentials manifest exporter (ADR-0074).

Produces a C2PA v2.3-compatible provenance manifest as a JSON document
from a NovaFabric Run Capsule.  It records a machine-readable
AI-generated-content disclosure that can support EU AI Act Art.50 work; the
manifest is unsigned and separate from the output, so it does not by itself
meet Art.50.

The manifest is structurally valid for TSP signing (``nova export-c2pa --sign``
is deferred to the TSP-enrollment phase).  No runtime dependencies beyond
stdlib are introduced.

Spec reference:
  https://c2pa.org/specifications/specifications/2.3/specs/C2PA_Specification.html
"""

from __future__ import annotations

import errno
import json
import os
import stat
import uuid
from datetime import date, datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from novafabric import _bounded_yaml
from novafabric._capsule_fs import (
    CapsuleLinkError,
    CapsuleSpecialFileError,
    read_required_capsule_member,
    replace_capsule_file,
)
from novafabric._lines import split_lines
from novafabric.capsule._manifest_write import (
    SealedCapsuleError,
    sealed_capsule_protecting,
)
from novafabric.compliance.export._seal_guard import sealed_export
from novafabric.registry.runs_cache import run_id_of

_CLAIM_GENERATOR = "NovaFabric"


def _claim_generator_version() -> str:
    """The installed NovaFabric version: the generator is whoever builds the manifest (L6)."""
    from novafabric import __version__  # noqa: PLC0415

    return __version__


def _load_capsule_manifest(capsule_dir: Path) -> dict[str, Any]:
    # Present but unusable (a link, FIFO, directory): CapsuleRequiredFileError.
    text = read_required_capsule_member(capsule_dir / "capsule.yaml", operation="C2PA export")
    if text is None:
        raise FileNotFoundError(
            f"capsule.yaml not found in {capsule_dir}. Is this a valid capsule directory?"
        )
    try:
        data = _bounded_yaml.safe_load(text)
    except yaml.YAMLError as exc:
        # yaml.YAMLError is not a ValueError: it escaped the documented contract
        # (and `nova export-c2pa`'s handler) as a traceback.
        problem = getattr(exc, "problem", None) or type(exc).__name__
        raise ValueError(f"capsule.yaml in {capsule_dir} is not valid YAML: {problem}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"capsule.yaml in {capsule_dir} did not parse as a dict")
    return data


def _json_value(value: Any) -> Any:
    """*value* as a JSON value: YAML timestamps become ISO 8601 strings.

    ``yaml.safe_load`` turns an unquoted ``created_at: 2024-01-01T00:00:00Z`` into a
    ``datetime``, which ``json.dumps`` cannot write; anything else that is not a
    JSON scalar is written as its string form.
    """
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _first_text(call: dict[str, Any], *keys: str) -> str | None:
    """The first of *keys* in *call* whose value is a non-empty string."""
    for key in keys:
        value = call.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _extract_model_identity(capsule_dir: Path) -> tuple[str, str]:
    """Return (model_name, provider) from the first model-calls.jsonl record.

    Reads OTel GenAI semconv keys (``gen_ai.request.model`` /
    ``gen_ai.response.model`` / ``gen_ai.system``) written by the wire-level
    hooks, falling back to legacy ``model`` / ``provider`` keys for capsules
    produced by older versions. Returns ``("unknown", "unknown")`` when no
    model call is present.
    """
    model_name = "unknown"
    provider = "unknown"
    # Present but unusable (a link, FIFO, directory): CapsuleRequiredFileError,
    # never a C2PA claim that names an "unknown" model.
    capsule_text = read_required_capsule_member(
        capsule_dir / "model-calls.jsonl", operation="C2PA export"
    )
    if capsule_text is None:
        return model_name, provider
    for raw in split_lines(capsule_text):
        raw = raw.strip()
        if not raw:
            continue
        try:
            call = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(call, dict):
            continue  # a JSON array or scalar is not a model-call record
        model_name = (
            _first_text(call, "gen_ai.request.model", "gen_ai.response.model", "model")
            or model_name
        )
        provider = _first_text(call, "gen_ai.system", "provider") or provider
        break
    return model_name, provider


class C2PAManifestExporter:
    """Builds a C2PA v2.3-compatible provenance manifest from a Run Capsule.

    The resulting document is a valid C2PA claim structure ready for optional
    TSP signing.  The ``c2pa.ai.generated`` assertion (value: ``true``) is the
    Art.50(1) machine-readable disclosure field.
    """

    def __init__(self, include_training_mining: bool = False) -> None:
        """Construct the exporter.

        Args:
            include_training_mining: When ``True``, adds a
                ``c2pa.training-mining`` assertion with ``use: notAllowed``.
                Opt-in to avoid inadvertent data-use-permission signals.
        """
        self._include_training_mining = include_training_mining

    @sealed_export()
    def build_manifest(self, capsule_dir: Path) -> dict[str, Any]:
        """Build a C2PA manifest document from the capsule at *capsule_dir*.

        Args:
            capsule_dir: Path to the capsule directory containing
                ``capsule.yaml``.

        Returns:
            A ``dict`` structured as a C2PA v2.3 manifest store.  Write it
            as JSON with ``json.dumps(doc, indent=2)``.

        Raises:
            FileNotFoundError: If *capsule_dir* or ``capsule.yaml`` is missing.
            ValueError: If ``capsule.yaml`` cannot be parsed.
        """
        if not capsule_dir.exists():
            raise FileNotFoundError(f"Capsule directory not found: {capsule_dir}")

        meta = _load_capsule_manifest(capsule_dir)

        run_id = run_id_of(meta, capsule_dir.name)
        # ``command`` is an argv array (run-capsule schema); anything else is not
        # indexed (a string gave its first character, a mapping a KeyError).
        command = meta.get("command")
        title = (
            _json_value(command[0])
            if isinstance(command, list) and command
            else run_id
        )

        # Model identity from the recorded model calls (OTel semconv keys, with
        # legacy fallback). This is the "synthetic content" producer.
        model_name, model_provider = _extract_model_identity(capsule_dir)

        manifest_id = f"urn:uuid:{uuid.uuid4()}"
        instance_id = f"xmp:iid:{uuid.uuid4()}"
        now_iso = datetime.now(tz=timezone.utc).isoformat()

        assertions: list[dict[str, Any]] = [
            {
                "label": "c2pa.ai.generated",
                "data": {"value": True},
            },
            {
                "label": "c2pa.metadata",
                "data": {
                    "dc:title": title,
                    "dc:format": "application/json",
                    "xmp:CreateDate": now_iso,
                },
            },
            {
                "label": "novafabric.run",
                "data": {
                    "run_id": run_id,
                    "model": model_name,
                    "provider": model_provider,
                    "created_at": _json_value(meta.get("created_at", now_iso)),
                    "status": _json_value(meta.get("status", "unknown")),
                    "novafabric_version": _json_value(
                        meta.get("novafabric_version", "unknown")
                    ),
                },
            },
        ]

        # Check for NovaSeal signature reference
        seal_dir = capsule_dir / ".seal"
        if seal_dir.is_dir() and any(seal_dir.iterdir()):
            assertions.append({
                "label": "c2pa.digital-source-type",
                "data": {
                    "value": "trainedAlgorithmicMedia",
                    "novaseal_ref": str(seal_dir.relative_to(capsule_dir)),
                },
            })

        if self._include_training_mining:
            assertions.append({
                "label": "c2pa.training-mining",
                "data": {"use": "notAllowed"},
            })

        generator_version = _claim_generator_version()
        manifest_entry: dict[str, Any] = {
            "claim_generator": f"{_CLAIM_GENERATOR}/{generator_version}",
            "claim_generator_info": [
                {
                    "name": _CLAIM_GENERATOR,
                    "version": generator_version,
                }
            ],
            "title": title,
            "format": "application/json",
            "instance_id": instance_id,
            "assertions": assertions,
        }

        return {
            "manifests": {manifest_id: manifest_entry},
            "active_manifest": manifest_id,
        }

    def export(self, capsule_dir: Path, output_path: Path) -> Path:
        """Write the C2PA manifest JSON to *output_path*, never through a link.

        The default output (``nova export-c2pa``) is ``<capsule>/c2pa-manifest.json``,
        inside a directory whoever wrote the capsule controls. An *output_path*
        inside the capsule is therefore written with
        :func:`~novafabric._capsule_fs.replace_capsule_file`: an ``O_NOFOLLOW``
        walk (a linked directory on the way is refused) and an atomic rename, so a
        symlink or hard link planted at the name is replaced, never written
        through. An *output_path* outside the capsule is the caller's own choice of
        file and is written in place, but never through a symlink (as the AI-BOM
        export) and never into a FIFO or device.

        Returns:
            *output_path* (the written file).

        Raises:
            CapsuleLinkError: a link at *output_path* or on its path in the capsule.
            CapsuleSpecialFileError: *output_path* is a FIFO, socket or device.
            SealedCapsuleError: *output_path* is a file a capsule's seal covers
                (the marker of ``nova capture --mark-provenance``, the manifest,
                the seal itself); nothing is written.
        """
        protected = sealed_capsule_protecting(output_path)
        if protected is not None:
            raise SealedCapsuleError(
                f"capsule {protected} is sealed and the seal covers {output_path.name}; "
                "writing it would break the seal. Nothing was written. Write the export "
                "outside the capsule with --output."
            )
        from novafabric.capsule._manifest_write import (  # noqa: PLC0415
            capsule_containing,
            say_uncovered,
        )
        from novafabric.capsule._relist import listed_digests  # noqa: PLC0415

        holder = capsule_containing(output_path.parent)
        if holder is not None:
            rel = Path(os.path.realpath(output_path.parent)) / output_path.name
            if rel.relative_to(holder).as_posix() in listed_digests(holder):
                raise ListedEvidenceError(
                    f"capsule.yaml of {holder} lists {output_path.name} in evidence_digests "
                    "(`nova capture --mark-provenance` writes it): an export does not replace "
                    "evidence. Nothing was written. Write the export outside the capsule "
                    "with --output."
                )
        say_uncovered(output_path)
        doc = self.build_manifest(capsule_dir)
        data = json.dumps(doc, indent=2).encode("utf-8")
        inside = _capsule_relative(capsule_dir, output_path)
        if inside is not None:
            replace_capsule_file(inside[0], inside[1], data, operation=_EXPORT_OPERATION)
        else:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            _write_outside_capsule(output_path, data)
        return output_path


class ListedEvidenceError(ValueError):
    """The export's file is one the capsule's ``evidence_digests`` lists."""


#: The ``operation`` named in a ``_capsule_fs`` refusal.
_EXPORT_OPERATION = "nova export-c2pa"


def _capsule_relative(capsule_dir: Path, output_path: Path) -> tuple[Path, PurePosixPath] | None:
    """``(capsule root, relative path)`` when *output_path* is inside the capsule.

    Lexically first (``<capsule>/x.json``, the default), then by the resolved
    parent directory, so another name for the same capsule (``runs/latest/...``)
    is recognised too.
    """
    cap = os.path.abspath(capsule_dir)
    out = os.path.abspath(output_path)
    if out.startswith(cap.rstrip(os.sep) + os.sep):
        return Path(cap), PurePosixPath(Path(os.path.relpath(out, cap)).as_posix())
    try:
        cap_real = Path(cap).resolve(strict=True)
        parent_real = Path(out).parent.resolve()
    except OSError:
        return None
    if parent_real == cap_real or cap_real in parent_real.parents:
        rel = (parent_real / Path(out).name).relative_to(cap_real)
        return cap_real, PurePosixPath(rel.as_posix())
    return None


def _write_outside_capsule(path: Path, data: bytes) -> None:
    """Write *data* to the caller-named *path*: never through a symlink, never a FIFO."""
    flags = (
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    )
    try:
        fd = os.open(path, flags, 0o666)
    except OSError as exc:
        if path.is_symlink():
            raise CapsuleLinkError(
                f"{path} is a symlink; a C2PA manifest is never written through one",
                links=(path.name,),
            ) from exc
        if exc.errno == errno.ENXIO:
            raise CapsuleSpecialFileError(f"{path} is not a regular file") from exc
        raise
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise CapsuleSpecialFileError(f"{path} is not a regular file")
    os.set_blocking(fd, True)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)


def export_c2pa(
    capsule_dir: Path,
    output_path: Path,
    *,
    include_training_mining: bool = False,
) -> Path:
    """Convenience wrapper — export C2PA manifest from *capsule_dir* to *output_path*.

    Args:
        capsule_dir: Path to the capsule directory.
        output_path: Destination ``.json`` file.
        include_training_mining: Include ``c2pa.training-mining: notAllowed``
            assertion (opt-in).

    Returns:
        *output_path* (the written file).
    """
    exporter = C2PAManifestExporter(include_training_mining=include_training_mining)
    return exporter.export(capsule_dir, output_path)
