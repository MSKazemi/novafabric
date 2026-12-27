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
"""What of an Evidence Bundle ``nova serve`` gives a caller below ``admin``.

A bundle is a signed, byte-level copy of one or more capsules. What the other routes
withhold below ``admin`` cannot be cut out of it without breaking its digests, so a
bundle that holds any of it is refused instead. A bundle that cannot be looked into is
refused too: nothing shows that it holds nothing of the kind.

A run statement records by path and digest the files its capsule's seal did not cover,
also those the bundle does not carry, so one that names a hidden file refuses too.

The bundle's detail is only shown, not verified by the reader, so there the hidden
files are left out and counted.
"""

from __future__ import annotations

import base64
import json
import zipfile
from collections.abc import Callable, Collection
from typing import Any, BinaryIO, Final

from novafabric.compliance.export._left_out import is_hidden
from novafabric.evidence.bundle_verify import (
    ARCHIVE_OPEN_ERRORS,
    DEFAULT_MAX_MEMBERS,
    MAX_TOTAL_RECORD_BYTES,
    MEMBER_READ_ERRORS,
    check_declared_size,
    check_json_size,
    open_member,
)
from novafabric.evidence.selection import _unique_keys
from novafabric.serve.shown_paths import shown_manifest_text

__all__ = ["NOT_CHECKED", "WITHHELD", "detail_below_admin", "refusal_below_admin"]

WITHHELD: Final = (
    "This Evidence Bundle holds content shown to admin only (hidden files, or the reason "
    "why a capsule was left unsealed), and a signed bundle is not altered for download. "
    "A token with the admin scope can download it."
)
NOT_CHECKED: Final = (
    "This Evidence Bundle could not be checked for content shown to admin only. "
    "A token with the admin scope can download it."
)

_CAPSULES: Final = "run-capsule"
_MANIFEST: Final = "capsule.yaml"
_ATTESTATIONS: Final = "attestations"
#: One per capsule: ``attestations/run.intoto.json``, or one folder down in a set.
_RUN_STATEMENT: Final = "run.intoto.json"
#: ``ValueError`` covers a bundle over the member limit (``BundleTooLargeError``).
_UNREADABLE: Final[tuple[type[BaseException], ...]] = (
    *ARCHIVE_OPEN_ERRORS,
    *MEMBER_READ_ERRORS,
    ValueError,
    RecursionError,
)


def refusal_below_admin(handle: BinaryIO) -> str | None:
    """Why the open bundle *handle* is not for a caller below ``admin``; None when it is.

    Reads the descriptor that is then streamed, so what was checked is what is sent,
    and leaves it at its start. Blocking.
    """
    try:
        with zipfile.ZipFile(handle) as zf:
            return _refusal(zf)
    except _UNREADABLE:
        return NOT_CHECKED
    finally:
        handle.seek(0)


def detail_below_admin(detail: dict[str, Any]) -> dict[str, Any]:
    """The ``GET /api/evidence/{bundle_id}`` body *detail* without its hidden files.

    Their names, sizes and digests are dropped wherever the body carries them, and
    ``withheld_files`` says how many there were; a body that names none is returned
    as it is. The signed payload cannot be cut, so an envelope that names one of
    them is shown empty; so are statement and envelope when the statement cannot be
    read to tell.
    """
    hidden = _hidden_member([entry["path"] for entry in detail["files"]])
    files = [entry for entry in detail["files"] if not hidden(entry["path"])]
    withheld = len(detail["files"]) - len(files)

    statement = detail["dsse_statement"]
    records = _records(statement)
    unread = records is None and bool(statement or detail["dsse_envelope"])
    records = records or []
    kept = [record for record in records if not is_hidden(record["path"])]
    cut = len(records) - len(kept)
    # One that is carried is a member, so it is in the count already.
    withheld += sum(
        is_hidden(record["path"]) and "bundle_path" not in record for record in records
    )
    if not withheld and not cut and not unread:
        return detail

    shown = {**detail, "files": files}
    if withheld:
        shown["withheld_files"] = withheld
    if unread:
        shown["dsse_statement"], shown["dsse_envelope"] = {}, {}
    elif cut:
        shown["dsse_statement"] = {
            **statement,
            "predicate": {**statement["predicate"], "not_covered_by_seal": kept},
        }
        shown["dsse_envelope"] = {}
    artifacts = detail["manifest"].get("artifacts")
    if isinstance(artifacts, list):
        shown["manifest"] = {
            **detail["manifest"],
            "artifacts": [a for a in artifacts if not _names_hidden(a, hidden)],
        }
    shown["unsigned_members"] = [n for n in detail["unsigned_members"] if not hidden(n)]
    return shown


