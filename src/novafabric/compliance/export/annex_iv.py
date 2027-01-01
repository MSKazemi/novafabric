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
"""EU AI Act Annex IV technical documentation exporter (cap-002).

The document has 15 elements. They are NovaFabric's own checklist, not a list in
Regulation (EU) 2024/1689: see ``annex_iv_mapping.yaml``.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from novafabric import _bounded_yaml
from novafabric._capsule_fs import (
    CapsuleEntryError,
    is_capsule_regular_file,
    open_capsule_file,
    read_capsule_text,
    sha256_required_capsule_file,
)
from novafabric._capsule_incomplete import record_incomplete_reason
from novafabric.capture.events import approval_stated_by
from novafabric.compliance.capture_coverage import (
    TOOL_PERMISSION_EVENTS_FILE,
    TOOL_PERMISSION_EVENTS_LEGACY_FILE,
)
from novafabric.eval.scores import SCORES_FILENAME, Score
from novafabric.registry.runs_cache import run_id_of

from ._seal_guard import ReportSeal, report_view
from .models import (
    COMPLETENESS_COMPLETE,
    COMPLETENESS_MISSING,
    COMPLETENESS_PARTIAL,
    POPULATION_CAPSULE,
    POPULATION_OPERATOR,
    AnnexIVDocument,
    AnnexIVElement,
)
from .provenance import (
    CAPSULE_REF_FILES,
    EvidenceSource,
    EvidenceSourceRef,
    build_capsule_ref,
    mark,
)

logger = logging.getLogger(__name__)

_MAPPING_PATH = Path(__file__).parent / "annex_iv_mapping.yaml"

# Annex IV re-performable references anchor on the manifest, so a third party re-hashing
# capsule.yaml reproduces it. A record file an element counts is checked through it only
# when the manifest's evidence_digests lists the file as it is (see :func:`_listed`).
_ANNEX_REF_FILES = ("capsule.yaml",)


def _is_score(line: bytes) -> bool:
    try:
        Score.model_validate_json(line)
    except ValueError:  # pydantic's ValidationError is one
        return False
    return True


def _object_with(*keys: str) -> Callable[[bytes], bool]:
    """A test for a JSON object line that holds a non-empty string under each of *keys*."""

    def check(line: bytes) -> bool:
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            return False
        return isinstance(record, dict) and all(
            isinstance(record.get(key), str) and record[key] for key in keys
        )

    return check


_APPROVALS_FILE = "human_approvals.jsonl"
_is_approval = _object_with("approver_id", "action")


def _is_observed_approval(line: bytes) -> bool:
    return _is_approval(line) and approval_stated_by(json.loads(line)) is None


def _is_stated_approval(line: bytes) -> bool:
    return _is_approval(line) and approval_stated_by(json.loads(line)) is not None


#: The capsule files an element may count, each with what makes a line a record.
_RECORD_CHECKS: dict[str, Callable[[bytes], bool]] = {
    SCORES_FILENAME: _is_score,
    _APPROVALS_FILE: _is_observed_approval,
    TOOL_PERMISSION_EVENTS_FILE: _object_with("decision"),
    TOOL_PERMISSION_EVENTS_LEGACY_FILE: _object_with("decision"),
}
#: For a caller that holds the files to a read limit before the export.
RECORD_FILES: tuple[str, ...] = tuple(_RECORD_CHECKS)


def _count_records(
    capsule_dir: Path, name: str, check: Callable[[bytes], bool] | None = None
) -> int:
    """How many records capsule file *name* holds; 0 when it is absent or cannot be read."""
    check = check or _RECORD_CHECKS[name]
    try:
        with open_capsule_file(capsule_dir, name, operation="compliance export") as handle:
            return sum(1 for line in handle if check(line))
    except (CapsuleEntryError, OSError, ValueError):
        return 0


def _unreadable(capsule_dir: Path, name: str) -> bool:
    """Whether capsule file *name* is there but cannot be read."""
    try:
        with open_capsule_file(capsule_dir, name, operation="compliance export"):
            return False
    except FileNotFoundError:
        return False
    except (CapsuleEntryError, OSError, ValueError):
        return True


def _listed(manifest: dict[str, Any], capsule_dir: Path, name: str) -> bool:
    """Whether the manifest's ``evidence_digests`` lists *name* with the bytes it has now."""
    entries = manifest.get("evidence_digests")
    entry = entries.get(name) if isinstance(entries, dict) else None
    if not isinstance(entry, dict):
        return False
    digest = sha256_required_capsule_file(capsule_dir, name, operation="compliance export")
    return bool(entry.get("sha256") == f"sha256:{digest}")


