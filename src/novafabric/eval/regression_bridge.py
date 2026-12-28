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
proof of redaction; the reviewer's attestation is required as well. An input that is
unchanged text from the capsule contradicts that attestation and is excluded, unless
the reviewer approves the captured text itself.

Output is deterministic: items sorted by ``item_id``, canonical JSON, no
timestamps. The same reviewed cases give the same dataset hash.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Literal, Sequence

from pydantic import BaseModel, ConfigDict, Field

from novafabric import _bounded_read
from novafabric._capsule_fs import CapsuleEntryError, list_capsule, read_capsule_file
from novafabric._capsule_incomplete import incomplete_capsule_kind
from novafabric._capsule_manifest import CapsuleManifestError, read_capsule_manifest
from novafabric._decode_error import without_document
from novafabric._lines import split_lines
from novafabric._record_limit import check_record_count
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
#: Largest capsule file compared with a case. A larger one is never read in part: the
#: case is excluded as ``capture_not_checked``.
_MAX_COMPARED_BYTES = 64 * 1024 * 1024
#: An input this long is also searched for inside a longer captured text. A shorter one
#: must equal a whole captured string: common short phrases occur in any long prompt.
_MIN_CONTAINED_CHARS = 40
#: JSON held as a string inside JSON (a tool call's arguments) is parsed this deep. A
#: capsule that nests deeper is not compared: ``capture_not_checked``.
_MAX_EMBEDDED_JSON = 4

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
    "unchanged_captured_text",
    "capture_not_checked",
]


class RegressionBridgeError(Exception):
    """The dataset or a holdout file cannot be used, or the write is refused."""


class _TooDeepError(Exception):
    """Captured JSON nests deeper than it is read, so not all of its text is compared."""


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
    #: The reviewer approves an input that is unchanged text from the capsule. The
    #: comparison is then not made, and the item's provenance says so.
    captured_text_approved: bool = False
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


def _strings(document: Any) -> Iterator[str]:
    """Every string in parsed JSON or YAML, also in JSON held as a string.

    Raises :class:`_TooDeepError` for text that nests deeper than it is read.
    """
    stack: list[tuple[Any, int]] = [(document, 0)]
    # Holds the nodes too: the id of one that is freed goes to the next one parsed, which
    # would then be passed over.
    seen: dict[int, Any] = {}
    while stack:
        node, embedded = stack.pop()
        if isinstance(node, str):
            yield node
            if node.lstrip()[:1] in ("{", "["):
                try:
                    inner = json.loads(node)
                except ValueError:
                    continue  # not JSON: already yielded as text
                except RecursionError as exc:
                    raise _TooDeepError from exc
                if embedded == _MAX_EMBEDDED_JSON:
                    raise _TooDeepError
                stack.append((inner, embedded + 1))
        elif isinstance(node, (dict, list)) and id(node) not in seen:
            seen[id(node)] = node  # YAML aliases share one object
            children = node.values() if isinstance(node, dict) else node
            stack.extend((child, embedded) for child in children)


def _captured_texts(capsule_dir: Path) -> Iterator[str]:
    """The text the capsule holds: each file, and each string of its JSON records."""
    manifest = read_capsule_manifest(capsule_dir, operation="regression-bridge")
    if manifest is not None:
        yield from _strings(manifest.data)
    for rel in list_capsule(capsule_dir, operation="regression-bridge").files:
        if rel in _ANNOTATION_FILES:
            continue
        raw = read_capsule_file(
            capsule_dir, rel, operation="regression-bridge", max_bytes=_MAX_COMPARED_BYTES
        )
        text = raw.decode("utf-8", errors="replace")
        yield text
        if rel.endswith(".jsonl"):
            documents = split_lines(text)
            check_record_count(documents, capsule_dir / rel)
        elif rel.endswith(".json"):
            documents = [text]
        else:
            continue
        for document in documents:
            try:
                parsed = json.loads(document)
            except ValueError:
                continue  # compared as text above
            except RecursionError as exc:
                raise _TooDeepError from exc
            yield from _strings(parsed)


def _captured_text_problems(case: ReviewedCase, capsule_dir: Path) -> list[ExclusionReason]:
    """Whether the case's input is text the capsule holds, unchanged."""
    if case.captured_text_approved:
        return []
    wanted = _normalise(case.input)
    contained = len(wanted) >= _MIN_CONTAINED_CHARS
    try:
        for text in _captured_texts(capsule_dir):
            found = _normalise(text)
            if found == wanted or (contained and wanted in found):
                return ["unchanged_captured_text"]
    except (OSError, CapsuleEntryError, CapsuleManifestError, _TooDeepError):
        return ["capture_not_checked"]
    return []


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
            case.data_license,
            case.rubric,
            case.group,
            case.trace_id,
        )
        if value
    ]
    rules = tuple(
        sorted({rule for text in [*texts, case.reviewer] for rule in scan_text_rule_ids(text)})
    )
    if rules:
        reasons.append("secret_detected")
    # The reviewer field is an identity and may be an address; nothing else may.
    if any(_EMAIL_RE.search(text) for text in texts):
        reasons.append("email_detected")
    return reasons, rules


def _origins(provenance: object) -> set[tuple[str, str]]:
    """What ties a case to its incident: the group, trace, run and capsule digest.

    The group is typed by hand, so two cases of one run can carry different ones.
    """
    if not isinstance(provenance, dict):
        return set()
    source = provenance.get("source")
    named = [(key, provenance.get(key)) for key in ("group", "trace_id")]
    if isinstance(source, dict):
        named += [(key, source.get(key)) for key in ("run_id", "capsule_digest")]
    return {(key, value) for key, value in named if isinstance(value, str)}


def _load_items(path: Path) -> list[DatasetItem]:
    try:
        return list(load_dataset(path).items)
    except (DatasetError, UnicodeDecodeError) as exc:
        raise RegressionBridgeError(str(exc)) from without_document(exc)


def _overlaps_holdout(
    case: ReviewedCase, source: dict[str, object], holdouts: Sequence[Path]
) -> bool:
    wanted = _normalise(case.input)
    origins = _origins({"group": case.group, "trace_id": case.trace_id, "source": source})
    for path in holdouts:
        for item in _load_items(path):
            if _normalise(item.input_text()) == wanted:
                return True
            if origins & _origins((item.metadata or {}).get(PROVENANCE_KEY)):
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
    data = lines.encode("utf-8")
    if len(data) > _bounded_read.MAX_DATASET_BYTES:
        raise RegressionBridgeError(
            f"cannot write dataset {path}: it would be over the "
            f"{_bounded_read.MAX_DATASET_BYTES} byte limit a dataset may have; "
            "start another dataset file"
        )
    try:
        atomic_write_bytes(path, data, mode=0o600)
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
    if source:  # else the capsule could not be used, and the reason is given
        reasons += _captured_text_problems(case, capsule)
    if _overlaps_holdout(case, source, holdouts):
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
    if case.captured_text_approved:
        provenance["captured_text_approved"] = True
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
