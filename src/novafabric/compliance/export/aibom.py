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
"""AI Bill of Materials (AI-SBOM) exporter using CycloneDX 1.7 ML-BOM format (cap-008).

Generates a CycloneDX 1.7 JSON document (ECMA-424 2nd Edition, October 2025) from
capsule metadata, describing the AI system components: models, datasets, training
parameters, and evaluation results.

CycloneDX 1.7 additions over 1.6:
  - ``metadata.tools`` is now an object ``{components: [...]}`` (was an array in ≤1.4)
  - ``metadata.lifecycles`` documents the BOM phase (``post-build`` for completed runs)
  - ``modelCard.considerations.technicalLimitations`` documents known model restrictions
    (relevant for CRA Art.9)
  - ``components`` can include ``type: "data"`` entries for the datasets the run recorded
    (``assets.jsonl``, ``lineage.jsonl``) and for a manifest's ``lineage_datasets``

No CycloneDX SDK dependency — the format is plain JSON per the ECMA-424 2nd Edition spec.
"""

from __future__ import annotations

import json
import os
import re
import reprlib
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from pydantic import BaseModel, Field

from novafabric._capsule_fs import (
    CapsuleLinkError,
    capsule_root_is_pinned,
    open_capsule_file_for_write,
    read_capsule_member_or_none,
    read_required_capsule_member,
)
from novafabric._lines import parse_jsonl_text
from novafabric._safe_path import publish_bytes
from novafabric._skipped_lines import count_skipped_lines
from novafabric.capture.record_roles import logical_model_calls
from novafabric.compliance.export._aibom_datasets import (
    BY_MASK,
    BY_PII,
    PII_MARKER,
    TYPE_NOT_RECORDED,
    RecordedDataset,
    publishable,
    recorded_datasets,
    withheld_by,
)
from novafabric.compliance.export._seal_guard import sealed_export
from novafabric.cost.pricing_catalog import measured_tokens, tokens_incomplete

# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

# TLP 2.0 distribution markers (NF-056 R5).
TLP_MARKERS = frozenset(
    {"TLP:CLEAR", "TLP:GREEN", "TLP:AMBER", "TLP:AMBER+STRICT", "TLP:RED"}
)

_SHA256_HEX = re.compile(r"[0-9a-fA-F]{64}")


class AIBOMComponent(BaseModel):
    """A CycloneDX 1.7 component entry for an AI system element."""
    bom_ref: str = Field(default_factory=lambda: str(uuid.uuid4()))
    type: str = "machine-learning-model"
    name: str
    version: str = ""
    description: str = ""
    licenses: list[dict[str, str]] = Field(default_factory=list)
    properties: list[dict[str, str]] = Field(default_factory=list)
    # ML-specific extension
    model_card: dict[str, Any] | None = None
    # CycloneDX 1.7 / NF-056 additive fields (emitted only when populated).
    hashes: list[dict[str, str]] = Field(default_factory=list)
    external_references: list[dict[str, Any]] = Field(default_factory=list)


class AIBOMDocument(BaseModel):
    """CycloneDX 1.7 ML-BOM document (ECMA-424 2nd Edition)."""
    bom_format: str = "CycloneDX"
    spec_version: str = "1.7"
    serial_number: str = Field(default_factory=lambda: f"urn:uuid:{uuid.uuid4()}")
    version: int = 1
    metadata: dict[str, Any] = Field(default_factory=dict)
    components: list[AIBOMComponent] = Field(default_factory=list)
    # Derived
    capsule_id: str = ""
    run_id: str = ""
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    #: Per capsule file, the lines and records that could not be read into the BOM.
    left_out: dict[str, int] = Field(default_factory=dict)
    #: Datasets, and other components, not listed to keep the file within
    #: :data:`MAX_AIBOM_BYTES`.
    datasets_left_out: int = 0
    components_left_out: int = 0


def _sha256_hashes(digest: Any) -> list[dict[str, str]]:
    """``hashes[]`` for *digest*, or nothing when it is not a SHA-256.

    The 1.7 schema rejects any other ``content``, and labelling one SHA-256 would be false.
    """
    value = str(digest or "").removeprefix("sha256:")
    if not _SHA256_HEX.fullmatch(value):
        return []
    return [{"alg": "SHA-256", "content": value.lower()}]