def _records_note(
    records: dict[str, int],
    completeness: str,
    unbound: bool,
    stated: int = 0,
    unread: tuple[str, ...] = (),
) -> str:
    """What the content of an element that counts record files says about them.

    *stated* approval records are named apart: they are in no count.
    """
    apart = (
        f" {_APPROVALS_FILE} also holds {stated} approval record(s) stated by the sender, "
        "not observed by NovaFabric; they are not counted."
        if stated
        else ""
    )
    if unread:
        apart += f" Not read, so not counted: {', '.join(unread)}."
    if not records:
        if unread or completeness != COMPLETENESS_MISSING:
            return apart
        kind = "observed" if stated else "such"
        return f" No {kind} record is in the capsule.{apart}"
    found = ", ".join(f"{name} ({count})" for name, count in records.items())
    note = f" Records in the capsule: {found}."
    if unbound:
        note += " The capsule manifest does not list them as they are now."
    return note + apart


def _capsule_ref(capsule_dir: Path, verified_at: str) -> EvidenceSourceRef | None:
    return build_capsule_ref(capsule_dir, verified_at, files=_ANNEX_REF_FILES)


def _mark_element(
    *,
    method: str,
    completeness: str,
    operator_overridden: bool,
    capsule_ref: EvidenceSourceRef | None,
    unbound: bool = False,
) -> tuple[EvidenceSource, EvidenceSourceRef | None]:
    """Map a checklist element's origin to an ADR-0197 provenance marker.

    * operator override or ``operator_declared`` → ``operator_asserted`` — the
      operator supplied the text; NovaFabric did not derive it;
    * ``capsule_derived`` and present, with a re-performable ref → the value was
      resolved and re-templated from the capsule manifest (``capsule_verified``,
      I-3). The ref lets a third party re-perform the derivation; the caller
      demotes this to ``unverifiable`` when the seal is broken (A52);
    * ``capsule_derived`` resting only on record files the manifest does not list
      (*unbound*) → ``unverifiable``: the reference does not reach them;
    * ``capsule_derived`` but ``missing`` → ``unverifiable`` (I-2: the value was
      expected from the capsule and could not be resolved);
    * anything else (e.g. ``not_applicable``) → ``operator_asserted``.
    """
    if operator_overridden or method == POPULATION_OPERATOR:
        return mark(EvidenceSource.operator_asserted)
    if method == POPULATION_CAPSULE:
        if completeness == COMPLETENESS_MISSING or capsule_ref is None or unbound:
            return mark(EvidenceSource.unverifiable)
        return mark(EvidenceSource.capsule_verified, ref=capsule_ref)
    return mark(EvidenceSource.operator_asserted)


def _load_mapping() -> list[dict[str, Any]]:
    with open(_MAPPING_PATH) as f:
        data = _bounded_yaml.safe_load(f)
    result: list[dict[str, Any]] = data["elements"]
    return result


def _resolve(obj: Any, path: str) -> Any:
    """Walk dot-notation *path* into *obj*; return ``None`` if not found."""
    parts = re.split(r"\.", path)
    cur = obj
    for part in parts:
        if cur is None:
            return None
        if isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return None
    return cur


_PLACEHOLDER = re.compile(r"\{([^}]+)\}")


def _populate_template(template: str, manifest: dict[str, Any]) -> str:
    """Replace ``{key}`` placeholders in *template* with values from *manifest*."""
    def replacer(m: re.Match[str]) -> str:
        key = m.group(1)
        val = _resolve(manifest, key)
        return str(val) if val is not None else f"<{key}:not_available>"

    return _PLACEHOLDER.sub(replacer, template)


def _is_file_ref(path: str) -> bool:
    """A manifest key such as ``environment_ref`` that names a capsule file."""
    return path.rsplit(".", 1)[-1].endswith("_ref")


