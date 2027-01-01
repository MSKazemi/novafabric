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
"""A server path as a response shows it: in full to ``admin`` only.

An absolute path tells a caller the server's user name and layout. Any other scope gets
the path relative to the server user's home (``~/...``) or, outside it, its last
component. That form is for display; it is not a path the caller can send back.

The recorded reason why a capsule was left unsealed is an error text that can name any
file of the server, so the other scopes get a fixed text in its place.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

import yaml

from novafabric import _bounded_yaml, _fast_yaml
from novafabric.capture.finalize import FINALIZATION_ERROR_KEY
from novafabric.compliance.export._left_out import SEAL_ENVELOPE, left_out_lines
from novafabric.serve import authz

__all__ = [
    "WITHHELD_REASON",
    "full_paths",
    "shown_bundle",
    "shown_erasure",
    "shown_erasure_row",
    "shown_fields",
    "shown_manifest",
    "shown_manifest_text",
    "shown_path",
    "shown_record",
    "shown_text",
]

#: ``metadata.finalization_error`` as every scope but ``admin`` gets it.
WITHHELD_REASON: Final = (
    "the capsule was left unsealed; the reason is in its capsule.yaml, shown to admin only"
)
#: That key in block YAML, as NovaFabric writes it, with every line of its value.
_REASON_IN_TEXT: Final = re.compile(
    rf"^([ ]*){FINALIZATION_ERROR_KEY}:.*(?:(?:\n[ \t]*)*\n\1[ ]+\S.*)*", re.M
)

#: An absolute path inside free text. A "/" that follows a word character, ".", "~",
#: "}", "-" or "/" is part of a relative path, a route template or a URL instead.
_PATH_IN_TEXT: Final = re.compile(
    r"(?:(?<=(?i:file)://)|(?<![\w.~/}\-]))/(?!/)[^\s'\"`,;:()\[\]<>|]+"
)
#: What a ``file:`` URL holds between ``//`` and its path: the host (``localhost``, a file
#: server) and repeated slashes. Left there, it keeps the path from being found.
_FILE_HOST: Final = re.compile(
    r"""(?<=\bfile://)(?!~/)[^\s/'"`,;()<>|]*+/*(?=/)""", re.IGNORECASE
)
#: This server's own routes, which audit records name and which are not files.
_ROUTE_PREFIXES: Final = ("/api/", "/v0/", "/v1/")


def full_paths(connection: Any) -> bool:
    """True when the request's admitted credential holds ``admin``."""
    held = authz.held_credential(connection)
    return held is not None and held.scope is authz.Scope.admin


def shown_path(path: str | os.PathLike[str], *, full: bool) -> str:
    """*path* as a response shows it. A relative path is returned as it is."""
    text = os.fspath(path)
    if full or not os.path.isabs(text):
        return text
    target = Path(os.path.normpath(text))
    try:
        home = Path.home()
    except RuntimeError:
        return target.name
    # A home of "/" (a service account) would keep every path whole.
    if home != Path(home.anchor) and target.is_relative_to(home):
        relative = target.relative_to(home)
        return "~" if relative == Path(".") else f"~/{relative.as_posix()}"
    # The root ("/..") has no last component; it names nothing of the server.
    return target.name or os.sep


def shown_text(text: str, root: str | os.PathLike[str], *, full: bool) -> str:
    """*text* (a message or tool output) with *root* written as :func:`shown_path` does."""
    prefix = os.fspath(root)
    if full or prefix == os.path.abspath(os.sep):
        return text
    return text.replace(prefix, shown_path(prefix, full=False))


#: The fields of an erasure receipt, and of an answer that holds one, whose text can name a
#: server path. A subject id is in none of them.
_ERASURE_TEXT: Final = frozenset({"reason", "error_detail", "note", "detail"})


