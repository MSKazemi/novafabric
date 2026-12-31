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
"""The datasets a run recorded, for the AI-BOM.

``record.asset``, ``record.skill`` and ``record_asset_consumption`` write ``assets.jsonl``;
capture derives the ``consumed`` edges of ``lineage.jsonl`` from it. A capsule may hold
either file alone, so both are read and one dataset is listed once.

Nothing is looked up in a registry: the BOM holds what the capsule holds. A record of
``record_asset_consumption`` names ``name@version`` and no type, so an asset of which no
record says the type is listed as that, not left out and not called a dataset.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from novafabric._capsule_fs import read_required_capsule_member
from novafabric._hashutil import is_canonical_digest
from novafabric._lines import parse_jsonl_text
from novafabric._utf8 import encodable
from novafabric.capture.secrets import redact_secrets_in_text
from novafabric.spec.models import AssetType

_ASSETS = "assets.jsonl"
_LINEAGE = "lineage.jsonl"
# ``record.external_prompt`` writes the two prompt types; the registry has no such types.
_ASSET_TYPES = frozenset(t.value for t in AssetType) | {"mlflow-prompt", "langfuse-prompt"}
_DATASET = AssetType.dataset.value
TYPE_NOT_RECORDED = "not-recorded"
#: What the BOM holds in place of data ``--pii-subject`` encrypted or masked.
PII_MARKER = "[pii-withheld]"
# The envelope token and the mask-only marker of ``pii.capture_stage``. Both hold the
# subject's hash. Nothing is assumed of the other parts: the rule names of overlapping
# detections are joined (``EMAIL+SUBJECT_ID``), and a secret rule may have redacted a part
# of a marker, hence the inner brackets.
_PII = re.compile(
    r"\[NFPII:(?:[^\[\]]|\[[^\[\]]*\])*\]"
    r"|\[REDACTED:sha256:(?:[^\[\]]|\[[^\[\]]*\])*\]"
)
# What the maskers and the secret rules leave. It holds no subject data, so it is written,
# but like PII_MARKER it stands for any number of names.
_MASK = re.compile(r"\[(?:MASKED|REDACTED)(?=[:\]])(?:[^\[\]]|\[[^\[\]]*\])*\]")
#: Why a name is not the recorded one: ``--pii-subject``, or a mask.
BY_PII = "pii-subject"
BY_MASK = "mask"


def publishable(value: str) -> str:
    """*value* as the BOM may hold it: no subject data, and it has a UTF-8 form."""
    text: str = encodable(value)
    return _PII.sub(PII_MARKER, text)


def withheld_by(*values: str | None) -> set[str]:
    """What keeps one of *values* from being the recorded text; empty when nothing does."""
    found = set()
    if any(PII_MARKER in (v or "") for v in values):
        found.add(BY_PII)
    if any(_MASK.search(v or "") for v in values):
        found.add(BY_MASK)
    return found


@dataclass
class _Mention:
    """What one record says about one asset."""

    source: str
    name: str
    #: The recorded version; for an unresolved request, what was asked for.
    version: str
    kind: str | None
    registry: str
    unresolved: bool = False
    digest: str | None = None
    bad_digest: bool = False
    status: str | None = None
    requested: str | None = None

    @property
    def withheld(self) -> set[str]:
        return withheld_by(self.name, self.version, self.registry, self.requested)


@dataclass
class RecordedDataset:
    """One dataset, or asset of unrecorded type, that the run recorded."""

    name: str
    version: str
    registry: str
    #: ``resolved`` (by the registry), ``reported`` (by the run) or ``unresolved``.
    resolution: str
    #: ``dataset``, or :data:`TYPE_NOT_RECORDED`.
    asset_type: str
    recorded_in: list[str]
    digests: list[str]
    statuses: list[str]
    requested: list[str]
    #: A record holds a content hash that is not a digest; it is not written.
    bad_digest: bool
    #: Per file, the records whose name is withheld.
    withheld: dict[str, int]
    #: Of :data:`BY_PII` and :data:`BY_MASK`, what withheld them.
    withheld_by: list[str]


@dataclass
class _Group:
    mentions: list[_Mention] = field(default_factory=list)
    requests: list[_Mention] = field(default_factory=list)


def _text(value: Any) -> str | None:
    """*value* as a non-empty string that is safe to write out, or None.

    Capture redacts both files, but a record appended afterwards was never scanned, so
    the same rules run again. Before a reference is split: a secret can span the parts.
    """
    if not isinstance(value, str) or not value:
        return None
    return redact_secrets_in_text(publishable(value))


def _split(ref: str) -> tuple[str | None, str, str]:
    """``(type, name, version)`` of ``[<type>:]<name>[@<version>]``."""
    head, at, version = ref.rpartition("@")
    # No version holds a slash: ``s3://user@host/path`` is a name without one.
    if not at or "/" in version:
        head, version = ref, ""
    kind, colon, name = head.partition(":")
    # Only a known type is a prefix: ``s3://bucket/data`` is a name.
    if colon and kind in _ASSET_TYPES and name:
        return kind, name, version
    return None, head, version


def _from_asset_record(record: dict[str, Any]) -> _Mention | None:
    """The asset an ``assets.jsonl`` line names, or None if it names none."""
    registry = _text(record.get("registry", "local"))
    if registry is None:
        return None
    status = _text(record.get("status_at_consumption"))

    resolution = record.get("resolution")
    if isinstance(resolution, dict):
        kind = _text(resolution.get("asset_type"))
        name = _text(resolution.get("asset_name"))
        version = _text(resolution.get("resolved_version"))
        if kind and name and version:
            if withheld_by(kind):
                kind = None
            # Only a digest is written: anything else here is text nothing has checked.
            digest = resolution.get("resolved_content_hash")
            return _Mention(
                _ASSETS, name, version, kind, registry,
                unresolved=version == "unknown",
                digest=digest if is_canonical_digest(digest) else None,
                bad_digest=bool(digest) and not is_canonical_digest(digest),
                status=status,
                requested=_text(resolution.get("requested_ref")),
            )

    ref = _text(record.get("asset_ref"))
    if ref is not None:
        kind, name, version = _split(ref)
        return _Mention(_ASSETS, name, version, kind, registry, status=status) if name else None

    requested = _text(record.get("requested_ref"))
    if requested is None:
        return None
    kind, name, selector = _split(requested)
    if not name:
        return None
    return _Mention(
        _ASSETS, name, selector, kind, registry,
        unresolved=True, status=status, requested=requested,
    )


def _from_edge(edge: dict[str, Any]) -> _Mention | bool:
    """The asset a ``consumed`` edge names.

    ``True`` for an edge that names no asset by design, ``False`` for a damaged one.
    """
    edge_type = edge.get("edge_type")
    if not isinstance(edge_type, str):
        return False
    if edge_type != "consumed":
        return True
    target = edge.get("target")
    if not isinstance(target, dict) or not isinstance(target.get("kind"), str):
        return False
    if target["kind"] != "asset":
        return True
    registry = _text(target.get("registry", "local"))
    ref = _text(target.get("asset_ref"))
    if registry is None or ref is None:
        return False
    kind, name, version = _split(ref)
    if not name:
        return False
    facets = edge.get("facets")
    status = _text(facets.get("status_at_consumption")) if isinstance(facets, dict) else None
    return _Mention(_LINEAGE, name, version, kind, registry, status=status)


def _records(capsule_dir: Path, name: str) -> tuple[Iterator[dict[str, Any]], int]:
    """The objects of the capsule file *name*, and how many lines hold none.

    A file that is there but cannot be read raises: a BOM without its datasets is wrong,
    not partial.
    """
    text = read_required_capsule_member(capsule_dir / name, operation="compliance export")
    records, skipped = parse_jsonl_text(text or "")
    return (record for _, record in records), skipped


def _mentions(capsule_dir: Path) -> tuple[list[_Mention], dict[str, int]]:
    mentions: list[_Mention] = []
    left_out: dict[str, int] = {}

    records, unusable = _records(capsule_dir, _ASSETS)
    for record in records:
        mention = _from_asset_record(record)
        if mention is None:
            unusable += 1
        else:
            mentions.append(mention)
    left_out[_ASSETS] = unusable

    records, unusable = _records(capsule_dir, _LINEAGE)
    for record in records:
        found = _from_edge(record)
        if isinstance(found, _Mention):
            mentions.append(found)
        elif not found:
            unusable += 1
    left_out[_LINEAGE] = unusable

    return mentions, {name: count for name, count in left_out.items() if count}


def _dataset(group: _Group) -> RecordedDataset | None:
    """The one entry for *group*, or None when its records say it is no dataset."""
    mentions = group.mentions
    # What the asset's own records say counts before what a failed request asked for.
    kinds = {m.kind for m in mentions if m.kind}
    requests = [r for r in group.requests if not kinds or r.kind in kinds]
    kinds = kinds or {r.kind for r in requests if r.kind}
    if kinds and _DATASET not in kinds:
        return None
    if kinds - {_DATASET}:
        # Another asset has this name and version too. A record without a type may be
        # about either, so only the dataset's own say anything of the dataset.
        mentions = [m for m in mentions if m.kind == _DATASET]
        requests = [r for r in requests if r.kind == _DATASET]
    everything = [*mentions, *requests]
    first = everything[0]
    if not mentions:
        resolution = "unresolved"
    elif any(m.requested and not m.unresolved for m in mentions):
        resolution = "resolved"
    else:
        resolution = "reported"
    return RecordedDataset(
        name=first.name,
        version=mentions[0].version if mentions else "",
        registry=first.registry,
        resolution=resolution,
        asset_type=_DATASET if kinds else TYPE_NOT_RECORDED,
        recorded_in=sorted({m.source for m in everything}),
        digests=sorted({m.digest for m in everything if m.digest}),
        statuses=sorted({m.status for m in everything if m.status}),
        requested=sorted({m.requested for m in everything if m.requested}),
        bad_digest=any(m.bad_digest for m in everything),
        withheld=dict(sorted(Counter(m.source for m in everything if m.withheld).items())),
        withheld_by=sorted({by for m in everything for by in m.withheld}),
    )


def recorded_datasets(capsule_dir: Path) -> tuple[list[RecordedDataset], dict[str, int]]:
    """The datasets of *capsule_dir*, and per file the records that are not in the list.

    Raises:
        CapsuleRequiredFileError: ``assets.jsonl`` or ``lineage.jsonl`` is there and is
            not a readable regular file.
    """
    mentions, left_out = _mentions(capsule_dir)

    # A withheld name stands for any number of names, so a record without a type that
    # shares one with another kind of asset cannot be taken to be about that asset.
    others = {
        (m.name, m.version, m.registry)
        for m in mentions
        if m.withheld and not m.unresolved and m.kind not in (None, _DATASET)
    }

    versioned: dict[tuple[str, str, str], _Group] = {}
    untyped: dict[tuple[str, str, str], _Group] = {}
    requests: list[_Mention] = []
    for mention in mentions:
        if mention.unresolved:
            requests.append(mention)
        else:
            key = (mention.name, mention.version, mention.registry)
            apart = mention.kind is None and key in others
            (untyped if apart else versioned).setdefault(key, _Group()).mentions.append(mention)

    unmatched: dict[tuple[str, str, str], _Group] = {}
    for request in requests:
        group = versioned.get((request.name, request.version, request.registry))
        own = {m.kind for m in group.mentions if m.kind} if group else set()
        # As above: a withheld record without a type takes no other kind from a request.
        takes_any = not own and (not request.withheld or request.kind in (None, _DATASET))
        if group is not None and (takes_any or request.kind in own):
            # The run also reported this very version: one dataset, not two.
            group.requests.append(request)
        else:
            key = (request.name, request.kind or "", request.registry)
            unmatched.setdefault(key, _Group()).requests.append(request)

    groups = (*versioned.values(), *untyped.values(), *unmatched.values())
    found = [_dataset(g) for g in groups]
    return (
        sorted(
            (d for d in found if d is not None),
            key=lambda d: (d.name, d.version, d.registry, d.resolution),
        ),
        left_out,
    )
