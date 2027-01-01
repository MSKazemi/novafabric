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
"""How ``nova serve`` writes a hidden file's name for a caller below ``admin``.

A verdict has to stay what it is: a list keeps its length, and a warning about a file
stays a warning. So a hidden name is replaced, not dropped, by a numbered placeholder
that keeps the folders above it (``inputs/(hidden file 1)``).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import replace
from typing import Any, Final

from novafabric.capsule._unseal import UnsealState
from novafabric.compliance.export._left_out import is_hidden
from novafabric.evidence.bundle import seal_notes_of
from novafabric.evidence.bundle_verify import BundleSignatureReport
from novafabric.trust.novaseal.capsule_verify import (
    CapsuleVerification,
    capture_tampered_error,
    special_entry_errors,
)

__all__ = [
    "HiddenNames",
    "assurance_below_admin",
    "bundle_verify_below_admin",
    "cut_line",
    "run_detail_below_admin",
    "run_verify_below_admin",
    "seal_finding_below_admin",
    "unseal_state_below_admin",
]

#: A name that starts with a dot, inside free text. A dot after a word ends a sentence
#: or starts a suffix; ``./`` and ``../`` are no names.
_HIDDEN_IN_TEXT: Final = re.compile(r"""(?:^|(?<=[\s/'"`(\[{=:,]))\.(?!\.?(?:/|$))""")
#: The folder NovaFabric renames a seal to (``capsule/_unseal.py``).
_KEPT_SEAL: Final = r"\.seal\.unsealed-\d{8}T\d{6}Z(?:-\d+)?"
#: What NovaFabric itself writes with a leading dot, where a name begins: the seal
#: folder, a seal it renamed away, and two messages about the seal folder. Any other
#: ``.seal…`` name, or one further down a path, is hidden like the rest.
_OWN_IN_TEXT: Final = re.compile(
    r"""(?<![^\s'"(])(?:\.seal/|\.seal (?=is not a directory|holds no manifest\.dsse)"""
    rf"""|{_KEPT_SEAL}(?=/?(?:[\s,'"]|$)))"""
)
#: What a failed check starts with; kept when the rest of its line is cut.
_CHECKS: Final = frozenset(
    {
        "artifact missing",
        "artifact modified",
        "bad signature",
        "duplicate archive member",
        "file not in manifest",
        "members",
        "signer is not a trusted key",
        "subject",
        "unsigned attestation",
    }
)
_NOTE_CUT: Final = "The recorded note names a hidden file, shown to admin only."


def cut_line(line: str, capsules: Iterable[str] = ()) -> str:
    """*line* as it is, or without its detail when that names a hidden file.

    For text whose file names are not known: a name may hold spaces or commas, so no
    part of the detail is kept. *capsules* are the capsule folders of a bundle, whose
    own ``.seal/`` is not hidden.
    """
    # ``'.'`` is how a message writes the capsule folder itself.
    rest = line.replace("'.'", "")
    for capsule in capsules:
        if capsule:
            rest = rest.replace(f"{capsule}.seal/", capsule)
    rest = _OWN_IN_TEXT.sub(lambda m: "seal/" if m.group().endswith("/") else "seal", rest)
    if not _HIDDEN_IN_TEXT.search(rest):
        return line
    check, separator, _ = line.partition(": ")
    if separator and check in _CHECKS:
        return f"{check}: details name a hidden file, shown to admin only"
    return "A check failed on a hidden file, shown to admin only"


class HiddenNames:
    """The placeholders of one response: the same hidden file, the same one."""

    def __init__(self) -> None:
        self._shown: dict[str, str] = {}

    def capsule_file(self, path: str) -> str:
        """The capsule-relative *path* as it is shown (``.seal/`` is not hidden)."""
        if not is_hidden(path):
            return path
        parts = path.split("/")
        first = 1 if len(parts) > 1 and parts[0] == ".seal" else 0
        at = next(i for i in range(first, len(parts)) if parts[i].startswith("."))
        return self._shown.setdefault(
            path, "/".join([*parts[:at], f"(hidden file {len(self._shown) + 1})"])
        )

    def member(self, name: str, copies: Iterable[str]) -> str:
        """The bundle member *name* as it is shown; *copies* are its capsule folders."""
        root = next((copy for copy in copies if copy and name.startswith(copy)), "")
        return root + self.capsule_file(name[len(root) :])

    def line(self, line: str, names: Collection[str]) -> str:
        """*line*, a message about capsule files, with the hidden ones of *names* replaced."""
        # The longest first: one hidden name can be the start of another.
        for name in sorted(names, key=len, reverse=True):
            if is_hidden(name):
                line = self._replace(line, name)
        return cut_line(line)

    def _replace(self, line: str, name: str) -> str:
        # Only where a name begins: ".env" is also the end of "prod.env".
        return re.sub(
            rf"""(?<![^\s'"]){re.escape(name)}""", lambda _: self.capsule_file(name), line
        )

    def seal_notes(self, predicates: Sequence[Mapping[str, Any]]) -> list[str]:
        """The notes of the run statements *predicates*, hidden files unnamed."""
        notes: list[str] = []
        for predicate in predicates:
            records = predicate.get("not_covered_by_seal")
            if isinstance(records, list):
                shown = [
                    {**r, "path": self.capsule_file(str(r.get("path")))}
                    if isinstance(r, dict)
                    else r
                    for r in records
                ]
                predicate = {**predicate, "not_covered_by_seal": shown}
            notes.extend(seal_notes_of(predicate))
        return notes


def bundle_verify_below_admin(
    fields: dict[str, Any], signatures: BundleSignatureReport
) -> dict[str, Any]:
    """The bundle fields of ``…/evidence/{id}/verify`` without a hidden file's name."""
    hidden = HiddenNames()
    return {
        **fields,
        "seal_notes": hidden.seal_notes(signatures.run_predicates),
        "unsigned_members": [
            hidden.member(name, signatures.capsule_copies)
            for name in fields["unsigned_members"]
        ],
    }


def assurance_below_admin(body: dict[str, Any]) -> dict[str, Any]:
    """The ``GET /api/assure/{run_id}`` report without a hidden file's name."""
    hidden = HiddenNames()
    return {
        **body,
        "not_covered_by_seal": [hidden.capsule_file(p) for p in body["not_covered_by_seal"]],
        "integrity_detail": [cut_line(line) for line in body["integrity_detail"]],
        "completeness_detail": [cut_line(line) for line in body["completeness_detail"]],
    }


def run_detail_below_admin(body: dict[str, Any]) -> dict[str, Any]:
    """The ``GET /api/runs/{run_id}`` body whose file listings name no hidden file.

    Only ``inputs`` and ``outputs``, which the server lists from the folders. The
    run's own records stay as captured.
    """
    hidden = HiddenNames()
    listed = {
        folder: [
            {
                **entry,
                "name": hidden.capsule_file(f"{folder}/{entry['name']}").removeprefix(
                    f"{folder}/"
                ),
            }
            for entry in body[folder]
        ]
        for folder in ("inputs", "outputs")
    }
    return {**body, **listed}


def unseal_state_below_admin(state: UnsealState) -> UnsealState:
    """*state* without a hidden file's name in its kept seals, reason or command."""
    hidden = HiddenNames()
    unexplained = tuple(
        name if re.fullmatch(_KEPT_SEAL, name) else hidden.capsule_file(name)
        for name in state.unexplained
    )
    event = state.event
    if event is not None:
        event = event.model_copy(
            update={
                key: _NOTE_CUT
                for key, value in (("reason", event.reason), ("command", event.command))
                if cut_line(value) != value
            }
        )
    return replace(state, event=event, unexplained=unexplained)


def seal_finding_below_admin(finding: str, kept: Collection[str]) -> str:
    """The removed-seal *finding* of a capsule whose kept seal folders are *kept*."""
    return HiddenNames().line(
        finding, [name for name in kept if not re.fullmatch(_KEPT_SEAL, name)]
    )


def run_verify_below_admin(
    body: dict[str, Any], report: CapsuleVerification
) -> dict[str, Any]:
    """The ``POST /api/runs/{run_id}/verify`` body without a hidden file's name.

    Only what comes from the capsule is rewritten: the seal checks' own messages name
    the server's files, which the route shortens separately.
    """
    hidden = HiddenNames()
    binding = report.binding
    names = {
        *binding.unlisted,
        *binding.mismatched,
        *binding.missing,
        *binding.unsealed_refs,
        *binding.unsealed_manifests,
        *(entry.rpartition(" (")[0] for entry in report.special_entries),
    }
    of_capsule = {
        *binding.failure_reasons(),
        *special_entry_errors(report.special_entries),
    }
    shown = dict(body)
    for key in ("not_covered_by_seal", "unsealed_refs", "unsealed_manifests"):
        if shown.get(key) is not None:
            shown[key] = [hidden.capsule_file(path) for path in shown[key]]
    shown["special_entries"] = [
        f"{hidden.capsule_file(path)} ({kind}"
        for path, _, kind in (e.rpartition(" (") for e in report.special_entries)
    ]
    tamper = report.capture_tampered
    rewrite = {line: hidden.line(line, names) for line in of_capsule}
    if tamper is not None and cut_line(tamper) != tamper:
        shown["capture_tampered"] = _NOTE_CUT
        rewrite[capture_tampered_error(tamper)] = capture_tampered_error(None)
    for key in ("errors", "binding_errors"):
        shown[key] = [rewrite.get(line, line) for line in shown[key]]
    return shown
