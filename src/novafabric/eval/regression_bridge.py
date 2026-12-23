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

"""Promote a reviewed failing run into a local regression dataset (experimental).

A reviewer writes the minimal synthetic or redacted case. :func:`promote_failure`
binds it to the source capsule's digest and appends it to a JSONL dataset that
the ADR-0120 experiment runner loads unchanged. Nothing is copied out of the
capsule: no prompt, response or output text. The capsule is only read, and
nothing is uploaded.

A case that cannot be used is returned as ``excluded`` with its reasons and the
dataset is left as it was. The secret and e-mail checks are pattern matches, not
proof of redaction; the reviewer's attestation is required as well.

Output is deterministic: items sorted by ``item_id``, canonical JSON, no
timestamps. The same reviewed cases give the same dataset hash.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Sequence

from pydantic import BaseModel, ConfigDict, Field

from novafabric._capsule_fs import CapsuleEntryError
from novafabric._capsule_incomplete import incomplete_capsule_kind
from novafabric._capsule_manifest import CapsuleManifestError, read_capsule_manifest
from novafabric._safe_path import atomic_write_bytes
from novafabric.capture.secrets import scan_text_rule_ids
from novafabric.eval.experiment_dataset import DatasetError, DatasetItem, load_dataset
from novafabric.evidence.merkle import capsule_root

PROVENANCE_KEY = "novafabric.regression_case"
PROVENANCE_VERSION = "0.1.0"

#: Annotation streams appended after sealing; they must not change the digest.
_ANNOTATION_FILES = frozenset({"scores.jsonl", "comments.jsonl"})
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,24}"
)
_MAX_FIELD_CHARS = 20_000

ExclusionReason = Literal[
    "capsule_unreadable",
    "capsule_incomplete",
    "seal_invalid",
    "not_reviewed",
    "replay_unsupported",
    "no_expected",
    "secret_detected",
    "email_detected",
    "answer_in_input",
    "holdout_overlap",
]


class RegressionBridgeError(Exception):
    """The dataset or a holdout file cannot be used, or the write is refused."""


class ReviewedCase(BaseModel):
    """What a human reviewer asserts about one failing run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    input: str = Field(min_length=1, max_length=_MAX_FIELD_CHARS)
    expected: str | None = Field(default=None, max_length=_MAX_FIELD_CHARS)
    reviewer: str = Field(min_length=1, max_length=256)
    data_license: str = Field(min_length=1, max_length=256)
    rubric: str = Field(min_length=1, max_length=_MAX_FIELD_CHARS)
    #: Cases from one incident share a group, so they cannot straddle a holdout.
    group: str = Field(min_length=1, max_length=256)
    trace_id: str | None = Field(default=None, max_length=256)
    synthetic_or_redacted: bool = False
    pii_reviewed: bool = False
    #: False when the failure cannot be reproduced by running a command on ``input``.
    reproducible: bool = True


@dataclass(frozen=True)
class PromotionResult:
    """``added``, ``unchanged`` (already there) or ``excluded``."""

    status: Literal["added", "unchanged", "excluded"]
    item_id: str
    reasons: tuple[ExclusionReason, ...] = ()
    secret_rules: tuple[str, ...] = ()
    dataset_hash: str | None = None


def case_id(case: ReviewedCase) -> str:
    """Stable id from the case content, so promoting it twice is a no-op."""
    canonical = json.dumps([case.input, case.expected], separators=(",", ":"))
    return "case-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def _normalise(text: str) -> str:
    return " ".join(text.split()).casefold()


def _source(capsule_dir: Path) -> tuple[dict[str, object], list[ExclusionReason]]:
    """Identity of the source capsule, or the reason it cannot be used."""
    # Lazy: the export package is large, and only promotion needs its seal gate.
    from novafabric.compliance.export._seal_guard import seal_verdict  # noqa: PLC0415
    from novafabric.trust.novaseal.capsule_verify import seal_status_of  # noqa: PLC0415

    try:
        manifest = read_capsule_manifest(capsule_dir, operation="regression-bridge")
        if manifest is None:
            return {}, ["capsule_unreadable"]
        if incomplete_capsule_kind(capsule_dir) is not None:
            return {}, ["capsule_incomplete"]
        seal = seal_status_of(seal_verdict(capsule_dir))
        if seal == "invalid":
            return {}, ["seal_invalid"]
        digest = capsule_root(capsule_dir, exclude=lambda p: p.name in _ANNOTATION_FILES)
    except (OSError, CapsuleEntryError, CapsuleManifestError):
        return {}, ["capsule_unreadable"]
    source: dict[str, object] = {"capsule_digest": digest, "seal_status": seal}
    for key in ("run_id", "status", "capture_mode", "trace_root_span_id"):
        value = manifest.data.get(key)
        if isinstance(value, str) and not scan_text_rule_ids(value):
            source[key] = value[:128]
    return source, []


