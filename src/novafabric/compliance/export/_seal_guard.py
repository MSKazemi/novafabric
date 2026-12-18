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
"""Fail-closed seal check shared by the exporters that list a seal as a control.

:func:`capsule_seal_verifies` answers ``False`` both for a capsule that was never
sealed and for one whose ``.seal`` exists but no longer verifies. An exporter that
only asked that Boolean treated a sealed-then-edited capsule as merely unsealed and
rendered the edited bytes as ordinary evidence. This guard asks the tri-state
:func:`capsule_seal_status` instead:

* ``absent``  — never sealed: the export proceeds and stays visibly unsigned;
* ``valid``   — the bytes the seal names are unchanged since sealing: the export
  may list the seal (it does not say who signed them);
* ``invalid`` — a seal is present and fails: :class:`CapsuleSealInvalidError` is
  raised, so no document is built from bytes the seal contradicts.

A document that claims *log* tamper-evidence needs more than ``valid``: a seal made
without ``evidence_digests`` signs the manifest only, and a stream added after sealing
is not named by the seal, so neither can detect a change to the evidence streams.
:func:`seal_for_log_claims` separates that ``unbound`` case from the others.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Literal

from novafabric.trust.novaseal.capsule_verify import capsule_seal_verdict

from .provenance import CAPSULE_REF_FILES


class CapsuleSealInvalidError(ValueError):
    """A capsule carries a ``.seal`` that fails verification; refuse to export it."""

    def __init__(self, capsule_dir: Path, reason: str = "seal_failed") -> None:
        self.capsule_dir = capsule_dir
        #: A :data:`~novafabric.trust.novaseal.capsule_verify.SEAL_REASONS` code.
        self.reason = reason
        super().__init__(
            f"{capsule_dir}: the capsule carries a .seal that failed seal verification "
            f"(reason: {reason}); refusing to export evidence from it — "
            f"run `nova verify {capsule_dir}` for the details"
        )


class CapsuleSealRequiredError(CapsuleSealInvalidError):
    """The caller asked for a seal (``require_seal``) and the capsule carries no ``.seal``.

    A subclass, so every route that already turns :class:`CapsuleSealInvalidError` into an
    exit 2 or an HTTP 409 does the same for this refusal.
    """

    def __init__(self, capsule_dir: Path) -> None:
        ValueError.__init__(
            self,
            f"{capsule_dir}: the capsule has no .seal and a seal was required; refusing to "
            "export evidence from it — seal it first, or export without the seal requirement",
        )
        self.capsule_dir = capsule_dir
        self.reason = "absent"

    def client_text(self, *, tail: str) -> str:
        """The one-line refusal an HTTP route returns: names the capsule, never its path."""
        return f"capsule {self.capsule_dir.name}: no .seal and a seal was required; {tail}"


def seal_is_valid_or_refuse(capsule_dir: Path, *, require: bool = False) -> bool:
    """``True`` for a valid seal, ``False`` for none; raise for a broken one.

    With *require*, a capsule that carries no ``.seal`` raises :class:`CapsuleSealRequiredError`
    instead of answering ``False``. A seal that verifies but does not bind the evidence streams
    still answers ``False``: it exists, so it is not refused.
    """
    verdict = capsule_seal_verdict(capsule_dir)
    if verdict.coverage == "invalid":
        raise CapsuleSealInvalidError(capsule_dir, verdict.reason)
    if require and verdict.coverage == "absent":
        raise CapsuleSealRequiredError(capsule_dir)
    return verdict.coverage == "bound"


def all_seals_valid_or_refuse(capsule_dirs: Iterable[Path]) -> bool:
    """``True`` only if every capsule holds a valid seal; raise if *any* seal is broken.

    Every directory is checked before the answer is given, so one unsealed capsule
    cannot hide a broken seal in another.
    """
    results = [seal_is_valid_or_refuse(d) for d in capsule_dirs]
    return all(results)


LogSealState = Literal["absent", "bound", "unbound"]


def seal_for_log_claims(capsule_dir: Path) -> LogSealState:
    """What a seal can honestly say about the capsule's evidence streams.

    * ``"absent"`` — never sealed;
    * ``"bound"`` — a valid seal that also names every file a capsule reference
      digests (:data:`CAPSULE_REF_FILES`), so a change to any of them is detectable;
    * ``"unbound"`` — a valid seal that does not bind those streams (it predates
      evidence digests, or a digested stream was added after sealing). Nothing it
      vouches for was changed, so the export is not refused, but it must not claim
      the logs are tamper-evident.

    Raises :class:`CapsuleSealInvalidError` for a seal that fails verification.

    The capsule is verified **once** (:func:`capsule_seal_verdict`). Asking twice, bare
    and then with the files to cover, let a capsule edited in between turn a seal that
    had just stopped verifying into ``"unbound"``.
    """
    verdict = capsule_seal_verdict(capsule_dir, must_cover=CAPSULE_REF_FILES)
    if verdict.coverage == "invalid":
        raise CapsuleSealInvalidError(capsule_dir, verdict.reason)
    return verdict.coverage