def shown_erasure(value: Any, roots: Sequence[Path], *, full: bool) -> Any:
    """An erasure receipt, or an answer or queue row that holds one, as a caller may see it.

    Every server path in its texts is written as :func:`shown_path` does, the *roots* (the
    folders that the texts can name) first and whole, so that a space in one does not split
    it. Returns a copy unless *full*: what is stored is never changed.
    """
    if full:
        return value
    if isinstance(value, list):
        return [shown_erasure(item, roots, full=False) for item in value]
    if not isinstance(value, dict):
        return value
    shown = {}
    for key, item in value.items():
        if key == "holds" and isinstance(item, list):
            shown[key] = [_shown_hold(hold, roots) for hold in item]
        elif key in _ERASURE_TEXT and isinstance(item, str):
            for root in sorted({os.fspath(r) for r in roots}, key=len, reverse=True):
                item = shown_text(item, root, full=False)
            shown[key] = shown_record(item, full=False)
        else:
            shown[key] = shown_erasure(item, roots, full=False)
    return shown


def _shown_hold(hold: Any, roots: Sequence[Path]) -> Any:
    """A hold of a receipt, its reason cleaned as ``GET /api/holds`` cleans it."""
    from novafabric.serve.reader_text import clean_text  # noqa: PLC0415 - it imports this module

    shown = shown_erasure(hold, roots, full=False)
    if isinstance(shown, dict) and isinstance(shown.get("reason"), str):
        shown["reason"] = clean_text(shown["reason"])
    return shown


def shown_erasure_row(row: Any, subject_id: str | None, *, full: bool) -> Any:
    """An erasure queue row without the data subject's id, unless *full*.

    A receipt holds the plaintext id, and the request's reason is the requester's own
    text. Both are for ``admin``, as ``pii status`` is; ``subject_sha256`` still names
    the subject. The reason is also cleaned as a hold's reason is. Give the stored row,
    before :func:`shown_erasure`, so that the id is matched as it was written.
    """
    if full:
        return row
    from novafabric.serve.reader_text import clean_text  # noqa: PLC0415 - it imports this module

    shown = _without_subject(row, subject_id or "")
    if isinstance(shown.get("reason"), str):
        shown["reason"] = clean_text(shown["reason"])
    return shown


def _without_subject(value: Any, subject_id: str) -> Any:
    from novafabric.pii.erasure_queue import mask_subject_id  # noqa: PLC0415

    if isinstance(value, list):
        return [_without_subject(item, subject_id) for item in value]
    if not isinstance(value, dict):
        return value
    shown = {}
    for key, item in value.items():
        if key == "subject_id" and isinstance(item, str):
            shown[key] = mask_subject_id(item, item)
        elif key in _ERASURE_TEXT and isinstance(item, str):
            shown[key] = mask_subject_id(item, subject_id)
        else:
            shown[key] = _without_subject(item, subject_id)
    return shown


def shown_fields(body: dict[str, Any], *fields: str, full: bool) -> dict[str, Any]:
    """*body* with the path in each of *fields* shown as :func:`shown_path` does.

    Returns a copy unless *full*, so a cached or shared row keeps its path.
    """
    if full:
        return body
    return {
        key: shown_path(value, full=False) if key in fields and isinstance(value, str) else value
        for key, value in body.items()
    }