def _review_problems(case: ReviewedCase) -> tuple[list[ExclusionReason], tuple[str, ...]]:
    reasons: list[ExclusionReason] = []
    if not (case.synthetic_or_redacted and case.pii_reviewed):
        reasons.append("not_reviewed")
    if not case.reproducible:
        reasons.append("replay_unsupported")
    expected = (case.expected or "").strip()
    if not expected:
        reasons.append("no_expected")
    elif re.search(rf"(?<!\w){re.escape(_normalise(expected))}(?!\w)", _normalise(case.input)):
        reasons.append("answer_in_input")
    texts = [
        value
        for value in (
            case.input,
            case.expected,
            case.reviewer,
            case.data_license,
            case.rubric,
            case.group,
            case.trace_id,
        )
        if value
    ]
    rules = tuple(sorted({rule for text in texts for rule in scan_text_rule_ids(text)}))
    if rules:
        reasons.append("secret_detected")
    # The reviewer field is an identity and may be an address; the case may not.
    if any(_EMAIL_RE.search(text) for text in (case.input, case.expected or "", case.rubric)):
        reasons.append("email_detected")
    return reasons, rules


def _group_of(item: DatasetItem) -> str | None:
    provenance = (item.metadata or {}).get(PROVENANCE_KEY)
    group = provenance.get("group") if isinstance(provenance, dict) else None
    return group if isinstance(group, str) else None


def _load_items(path: Path) -> list[DatasetItem]:
    try:
        return list(load_dataset(path).items)
    except (DatasetError, UnicodeDecodeError) as exc:
        raise RegressionBridgeError(str(exc)) from exc


def _overlaps_holdout(case: ReviewedCase, holdouts: Sequence[Path]) -> bool:
    wanted = _normalise(case.input)
    for path in holdouts:
        for item in _load_items(path):
            if _normalise(item.input_text()) == wanted or _group_of(item) == case.group:
                return True
    return False


def _write_dataset(path: Path, items: Sequence[DatasetItem]) -> None:
    from novafabric.capsule._manifest_write import check_export_target  # noqa: PLC0415

    check_export_target(path)
    lines = "".join(
        json.dumps(item.model_dump(exclude_none=True), sort_keys=True, separators=(",", ":"))
        + "\n"
        for item in sorted(items, key=lambda i: i.item_id)
    )
    try:
        atomic_write_bytes(path, lines.encode("utf-8"), mode=0o600)
    except OSError as exc:
        raise RegressionBridgeError(f"cannot write dataset {path}: {exc}") from exc


def promote_failure(
    capsule_dir: str | Path,
    case: ReviewedCase,
    dataset_path: str | Path,
    *,
    holdout_paths: Sequence[str | Path] = (),
) -> PromotionResult:
    """Add *case* from the run at *capsule_dir* to the dataset at *dataset_path*.

    One writer per dataset file: concurrent promotions into the same file can
    lose a case.

    Raises:
        RegressionBridgeError: the dataset is inside the capsule or is itself a
            holdout, an existing or holdout file is invalid, the same case id
            already holds different provenance, or the write fails.
    """
    capsule = Path(capsule_dir)
    dataset = Path(dataset_path)
    holdouts = [Path(p) for p in holdout_paths]
    if dataset.resolve().is_relative_to(capsule.resolve()):
        raise RegressionBridgeError("a dataset is not written inside its source capsule")
    if dataset.resolve() in {p.resolve() for p in holdouts}:
        raise RegressionBridgeError("the dataset cannot also be a holdout")

    item_id = case_id(case)
    source, reasons = _source(capsule)
    problems, rules = _review_problems(case)
    reasons += problems
    if _overlaps_holdout(case, holdouts):
        reasons.append("holdout_overlap")
    if reasons:
        return PromotionResult("excluded", item_id, tuple(reasons), rules)

    provenance: dict[str, object] = {
        "version": PROVENANCE_VERSION,
        "source": source,
        "reviewer": case.reviewer,
        "data_license": case.data_license,
        "rubric": case.rubric,
        "group": case.group,
    }
    if case.trace_id is not None:  # a null would not survive the round trip
        provenance["trace_id"] = case.trace_id
    item = DatasetItem(
        item_id=item_id,
        input=case.input,
        expected=case.expected,
        metadata={PROVENANCE_KEY: provenance},
    )
    items = _load_items(dataset) if dataset.exists() else []
    for existing in items:
        if existing.item_id == item_id:
            if existing != item:
                raise RegressionBridgeError(
                    f"{item_id} is already in {dataset} with different provenance"
                )
            return PromotionResult(
                "unchanged", item_id, dataset_hash=load_dataset(dataset).dataset_ref.dataset_hash
            )
    _write_dataset(dataset, [*items, item])
    return PromotionResult(
        "added", item_id, dataset_hash=load_dataset(dataset).dataset_ref.dataset_hash
    )