def _present(manifest: dict[str, Any], path: str, capsule_dir: Path | None) -> bool:
    """Whether *path* holds evidence, not merely a key.

    An empty string, list or mapping holds nothing (a failed host probe writes
    ``host: {}``), and a ``*_count`` of zero records nothing. With *capsule_dir*,
    a ``*_ref`` path must also name a regular file inside the capsule that is not
    empty: capture writes ``environment_ref: env.lock`` and the other refs whether
    or not there was anything to write, so the key alone does not show the
    evidence exists. Any other ``0`` or ``False`` is a value.
    """
    val = _resolve(manifest, path)
    if val is None or (isinstance(val, (str, list, dict)) and not val):
        return False
    if val == 0 and path.endswith("_count"):
        return False
    if capsule_dir is not None and _is_file_ref(path):
        return (
            isinstance(val, str)
            and is_capsule_regular_file(capsule_dir, val)
            and (capsule_dir / val).lstat().st_size > 0
        )
    return True


def _assess_completeness(
    manifest: dict[str, Any],
    required_paths: list[str],
    optional_paths: list[str],
    population_method: str,
    *,
    capsule_dir: Path | None = None,
    capsule_can_complete: bool = True,
) -> str:
    """Determine completeness status for an element.

    A path counts only when :func:`_present` finds evidence there; with
    *capsule_dir*, a ``*_ref`` path counts only when its file is in the capsule.
    No evidence is ``missing``. With *capsule_can_complete* false, the capsule
    fields answer only part of the element, so evidence is never more than
    ``partial``.
    """
    if population_method == POPULATION_OPERATOR:
        return COMPLETENESS_MISSING  # must be supplied by operator

    present_required = [p for p in required_paths if _present(manifest, p, capsule_dir)]
    present_optional = [p for p in optional_paths if _present(manifest, p, capsule_dir)]
    if not present_required and not present_optional:
        return COMPLETENESS_MISSING

    # Without required fields, any optional field carries the element.
    if capsule_can_complete and len(present_required) == len(required_paths):
        return COMPLETENESS_COMPLETE
    return COMPLETENESS_PARTIAL