def _publishable_tree(value: Any) -> Any:
    """*value* with every string in it passed through :func:`publishable`."""
    if isinstance(value, str):
        return publishable(value)
    if isinstance(value, dict):
        return {key: _publishable_tree(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_publishable_tree(item) for item in value]
    return value


def _finished(component: AIBOMComponent) -> AIBOMComponent:
    """*component* as it is written: publishable, and its version within the schema."""
    done = AIBOMComponent(**_publishable_tree(component.model_dump()))
    if len(done.version) > _MAX_VERSION_CHARS:
        done.properties.append(
            {"name": "nova:version_cut", "value": f"{len(done.version)} characters recorded"}
        )
        done.version = done.version[: _MAX_VERSION_CHARS - len(_CUT_MARK)] + _CUT_MARK
    return done


def _as_strings(value: Any) -> list[str]:
    """A manifest note as a list: a bare string is one entry, not one per character."""
    if not value:
        return []
    return [str(item) for item in value] if isinstance(value, list) else [str(value)]


# ---------------------------------------------------------------------------
# Exporter
# ---------------------------------------------------------------------------

#: The call streams of a capsule; the dataset files are read by ``recorded_datasets``.
_CALL_STREAMS = ("model-calls.jsonl", "tool-calls.jsonl")

#: The name of a model component that stands for no recorded model name.
_UNNAMED_MODEL = "unknown-model"
#: Manifest keys that say something of a model without naming it.
_MANIFEST_MODEL_KEYS = ("model_version", "provider", "input_tokens", "output_tokens")

#: The largest ``aibom.json`` the dashboard reads; no larger one is built.
MAX_AIBOM_BYTES = 16 * 1024 * 1024
#: Room kept for the properties added once the components are known.
_NOTES_BYTES = 2048
#: ``maxLength`` of a component ``version`` in the CycloneDX 1.7 schema.
_MAX_VERSION_CHARS = 1024
_CUT_MARK = "...[cut]"


#: A validation error repeats this much of a value of the document.
_SHOWN_CHARS = 200
#: Validation errors given; the further ones are only counted.
_SHOWN_ERRORS = 100

_REPR = reprlib.Repr()
_REPR.maxstring = _REPR.maxother = _SHOWN_CHARS


class _Errors(list[str]):
    """The first errors found in a document, and how many more it has.

    Bounded as they are found: a small document can have one for each of its bytes.
    """

    dropped = 0

    def append(self, message: str) -> None:
        if len(self) < _SHOWN_ERRORS:
            super().append(message)
        else:
            self.dropped += 1

    def extend(self, messages: Iterable[str]) -> None:
        for message in messages:
            self.append(message)

    def shown(self) -> list[str]:
        more = [f"{self.dropped} more error(s) are not shown"] if self.dropped else []
        return [*self, *more]


def _no_check() -> None:
    return None


def _objects(
    value: Any, where: str, errors: list[str], check: Callable[[], None]
) -> list[dict[str, Any]]:
    """The objects in the list *value*; anything of another type is added to *errors*."""
    if not isinstance(value, list):
        errors.append(f"{where} must be a list")
        return []
    found = []
    for i, v in enumerate(value):
        check()
        if isinstance(v, dict):
            found.append(v)
        else:
            errors.append(f"{where}[{i}] must be an object")
    return found


class AIBOMExporter:
    """Generates a CycloneDX 1.7 AI-SBOM (ML-BOM) from a capsule directory.

    Reads ``capsule.yaml`` to extract model names, provider, and configuration.
    Reads eval results if present to populate performance metrics.
    No external SDK required — output is plain CycloneDX 1.7 JSON.
    """

    @sealed_export()
    def build_aibom(
        self,
        capsule_dir: Path,
        *,
        citations: bool = False,
        tlp: str | None = None,
        model_card_ref: str | None = None,
        include_datasets: bool = True,
    ) -> AIBOMDocument:
        """Build a CycloneDX ML-BOM from *capsule_dir*.

        Args:
            capsule_dir: Path to an unpacked capsule directory.
            citations: NF-056 R4 — bind each model/dataset component to the source
                capsule/evidence digest (and an ADR-0097 inclusion proof when present)
                as an ``evidence`` external reference.
            tlp: NF-056 R5 — a TLP 2.0 distribution marker recorded in
                ``metadata.properties`` (``novafabric:tlp``). Must be one of
                :data:`TLP_MARKERS`.
            model_card_ref: NF-056 R6 — ``auto`` (registry URI derived from the model
                id) or an explicit path/URI; adds a ``model-card`` external reference to
                every ``machine-learning-model`` component. ``None`` = omit.
            include_datasets: emit ``type: "data"`` components for the datasets the run
                recorded in ``assets.jsonl`` and ``lineage.jsonl``, and for a manifest's
                ``lineage_datasets`` (default on). ``--no-include-datasets`` suppresses
                them, and the two files are then not read.

        Returns:
            A populated :class:`AIBOMDocument`.

        ``citations``, ``tlp`` and ``model_card_ref`` add to the output only when given.
        """
        if tlp is not None and tlp not in TLP_MARKERS:
            raise ValueError(
                f"invalid TLP marker {tlp!r}; expected one of {sorted(TLP_MARKERS)}"
            )

        manifest = self._load_manifest(capsule_dir)
        from novafabric.registry.runs_cache import run_id_of  # noqa: PLC0415

        run_id = run_id_of(manifest, capsule_dir.name, absent="unknown")

        capsule_digest = self._capsule_digest(capsule_dir) if citations else None
        inclusion_proof = self._inclusion_proof(manifest) if citations else None

        components: list[AIBOMComponent] = []

        # Model components.
        #
        # The manifest keys below (``model``, ``provider``, ``model_version``,
        # ``tools``) are NOT written by `nova capture` — a real capsule.yaml has
        # ``model_calls_ref``/``tool_calls_ref`` and counts instead. Reading only the
        # manifest therefore produced a BOM naming ``unknown-model`` with zero tool
        # components for every captured run, while ``model-calls.jsonl`` recorded the
        # actual ``gen_ai.response.model`` of every call. An AI Bill of Materials that
        # does not enumerate the AI it billed is worse than absent, and it passed
        # conformance because CycloneDX only requires that *a* model component exist.
        # The manifest keys are still honoured first, so callers that synthesise a
        # manifest keep their exact previous output.
        card_unread: dict[str, int] = {}
        model_card = self._build_model_card(manifest, capsule_dir, card_unread)
        recorded_model_digest = (
            manifest.get("model_digest")
            or manifest.get("model_sha256")
            or manifest.get("model_hash")
        ) if citations else None
        model_hashes = _sha256_hashes(recorded_model_digest)
        model_evidence = self._evidence_refs(
            capsule_digest, run_id, "outputs/model", inclusion_proof
        )

        model_specs = self._model_specs(manifest, capsule_dir)
        no_model = not model_specs
        explicit_card = model_card_ref if model_card_ref != "auto" else None
        # A model card, a model digest and the like can only be written on a model
        # component. A run without a model call gets one only to carry such data.
        if no_model and (
            model_card
            or recorded_model_digest
            or explicit_card
            or any(manifest.get(key) for key in _MANIFEST_MODEL_KEYS)
        ):
            model_specs = [{
                "name": _UNNAMED_MODEL,
                "version": manifest.get("model_version", ""),
                "provider": manifest.get("provider", ""),
                "call_count": 0,
                "unnamed": True,
                "no_call": True,
            }]
        for spec in model_specs:
            model_props = [
                {"name": "nova:provider", "value": spec["provider"]},
                {"name": "nova:run_id", "value": run_id},
            ]
            unnamed = spec.get("unnamed", False)
            if unnamed:
                model_props.append({"name": "nova:model_name", "value": "not-recorded"})
            if spec.get("no_call"):
                model_props.append({"name": "nova:model_calls", "value": "none"})
                description = (
                    f"Placeholder, not a captured model: run {run_id} records no model "
                    "call; this carries the model data recorded or given for the run"
                )
            elif unnamed:
                description = (
                    f"Placeholder: model calls of NovaFabric run {run_id} "
                    "that record no model name"
                )
            else:
                description = f"AI model captured in NovaFabric run {run_id}"
            for prop_key, manifest_key in (
                ("nova:input_tokens", "input_tokens"),
                ("nova:output_tokens", "output_tokens"),
            ):
                value = spec.get(manifest_key) or manifest.get(manifest_key)
                if value:
                    model_props.append({"name": prop_key, "value": str(value)})
            if spec.get("calls_without_tokens"):
                model_props.append(
                    {
                        "name": "nova:model_calls_without_tokens",
                        "value": str(spec["calls_without_tokens"]),
                    }
                )
            if spec.get("call_count"):
                model_props.append(
                    {"name": "nova:model_call_count", "value": str(spec["call_count"])}
                )
            if recorded_model_digest and not model_hashes:
                model_props.append(
                    {"name": "nova:recorded_model_digest", "value": str(recorded_model_digest)}
                )
            components.append(
                AIBOMComponent(
                    type="machine-learning-model",
                    name=spec["name"],
                    version=spec["version"],
                    description=description,
                    properties=model_props,
                    model_card=model_card,
                    hashes=model_hashes,
                    # A given URI is kept; none is derived from a name never recorded.
                    external_references=(
                        self._model_card_ref(spec["name"], spec["version"], model_card_ref)
                        if model_card_ref and (explicit_card or not unnamed)
                        else []
                    )
                    + model_evidence,
                )
            )

        # Tool components — from the manifest first, then any tool actually invoked.
        seen_tools: set[str] = set()
        listed_tools = manifest.get("tools")
        for tool in listed_tools if isinstance(listed_tools, list) else []:
            if not isinstance(tool, (str, dict)):
                continue
            tool_name = tool if isinstance(tool, str) else str(tool.get("name", "unknown-tool"))
            seen_tools.add(tool_name)
            components.append(
                AIBOMComponent(
                    type="library",
                    name=tool_name,
                    description=f"Tool used in run {run_id}",
                    properties=[{"name": "nova:component_type", "value": "tool"}],
                )
            )
        for spec in self._tool_specs(capsule_dir):
            if spec["name"] in seen_tools:
                continue
            seen_tools.add(spec["name"])
            tool_props = [{"name": "nova:component_type", "value": "tool"}]
            if spec["provider"]:
                tool_props.append({"name": "nova:provider", "value": spec["provider"]})
            if spec["call_count"]:
                tool_props.append(
                    {"name": "nova:tool_call_count", "value": str(spec["call_count"])}
                )
            components.append(
                AIBOMComponent(
                    type="library",
                    name=spec["name"],
                    version=spec["version"],
                    description=f"Tool used in run {run_id}",
                    properties=tool_props,
                )
            )

        left_out = count_skipped_lines(capsule_dir, *_CALL_STREAMS)
        left_out.update(card_unread)
        manifest_datasets: list[Any] = []
        recorded: list[RecordedDataset] = []

        # Dataset components (CycloneDX 1.7 type: "data"): a manifest's
        # ``lineage_datasets``, which capture does not write, then what the run recorded.
        if include_datasets:
            manifest_datasets = list(manifest.get("lineage_datasets", []))
            listed = {
                (str(name), version)
                for name, version in map(self._manifest_dataset_id, manifest_datasets)
            }
            recorded, unread = recorded_datasets(capsule_dir)
            left_out.update(unread)
            # A withheld name may be another dataset than the manifest's, so it stays.
            recorded = [
                d
                for d in recorded
                if d.registry != "local" or d.withheld or (d.name, d.version) not in listed
            ]

        # Components are built one at a time, as the file takes them: each cited one holds
        # its own copy of the inclusion proof.
        manifest_components = (
            self._manifest_dataset_component(
                ds,
                run_id,
                citations=citations,
                capsule_digest=capsule_digest,
                inclusion_proof=inclusion_proof,
            )
            for ds in manifest_datasets
        )
        recorded_components = (
            self._dataset_component(
                dataset,
                run_id,
                citations=citations,
                capsule_digest=capsule_digest,
                inclusion_proof=inclusion_proof,
            )
            for dataset in recorded
        )

        from importlib.metadata import version as _pkg_version

        try:
            _nova_version = _pkg_version("novafabric")
        except Exception:
            _nova_version = "0.0.0"

        # CycloneDX 1.5+ requires metadata.tools as {components:[...]} object.
        metadata: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "tools": {
                "components": [
                    {
                        "type": "application",
                        "author": "NovaFabric",
                        "name": "novafabric",
                        "version": _nova_version,
                    }
                ]
            },
            # CycloneDX 1.7 lifecycles: document the BOM phase.
            "lifecycles": [{"phase": "post-build"}],
            "component": {
                "type": "application",
                "name": capsule_dir.name,
                "description": "AI agent run capsule",
            },
        }

        properties: list[dict[str, str]] = []
        # NF-056 R5: TLP distribution marker in metadata.properties (opt-in).
        if tlp is not None:
            properties.append({"name": "novafabric:tlp", "value": tlp})
        # Said in the file too: a reader of the BOM does not see the command's warnings.
        if no_model:
            properties.append(
                {
                    "name": "nova:models",
                    "value": "none: no model call was read and the manifest names no model",
                }
            )
        if model_card_ref == "auto" and (
            no_model or any(spec.get("unnamed") for spec in model_specs)
        ):
            properties.append(
                {
                    "name": "nova:model_card_ref",
                    "value": "auto: no URI is derived for a model with no recorded name",
                }
            )
        # Otherwise on a model component.
        if not model_specs:
            properties.append({"name": "nova:run_id", "value": publishable(run_id)})
        properties.extend(
            {"name": "nova:records_left_out", "value": f"{name}: {count}"}
            for name, count in left_out.items()
        )
        withheld: Counter[str] = Counter()
        for dataset in recorded:
            withheld.update(dataset.withheld)
        properties.extend(
            {"name": "nova:records_with_withheld_name", "value": f"{name}: {count}"}
            for name, count in sorted(withheld.items())
        )
        # With no model component, the citation of the capsule goes on the run itself.
        if not model_specs and model_evidence:
            metadata["component"]["externalReferences"] = model_evidence
        metadata = _publishable_tree(metadata)
        if properties:
            metadata["properties"] = properties

        document = AIBOMDocument(
            metadata=metadata,
            capsule_id=str(capsule_dir.name),
            run_id=run_id,
            left_out=left_out,
        )
        # No dataset with a citation is smaller than this.
        smallest_dataset = self._written_size(
            _finished(
                AIBOMComponent(
                    type="data",
                    name="",
                    external_references=self._evidence_refs(
                        capsule_digest, run_id, "", inclusion_proof
                    ),
                )
            )
        )
        causes = {by for dataset in recorded for by in dataset.withheld_by}
        causes |= self._fit(
            document,
            components,
            (manifest_components, len(manifest_datasets)),
            (recorded_components, len(recorded)),
            smallest_dataset,
        )
        if PII_MARKER in json.dumps(document.metadata, ensure_ascii=False, default=str):
            causes.add(BY_PII)
        for cause, name, value in (
            (
                BY_PII,
                "nova:pii_withheld",
                f"{PII_MARKER} stands for data kept from this file (--pii-subject);"
                " entries with the same marked name may be different assets",
            ),
            (
                BY_MASK,
                "nova:names_masked",
                "[MASKED...] and [REDACTED...] stand for masked text;"
                " entries with the same masked name may be different assets",
            ),
        ):
            if cause in causes:
                document.metadata.setdefault("properties", []).append(
                    {"name": name, "value": value}
                )
        return document

    def to_payload(self, document: AIBOMDocument) -> dict[str, Any]:
        """Return the CycloneDX 1.7 JSON payload dict for *document*."""
        return {
            "$schema": "https://cyclonedx.org/schema/bom-1.7.schema.json",
            "bomFormat": document.bom_format,
            "specVersion": document.spec_version,
            "serialNumber": document.serial_number,
            "version": document.version,
            "metadata": document.metadata,
            "components": [self._component_to_cdx(c) for c in document.components],
        }

    def export_json(
        self, document: AIBOMDocument, output_path: Path, *, chosen: bool = True
    ) -> Path:
        """Write the CycloneDX ML-BOM to *output_path* as JSON.

        *chosen* is ``False`` for the default ``<capsule>/aibom.json``: a file there
        with a second name is replaced by a new one, not written into.

        Never writes through a symlink at *output_path*: the default target is
        ``<capsule>/aibom.json``, and a link planted there (dangling or not)
        used to redirect the write to wherever it pointed.

        Raises:
            CapsuleLinkError: *output_path* is a symbolic link.
            SealedCapsuleError: a capsule's seal covers *output_path*.
        """
        from novafabric.capsule._manifest_write import check_export_target  # noqa: PLC0415

        check_export_target(output_path)
        # Rendered before anything is opened: a failure here leaves the earlier file.
        data = json.dumps(self.to_payload(document), indent=2, default=str).encode("utf-8")
        if capsule_root_is_pinned(output_path.parent):
            # Written into the pinned directory, or not at all: a name that means
            # another capsule by now gets nothing.
            with open_capsule_file_for_write(
                output_path.parent, output_path.name, mode="w", operation="nova aibom generate"
            ) as out:
                out.write(data)
            return output_path
        linked = CapsuleLinkError(
            f"{output_path} is a symlink; an AI-BOM is never written through one",
            links=(output_path.name,),
        )
        if output_path.is_symlink():
            raise linked
        try:
            publish_bytes(
                output_path, data, chosen=chosen, follow_links=False, new_mode=0o644
            )
        except OSError as exc:
            if output_path.is_symlink():
                raise linked from exc
            raise
        return output_path

    def _written_size(self, component: AIBOMComponent) -> int:
        """The bytes *component* adds to the file :meth:`export_json` writes."""
        text = json.dumps(self._component_to_cdx(component), indent=2, default=str)
        # Two levels deep in the file, and followed by a comma.
        return len(text) + 4 * (text.count("\n") + 1) + 2

    def _fit(
        self,
        document: AIBOMDocument,
        components: list[AIBOMComponent],
        manifest_datasets: tuple[Iterator[AIBOMComponent], int],
        recorded: tuple[Iterator[AIBOMComponent], int],
        smallest_dataset: int,
    ) -> set[str]:
        """Add to *document* what keeps its file within :data:`MAX_AIBOM_BYTES`.

        The datasets come as ``(components, count)``. Each is built, measured and, if it
        does not fit, dropped before the next, and none is built once none can fit. The
        recorded datasets are the first to be left out: none is listed when one of the
        other components does not fit.

        Returns what withheld text of the components listed (:func:`withheld_by`).
        """

        def room_left() -> int:
            text = json.dumps(self.to_payload(document), indent=2, default=str)
            return MAX_AIBOM_BYTES - _NOTES_BYTES - len(text)

        def say(name: str, value: str) -> None:
            document.metadata.setdefault("properties", []).append(
                {"name": name, "value": value}
            )

        causes: set[str] = set()
        room = 0

        def add(component: AIBOMComponent) -> None:
            nonlocal room
            done = _finished(component)
            size = self._written_size(done)
            if size > room:
                if done.type == "data":
                    document.datasets_left_out += 1
                else:
                    document.components_left_out += 1
                return
            room -= size
            document.components.append(done)
            causes.update(withheld_by(done.name, done.version))
            if any(PII_MARKER in prop["value"] for prop in done.properties) or (
                done.model_card
                and PII_MARKER in json.dumps(done.model_card, ensure_ascii=False, default=str)
            ):
                causes.add(BY_PII)

        def add_datasets(datasets: tuple[Iterator[AIBOMComponent], int]) -> None:
            """Add those that fit; the ones never built are only counted."""
            built, count = datasets
            taken = 0
            while taken < count and room >= smallest_dataset:
                add(next(built))
                taken += 1
            document.datasets_left_out += count - taken

        room = room_left()
        # A very large inclusion proof on the run itself leaves no room for anything.
        if room < 0 and document.metadata["component"].pop("externalReferences", None):
            say("nova:citation_left_out", "the capsule citation is too large for the file")
            room = room_left()
        for component in components:
            add(component)
        add_datasets(manifest_datasets)
        if document.datasets_left_out or document.components_left_out:
            document.datasets_left_out += recorded[1]
        else:
            add_datasets(recorded)
        for name, count in (
            ("nova:datasets_left_out", document.datasets_left_out),
            ("nova:components_left_out", document.components_left_out),
        ):
            if count:
                say(name, f"{count}: not listed, to keep the file within {MAX_AIBOM_BYTES} bytes")
        return causes

    @staticmethod
    def _manifest_dataset_id(ds: Any) -> tuple[str, str]:
        """``(name, version)`` of an entry of a manifest's ``lineage_datasets``."""
        if isinstance(ds, str):
            return ds, ""
        return ds.get("name", "unknown-dataset"), str(ds.get("version", ""))

    def _manifest_dataset_component(
        self,
        ds: Any,
        run_id: str,
        *,
        citations: bool,
        capsule_digest: str | None,
        inclusion_proof: dict[str, Any] | None,
    ) -> AIBOMComponent:
        """The ``type: "data"`` component of a dataset the manifest lists."""
        ds_name, ds_version = self._manifest_dataset_id(ds)
        ds_type = "" if isinstance(ds, str) else ds.get("type", "")
        ds_props = [{"name": "nova:dataset_type", "value": ds_type}] if ds_type else []
        ds_hash = "" if isinstance(ds, str) else str(ds.get("hash", ""))
        ds_hashes = _sha256_hashes(ds_hash) if citations else []
        if citations and ds_hash and not ds_hashes:
            ds_props.append({"name": "nova:recorded_digest", "value": ds_hash})
        return AIBOMComponent(
            type="data",
            name=ds_name,
            version=ds_version,
            description=f"Dataset referenced in run {run_id}",
            properties=ds_props,
            hashes=ds_hashes,
            external_references=self._evidence_refs(
                ds_hashes[0]["content"] if ds_hashes else capsule_digest,
                run_id,
                f"datasets/{ds_name}",
                inclusion_proof,
            ),
        )

    def _dataset_component(
        self,
        dataset: RecordedDataset,
        run_id: str,
        *,
        citations: bool,
        capsule_digest: str | None,
        inclusion_proof: dict[str, Any] | None,
    ) -> AIBOMComponent:
        """The ``type: "data"`` component of a dataset the run recorded."""
        if dataset.resolution == "unresolved":
            description = (
                f"Dataset requested in run {run_id}; the reference did not resolve, "
                "so no version or hash is recorded"
            )
        elif dataset.asset_type == TYPE_NOT_RECORDED:
            description = (
                f"Asset consumed in run {run_id}; the capsule does not record its type"
            )
        else:
            description = f"Dataset recorded in run {run_id}"

        props = [
            {"name": "nova:asset_type", "value": dataset.asset_type},
            {"name": "nova:dataset_resolution", "value": dataset.resolution},
        ]
        if dataset.registry != "local":
            props.append({"name": "nova:registry", "value": dataset.registry})
        for name, values in (
            ("nova:recorded_in", dataset.recorded_in),
            ("nova:status_at_consumption", dataset.statuses),
            ("nova:requested_ref", dataset.requested),
        ):
            props.extend({"name": name, "value": value} for value in values)

        if dataset.withheld:
            props.extend(
                {"name": "nova:name_withheld", "value": by} for by in dataset.withheld_by
            )
            props.extend(
                {"name": "nova:withheld_records", "value": f"{name}: {count}"}
                for name, count in dataset.withheld.items()
            )
        if citations and dataset.bad_digest:
            props.append(
                {
                    "name": "nova:recorded_digest_left_out",
                    "value": "not a sha256:<64 hex> digest",
                }
            )

        # Two different recorded digests: neither is stated as the dataset's hash.
        hashes: list[dict[str, str]] = []
        if citations:
            if len(dataset.digests) == 1:
                hashes = _sha256_hashes(dataset.digests[0])
            if not hashes:
                props.extend(
                    {"name": "nova:recorded_digest", "value": digest}
                    for digest in dataset.digests
                )
        return AIBOMComponent(
            type="data",
            name=dataset.name,
            version=dataset.version,
            description=description,
            properties=props,
            hashes=hashes,
            external_references=self._evidence_refs(
                hashes[0]["content"] if hashes else capsule_digest,
                run_id,
                f"datasets/{dataset.name}",
                inclusion_proof,
            ),
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _read_jsonl(path: Path) -> list[dict[str, Any]]:
        """Read a capsule JSONL evidence file, skipping unparseable lines.

        A damaged evidence line must not fail a compliance export; a partial BOM is
        worth more than an exception. A whole stream that is present but unusable
        (a link, FIFO, directory) is different: it raises
        :class:`~novafabric._capsule_fs.CapsuleRequiredFileError`, because a BOM
        missing every model the run called is not partial but wrong.
        """
        capsule_text = read_required_capsule_member(path, operation="compliance export")
        return [record for _, record in parse_jsonl_text(capsule_text or "")[0]]

    def _model_specs(
        self, manifest: dict[str, Any], capsule_dir: Path
    ) -> list[dict[str, Any]]:
        """Resolve the model components to emit, best source first.

        1. An explicit manifest ``model``/``model_id`` — preserves prior behaviour for
           callers that synthesise a manifest.
        2. Otherwise the distinct models in ``model-calls.jsonl``, which is what
           `nova capture` actually writes. Calls that name no model share one component,
           marked ``unnamed``.
        3. Otherwise none. CycloneDX requires no model component, and a placeholder for a
           run without a model call reads as a model that was captured.
        """
        explicit = manifest.get("model") or manifest.get("model_id")
        if explicit:
            return [{
                "name": explicit,
                "version": manifest.get("model_version", ""),
                "provider": manifest.get("provider", ""),
                "call_count": 0,
            }]

        aggregated: dict[str, dict[str, Any]] = {}
        # ADR-0305: call_count counts logical calls, not wire attempts.
        for call in logical_model_calls(self._read_jsonl(capsule_dir / "model-calls.jsonl")):
            name = call.get("gen_ai.response.model") or call.get("gen_ai.request.model")
            entry = aggregated.setdefault(
                str(name or ""),
                {
                    "name": str(name or _UNNAMED_MODEL),
                    "unnamed": not name,
                    "version": "",
                    "provider": str(call.get("gen_ai.system") or ""),
                    "call_count": 0,
                    "input_tokens": 0,
                    "output_tokens": 0,
                },
            )
            entry["call_count"] += 1
            counts = measured_tokens(call)
            for key, value in zip(("input_tokens", "output_tokens"), counts):
                if value is not None:
                    entry[key] += value
            # Above zero makes both sums lower bounds.
            entry["calls_without_tokens"] = entry.get("calls_without_tokens", 0) + (
                tokens_incomplete(call)
            )
        specs = [aggregated[k] for k in sorted(aggregated)]
        if len(specs) == 1 and specs[0]["unnamed"]:
            # No name at all: what the manifest says of the model is about these calls.
            specs[0]["version"] = manifest.get("model_version", "")
            specs[0]["provider"] = specs[0]["provider"] or manifest.get("provider", "")
        return specs

    def _tool_specs(self, capsule_dir: Path) -> list[dict[str, Any]]:
        """Distinct tools actually invoked, from ``tool-calls.jsonl``."""
        aggregated: dict[str, dict[str, Any]] = {}
        for call in self._read_jsonl(capsule_dir / "tool-calls.jsonl"):
            name = call.get("tool_name")
            if not name:
                continue
            entry = aggregated.setdefault(
                str(name),
                {
                    "name": str(name),
                    "version": str(call.get("tool_version") or ""),
                    "provider": str(call.get("tool_provider") or ""),
                    "call_count": 0,
                },
            )
            entry["call_count"] += 1
        return [aggregated[k] for k in sorted(aggregated)]

    def _load_manifest(self, capsule_dir: Path) -> dict[str, Any]:
        # Absent manifest = no data. A manifest that is present but is not a
        # readable regular file (a directory, link, FIFO) is an error, never an
        # empty export: read_required_capsule_member raises for it.
        text = read_required_capsule_member(
            capsule_dir / "capsule.yaml", operation="compliance export"
        )
        if text is None:
            return {}

        from novafabric import _bounded_yaml  # noqa: PLC0415

        return _bounded_yaml.safe_load(text) or {}

    def _build_model_card(
        self, manifest: dict[str, Any], capsule_dir: Path, unread: dict[str, int]
    ) -> dict[str, Any] | None:
        """Build a CycloneDX 1.7 modelCard from capsule data."""
        card: dict[str, Any] = {}

        # Quantitative analysis from eval results.
        eval_path = capsule_dir / "eval_result.json"
        if os.path.lexists(eval_path):
            try:
                capsule_text = (
                    read_capsule_member_or_none(eval_path, operation="compliance export") or ""
                )
                eval_data = json.loads(capsule_text)
                metrics = eval_data.get("metrics", [])
                card["quantitativeAnalysis"] = {
                    "performanceMetrics": [
                        {
                            "type": m.get("name", "unknown"),
                            "value": str(m.get("value", "")),
                        }
                        for m in metrics
                    ]
                }
            except Exception:  # noqa: BLE001 -- the card goes without; the BOM says so
                unread["eval_result.json"] = 1

        # Considerations from capsule metadata. The 1.7 modelCard objects are
        # closed (``additionalProperties: false``), so only schema keys go here.
        considerations: dict[str, Any] = {}
        limitations = _as_strings(manifest.get("limitations"))
        if limitations:
            considerations["technicalLimitations"] = limitations
        risks = _as_strings(manifest.get("safety_notes"))
        if risks:
            considerations["ethicalConsiderations"] = [{"name": risk} for risk in risks]
        if manifest.get("bias_notes"):
            considerations["fairnessAssessments"] = [
                {"groupAtRisk": "see_capsule", "benefits": str(manifest["bias_notes"])}
            ]
        if considerations:
            card["considerations"] = considerations

        return card if card else None

    def _capsule_digest(self, capsule_dir: Path) -> str:
        """Content-addressed digest of the capsule (NF-056 R4 citation target)."""
        from novafabric.evidence.merkle import capsule_merkle_root

        return capsule_merkle_root(capsule_dir)

    def _inclusion_proof(self, manifest: dict[str, Any]) -> dict[str, Any] | None:
        """ADR-0097 inclusion proof for the capsule digest, if the manifest records one."""
        proof = manifest.get("inclusion_proof") or manifest.get("tlog")
        if isinstance(proof, dict) and proof:
            return proof
        return None

    def _model_card_ref(
        self, model_name: str, model_version: str, ref: str
    ) -> list[dict[str, str]]:
        """CycloneDX externalReferences model-card entry (NF-056 R6)."""
        if ref == "auto":
            ver = model_version or "latest"
            url = f"registry://models/{model_name}/{ver}/card.md"
        else:
            url = ref
        return [{"type": "model-card", "url": url}]

    def _evidence_refs(
        self,
        digest: str | None,
        run_id: str,
        location_suffix: str,
        inclusion_proof: dict[str, Any] | None,
    ) -> list[dict[str, Any]]:
        """``evidence`` external reference binding a component to evidence (NF-056 R4)."""
        if not digest:
            return []
        reference: dict[str, Any] = {
            "type": "evidence",
            # ``url`` is an IRI reference, so a space in a name is escaped.
            "url": f"capsule://{quote(publishable(f'{run_id}/{location_suffix}'))}",
            "hashes": _sha256_hashes(digest),
        }
        if inclusion_proof:
            log_fields = {
                "nova:log": inclusion_proof.get("log", "novafabric-tlog"),
                "nova:log_tree_size": inclusion_proof.get("tree_size")
                or inclusion_proof.get("treeSize"),
                "nova:log_proof": inclusion_proof.get("proof")
                or inclusion_proof.get("proof_uri"),
            }
            # A CycloneDX property value is a string.
            reference["properties"] = [
                {
                    "name": name,
                    "value": value if isinstance(value, str) else json.dumps(value, default=str),
                }
                for name, value in log_fields.items()
                if value is not None
            ]
        return [reference]

    @staticmethod
    def validate(
        payload: dict[str, Any], *, check: Callable[[], None] = _no_check
    ) -> list[str]:
        """Structurally validate a CycloneDX 1.7 ML-BOM (NF-056 R1/R2/R5/R6).

        Returns a list of human-readable error strings; an empty list means the BOM
        passes the NovaFabric structural + binding checks. This is a dependency-free
        check of the required fields (not a full upstream-schema validation, which would
        require the optional ``cyclonedx-python-lib``). *check* is called for each item of
        a list, and may raise to stop.
        """
        errors = _Errors()
        if payload.get("bomFormat") != "CycloneDX":
            errors.append("bomFormat must be 'CycloneDX'")
        if payload.get("specVersion") != "1.7":
            got = _REPR.repr(payload.get("specVersion"))
            errors.append(f"specVersion must be '1.7' (got {got})")
        serial = payload.get("serialNumber", "")
        if not isinstance(serial, str) or not serial.startswith("urn:uuid:"):
            errors.append("serialNumber must be a 'urn:uuid:' URN")

        # TLP marker validity (R5).
        metadata = payload.get("metadata", {})
        if not isinstance(metadata, dict):
            errors.append("metadata must be an object")
            metadata = {}
        for prop in _objects(
            metadata.get("properties", []), "metadata.properties", errors, check
        ):
            check()
            marker = prop.get("value")
            if prop.get("name") == "novafabric:tlp" and (
                not isinstance(marker, str) or marker not in TLP_MARKERS
            ):
                errors.append(f"invalid novafabric:tlp marker {_REPR.repr(marker)}")

        components = payload.get("components", [])
        if not isinstance(components, list):
            errors.append("components must be a list")
            return errors.shown()

        for i, comp in enumerate(components):
            check()
            if not isinstance(comp, dict):
                errors.append(f"components[{i}] must be an object")
                continue
            ref = str(comp.get("bom-ref") or f"#{i}")
            if len(ref) > _SHOWN_CHARS:
                ref = ref[:_SHOWN_CHARS] + "..."
            if not comp.get("name"):
                errors.append(f"component {ref}: missing name")
            if not comp.get("bom-ref"):
                errors.append(f"component {ref}: missing bom-ref")
            if comp.get("type") == "machine-learning-model":
                for h in _objects(
                    comp.get("hashes", []), f"component {ref}: hashes", errors, check
                ):
                    check()
                    if h.get("alg") not in ("SHA-256", "SHA-512", "SHA-384"):
                        alg = _REPR.repr(h.get("alg"))
                        errors.append(f"component {ref}: unsupported hash alg {alg}")
            for external in _objects(
                comp.get("externalReferences", []),
                f"component {ref}: externalReferences",
                errors,
                check,
            ):
                check()
                if (
                    external.get("type") == "evidence"
                    and str(external.get("url", "")).startswith("capsule://")
                    and not external.get("hashes")
                ):
                    errors.append(f"component {ref}: evidence reference has no digest")
        return errors.shown()

    def _component_to_cdx(self, comp: AIBOMComponent) -> dict[str, Any]:
        out: dict[str, Any] = {
            "bom-ref": comp.bom_ref,
            "type": comp.type,
            "name": comp.name,
        }
        if comp.version:
            out["version"] = comp.version
        if comp.description:
            out["description"] = comp.description
        if comp.hashes:
            out["hashes"] = comp.hashes
        if comp.licenses:
            out["licenses"] = comp.licenses
        if comp.external_references:
            out["externalReferences"] = comp.external_references
        if comp.properties:
            out["properties"] = comp.properties
        if comp.model_card:
            out["modelCard"] = comp.model_card
        return out