def _names_hidden(record: object, hidden: Callable[[str], bool]) -> bool:
    path = record.get("path") if isinstance(record, dict) else None
    return isinstance(path, str) and hidden(path)


def _records(statement: object) -> list[dict[str, Any]] | None:
    """What a run statement records its seal not to cover; None when it cannot be read."""
    predicate = statement.get("predicate") if isinstance(statement, dict) else None
    if not isinstance(predicate, dict):
        return None
    records = predicate.get("not_covered_by_seal", [])
    if not isinstance(records, list) or not all(
        isinstance(record, dict) and isinstance(record.get("path"), str) for record in records
    ):
        return None
    return records


def _statement(envelope: bytes) -> object:
    """The statement a DSSE *envelope* carries, unverified; None when it carries none.

    Raises:
        ValueError: it is not the JSON it has to be, or over a parse limit.
    """
    check_json_size(envelope)
    document = json.loads(envelope, object_pairs_hook=_unique_keys)
    payload = document.get("payload") if isinstance(document, dict) else None
    if not isinstance(payload, str):
        return None
    decoded = base64.b64decode(payload + "==")
    check_json_size(decoded)
    statement: object = json.loads(decoded, object_pairs_hook=_unique_keys)
    return statement


def _capsule_layout(names: Collection[str]) -> tuple[int, set[tuple[str, ...]]]:
    """How deep a bundle's capsule folders sit, and which folders are capsules."""
    # One capsule sits in run-capsule/, each capsule of a set in run-capsule/<run_id>/.
    depth = 1 if f"{_CAPSULES}/{_MANIFEST}" in names else 2
    roots = {
        tuple(parts[:-1])
        for parts in (name.split("/") for name in names)
        if len(parts) == depth + 1 and parts[0] == _CAPSULES and parts[-1] == _MANIFEST
    }
    return depth, roots


def _hidden_member(names: Collection[str]) -> Callable[[str], bool]:
    """Tell whether a member of the bundle holding *names* is hidden."""
    depth, roots = _capsule_layout(frozenset(names))

    def hidden(name: str) -> bool:
        parts = name.split("/")
        root = tuple(parts[:depth])
        if root not in roots:
            return any(p.startswith(".") for p in parts)
        # Inside a capsule its own ``.seal/`` is not hidden; anywhere else a dot is.
        return is_hidden("/".join(parts[depth:])) or any(p.startswith(".") for p in root)

    return hidden


def _refusal(zf: zipfile.ZipFile) -> str | None:
    check_declared_size(zf, None, DEFAULT_MAX_MEMBERS)
    members = zf.infolist()
    names = [info.filename for info in members]
    hidden = _hidden_member(names)
    if any(hidden(name) for name in names):
        return WITHHELD
    _, roots = _capsule_layout(frozenset(names))
    manifests = [
        info
        for info in members
        if (parts := info.filename.split("/"))[-1] == _MANIFEST
        and tuple(parts[:-1]) in roots
    ]
    statements = [
        info
        for info in members
        if (parts := info.filename.split("/"))[0] == _ATTESTATIONS
        and parts[-1] == _RUN_STATEMENT
    ]
    left = MAX_TOTAL_RECORD_BYTES
    for info in statements + manifests:
        with open_member(zf, info) as member:
            data = member.read(left + 1)
        left -= len(data)
        if left < 0:
            return NOT_CHECKED
        if info in statements:
            records = _records(_statement(data))
            if records is None:
                return NOT_CHECKED
            if any(is_hidden(record["path"]) for record in records):
                return WITHHELD
            continue
        text = data.decode("utf-8", errors="surrogateescape")
        if shown_manifest_text(text, full=False) != text:
            return WITHHELD
    return None