class AnnexIVExporter:
    """Builds an :class:`AnnexIVDocument` from a capsule store.

    Reads the capsule manifest and associated JSONL files to populate
    the 15 elements of NovaFabric's checklist for EU AI Act Annex IV.

    Elements marked ``operator_declared`` are populated with a template
    instructing the operator to fill in the missing information.
    """

    def __init__(self, mapping_path: Path | None = None) -> None:
        self._mapping: list[dict[str, Any]] = _load_mapping()
        if mapping_path is not None:
            with open(mapping_path) as f:
                self._mapping = _bounded_yaml.safe_load(f)["elements"]

    def build_annex_iv_document(
        self,
        deployment_id: str,
        capsule_dir: Path,
        operator_overrides: dict[int, str] | None = None,
    ) -> AnnexIVDocument:
        """Build and return an :class:`AnnexIVDocument`.

        Args:
            deployment_id: Operator-assigned deployment identifier.
            capsule_dir: Path to the run capsule directory.
            operator_overrides: Optional mapping of element_id -> content string
                                 for operator-declared elements.

        Returns:
            A complete :class:`AnnexIVDocument` with all 15 elements. A capsule
            whose seal is broken or does not cover it still yields one, with
            ``seal_status`` set and nothing ``capsule_verified`` on a broken seal.

        Raises:
            CapsuleRequiredFileError: a record stream is present but unusable (no
                permission, a link, FIFO or directory), as in the Article 12 and
                NIS2 reports.
        """
        with report_view(capsule_dir) as (view, seal):
            return self._build(deployment_id, view, operator_overrides, seal)

    def _build(
        self,
        deployment_id: str,
        capsule_dir: Path,
        operator_overrides: dict[int, str] | None,
        seal: ReportSeal,
    ) -> AnnexIVDocument:
        manifest = self._load_manifest(capsule_dir)
        if "run_id" in manifest:  # the templates and references quote it
            manifest = {**manifest, "run_id": run_id_of(manifest, capsule_dir.name)}
        overrides = operator_overrides or {}
        elements: list[AnnexIVElement] = []
        generated_at = datetime.now(timezone.utc).isoformat()
        capsule_ref = _capsule_ref(capsule_dir, generated_at)
        # The reference digests the manifest only. The streams are read all the same,
        # so that a file the Article 12 report refuses is refused here too.
        for name in CAPSULE_REF_FILES:
            sha256_required_capsule_file(capsule_dir, name, operation="compliance export")
        incomplete = record_incomplete_reason(capsule_dir)
        counts = {name: _count_records(capsule_dir, name) for name in RECORD_FILES}
        stated = _count_records(capsule_dir, _APPROVALS_FILE, _is_stated_approval)
        unreadable = {name for name in RECORD_FILES if _unreadable(capsule_dir, name)}

        for spec in self._mapping:
            elem_id = spec["element_id"]
            method = spec.get("population_method", POPULATION_CAPSULE)
            required = spec.get("required_field_paths", [])
            optional = spec.get("optional_field_paths", [])
            template = spec.get("description_template", "")

            completeness = _assess_completeness(
                manifest,
                required,
                optional,
                method,
                capsule_dir=capsule_dir,
                capsule_can_complete=spec.get("capsule_can_complete", True),
            )
            record_files = spec.get("record_files", [])
            records = {name: counts[name] for name in record_files if counts[name]}
            unbound = False
            if records and method == POPULATION_CAPSULE and completeness == COMPLETENESS_MISSING:
                completeness = COMPLETENESS_PARTIAL  # never more: a record is not the element
                # One listed file does not vouch for another.
                unbound = not all(_listed(manifest, capsule_dir, name) for name in records)
            operator_overridden = elem_id in overrides

            if operator_overridden:
                content = overrides[elem_id]
                completeness = COMPLETENESS_COMPLETE
            else:
                # The label stays the operator's, but what the text quotes from the
                # capsule is not stated over a seal that fails.
                if seal.broken and method != POPULATION_CAPSULE:
                    content = _PLACEHOLDER.sub(r"<\1:unverifiable>", template)
                else:
                    content = _populate_template(template, manifest) if template else ""
                if record_files:
                    apart = stated if _APPROVALS_FILE in record_files else 0
                    content = content.rstrip() + _records_note(
                        records,
                        completeness,
                        unbound,
                        apart,
                        tuple(name for name in record_files if name in unreadable),
                    )
                if method == POPULATION_OPERATOR:
                    content = f"[OPERATOR REQUIRED] {spec['element_title']}: {content}"
                elif incomplete and method == POPULATION_CAPSULE:
                    if completeness == COMPLETENESS_COMPLETE:
                        completeness = COMPLETENESS_PARTIAL
                    content = f"{content} [{incomplete}]"

            # Gather evidence refs (capsule IDs, eval refs etc.)
            evidence_refs = self._gather_evidence_refs(manifest, spec, capsule_dir)
            evidence_refs += [f"file:{name}" for name in records]

            source, ref = _mark_element(
                method=method,
                completeness=completeness,
                operator_overridden=operator_overridden,
                capsule_ref=capsule_ref,
                unbound=unbound,
            )
            if seal.broken and source is EvidenceSource.capsule_verified:
                source, ref = mark(EvidenceSource.unverifiable)

            elements.append(
                AnnexIVElement(
                    element_id=elem_id,
                    element_title=spec["element_title"],
                    content=content,
                    evidence_refs=evidence_refs,
                    population_method=method,
                    completeness_flag=completeness,
                    evidence_source=source,
                    evidence_ref=ref,
                )
            )

        return AnnexIVDocument(
            seal_status=seal.status,
            seal_reason=seal.reason,
            deployment_id=deployment_id,
            generated_at=generated_at,
            elements=elements,
        )

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _load_manifest(self, capsule_dir: Path) -> dict[str, Any]:
        manifest_path = capsule_dir / "capsule.yaml"
        if not manifest_path.exists():
            raise FileNotFoundError(
                f"capsule.yaml not found in {capsule_dir}. "
                "Ensure the capsule directory is valid."
            )
        # Never through a link or into a FIFO: a refused manifest is a named error.
        data = _bounded_yaml.safe_load(
            read_capsule_text(capsule_dir, "capsule.yaml", operation="compliance export")
        )
        if not isinstance(data, dict):
            raise ValueError(
                f"capsule.yaml in {capsule_dir} did not parse as a dict"
            )
        return data

    def _gather_evidence_refs(
        self, manifest: dict[str, Any], spec: dict[str, Any], capsule_dir: Path
    ) -> list[str]:
        """Collect references to evidence artefacts for the element.

        A ``file:`` ref is listed only when the file is in the capsule.
        """
        refs: list[str] = []
        run_id = manifest.get("run_id")
        if run_id:
            refs.append(f"capsule:{run_id}")

        all_paths = spec.get("required_field_paths", []) + spec.get("optional_field_paths", [])
        for path in all_paths:
            val = _resolve(manifest, path)
            if (
                val
                and isinstance(val, str)
                and ("ref" in path or "_ref" in path)
                and is_capsule_regular_file(capsule_dir, val)
            ):
                refs.append(f"file:{val}")
        return refs