def shown_record(value: Any, *, full: bool) -> Any:
    """A JSON record with every absolute path in its strings shown as :func:`shown_path` does.

    For records whose text is free-form (an audit entry's arguments, command and
    error). Returns a copy unless *full*: what is stored is never changed.
    """
    if full:
        return value
    if isinstance(value, dict):
        return {
            key: _shown_command(item)
            if key == "cli_equivalent" and isinstance(item, str)
            else shown_record(item, full=False)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [shown_record(item, full=False) for item in value]
    if not isinstance(value, str):
        return value
    value = _FILE_HOST.sub("", value)
    # The home goes first and whole, so a space in it does not split the path.
    if prefix := _home_prefix():
        value = value.replace(prefix, "~/")
    return _PATH_IN_TEXT.sub(_shown_match, value)


def _home_prefix() -> str:
    """The home directory with its last ``/``; empty when there is none to shorten."""
    try:
        home = Path.home()
    except RuntimeError:
        return ""
    return "" if home == Path(home.anchor) else f"{home}{os.sep}"


def _shown_command(line: str) -> str:
    """A command line as :func:`shown_record` shows a text, and still safe to copy.

    A shell expands ``~/`` only outside quotes. A name that is left alone and starts with
    ``-`` would be read as an option, and zsh reads ``=ls`` as the path of ``ls``.
    """
    line = _FILE_HOST.sub("", line)
    if prefix := _home_prefix():
        line = re.sub(rf"(?<!\S)(\$?'){re.escape(prefix)}", r"~/\1", line).replace(prefix, "~/")

    def shown(match: re.Match[str]) -> str:
        name = _shown_match(match)
        return f"./{name}" if name.startswith(("-", "=")) else name

    return _PATH_IN_TEXT.sub(shown, line)


def shown_manifest(manifest: dict[str, Any], *, full: bool) -> dict[str, Any]:
    """*manifest* with ``metadata.finalization_error`` as :data:`WITHHELD_REASON`.

    Returns a copy when it changes something: what is stored never does.
    """
    metadata = manifest.get("metadata")
    if full or not isinstance(metadata, dict) or FINALIZATION_ERROR_KEY not in metadata:
        return manifest
    return {**manifest, "metadata": {**metadata, FINALIZATION_ERROR_KEY: WITHHELD_REASON}}


def shown_manifest_text(text: str, *, full: bool) -> str:
    """The text of a ``capsule.yaml`` as :func:`shown_manifest` shows its content.

    Only the reason is replaced where NovaFabric's own layout allows it. A manifest in
    another layout is written again; one that is cut or damaged ends before the reason.
    """
    if full:
        return text
    fixed = rf"\1{FINALIZATION_ERROR_KEY}: {WITHHELD_REASON}"
    replaced = _REASON_IN_TEXT.sub(fixed, text)
    try:
        manifest = _bounded_yaml.safe_load_capsule(text)
    except (yaml.YAMLError, ValueError, RecursionError):
        # What is left of the key is in a layout whose end cannot be found.
        rest = _REASON_IN_TEXT.sub(lambda m: "\0" * len(m.group()), text)
        left = rest.find(FINALIZATION_ERROR_KEY)
        if left < 0:
            return replaced
        return _REASON_IN_TEXT.sub(fixed, text[: text.rfind("\n", 0, left) + 1])
    if not isinstance(manifest, dict):
        return text
    shown = shown_manifest(manifest, full=False)
    if shown is manifest:
        return text
    try:
        if _bounded_yaml.safe_load_capsule(replaced) == shown:
            return replaced
    except (yaml.YAMLError, ValueError, RecursionError):
        pass
    return _fast_yaml.dump(shown)


def shown_bundle(
    evidence: Sequence[tuple[str, bytes]], hidden: Mapping[str, int]
) -> tuple[list[tuple[str, bytes]], str]:
    """An audit bundle's files for a caller below ``admin``, and the note about them.

    *evidence* is ``(capsules/<id>/<file>, bytes)`` and *hidden* the number of hidden
    files already left out of each capsule. The note is empty when nothing is lacking.
    """
    shown = dict(evidence)
    masked: dict[str, bool] = {}  # capsule id -> its envelope was left out too
    for name, data in evidence:
        _, run, rel = name.split("/", 2)
        if rel != "capsule.yaml":
            continue
        text = data.decode("utf-8", errors="surrogateescape")
        new = shown_manifest_text(text, full=False)
        if new != text:
            shown[name] = new.encode("utf-8", errors="surrogateescape")
            masked[run] = shown.pop(f"capsules/{run}/{SEAL_ENVELOPE}", None) is not None
    lines = [
        f"capsules/{run}: {line}"
        for run in sorted({*hidden, *masked})
        for line in left_out_lines(
            hidden.get(run, 0), manifest_masked=run in masked, envelope=masked.get(run, False)
        )
    ]
    if not lines:
        return list(shown.items()), ""
    head = (
        "This bundle is not complete: it was made for a caller without the admin scope.\n"
        "An admin token, or `nova audit bundle` on the server's host, gives what is left out."
    )
    return list(shown.items()), "\n".join([head, "", *lines, ""])


def _shown_match(match: re.Match[str]) -> str:
    path = match.group()
    return path if path.startswith(_ROUTE_PREFIXES) else shown_path(path, full=False)
