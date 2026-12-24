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

Every export reads a capsule through this module. A **transport or attestation**
format (bundle, blob, crate, manifest, pack) refuses, and no flag waives it:

* a sealed file that no longer matches its digest refuses the export;
* a file the seal does not cover (added after sealing) is left out
  (:func:`sealed_view`, :func:`files_outside_seal`), never exported as sealed;
* a seal made before per-file digests is accepted and said to be one.

A **regulatory report** (annex IV, NIS2, HIPAA proof, EU AI Act log) is still
written, because a filing deadline does not wait: :func:`report_view` gives it a
``seal_status`` to carry and the reader labels what it affects unverifiable.

The seal is verified against the same ``novaseal.yaml`` profile ``nova verify``
loads, so a pinned signer CA applies to every export. An absent profile pins
nothing.
"""

from __future__ import annotations

import functools
import hashlib
import inspect
import tempfile
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TypeVar

from novafabric._capsule_fs import CapsuleEntryError, copy_capsule_tree, open_capsule_file
from novafabric._capsule_incomplete import (
    CAPTURE_INCOMPLETE_REASON,
    holds_unredacted_streams,
    incomplete_capsule_kind,
    record_incomplete_reason,
    unredacted_capsule_message,
)
from novafabric.trust.ledger._anchor import anchor_outputs_outside_seal
from novafabric.trust.novaseal.capsule_verify import (
    FILES_NOT_COVERED,
    PRE_DIGEST_SEAL_NOTE,
    SealVerdict,
    capsule_digest_binding,
    capsule_seal_verdict,
    files_not_covered,
    named_files,
    seal_predates_file_digests,
    uncovered_files,
)
from novafabric.trust.novaseal.config import seal_config_problem
from novafabric.trust.novaseal.removed_seal import (
    CANNOT_TELL_SEALED,
    CONFIG_NOT_USABLE,
    removed_seal_not_checked,
)

from .models import CompletenessSummaryEntry
from .provenance import CAPSULE_REF_FILES, EvidenceSource

if TYPE_CHECKING:
    from novafabric.trust.novaseal.removed_seal import ConfiguredLog


class CapsuleSealInvalidError(ValueError):
    """A capsule carries a ``.seal`` that fails verification; refuse to export it."""

    def __init__(self, capsule_dir: Path, reason: str = "seal_failed", detail: str = "") -> None:
        self.capsule_dir = capsule_dir
        self.detail = detail
        #: A :data:`~novafabric.trust.novaseal.capsule_verify.SEAL_REASONS` code.
        self.reason = reason
        if detail == CANNOT_TELL_SEALED:
            problem = detail.rstrip(".")
        elif reason == "seal_removed":
            problem = "the capsule's .seal was removed and no record explains it"
        elif reason == "seal_config_unusable":
            problem = f"its seal could not be checked, the NovaSeal configuration failed: {detail}"
        else:
            problem = "the capsule carries a .seal that failed seal verification"
        super().__init__(
            f"{capsule_dir}: {problem} "
            f"(reason: {reason}); refusing to export evidence from it — "
            f"run `nova verify {capsule_dir}` to list the problem. The capsule's files "
            "stay readable in that directory."
        )


class CapsuleUnredactedError(CapsuleSealInvalidError):
    """The capture stopped before finalize redacted the streams: nothing is exported from it.

    A subclass, so every route that turns :class:`CapsuleSealInvalidError` into a refusal
    does the same here. ``nova doctor --recover`` redacts the streams; then the capsule can
    be read (it stays incomplete and unsealed).
    """

    def __init__(self, capsule_dir: Path) -> None:
        ValueError.__init__(
            self,
            f"{capsule_dir}: {unredacted_capsule_message('this export')} "
            "The capsule's files stay readable in that directory, to their owner.",
        )
        self.capsule_dir = capsule_dir
        self.reason = "unredacted"

    def client_text(self, *, tail: str) -> str:
        """The one-line refusal an HTTP route returns: names the capsule, never its path."""
        return (
            f"capsule {self.capsule_dir.name}: its capture stopped before it was redacted; {tail}"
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


class StrictCoverageError(ValueError):
    """``--strict``: the capsule holds something its seal does not cover.

    Not a :class:`CapsuleSealInvalidError`: the seal verifies, so this exits ``1``, as
    ``nova verify --strict`` does on the same capsule.
    """

    def __init__(self, capsule_dir: Path, gap: str, *, attesting: bool = False) -> None:
        head = "" if attesting else "--strict: "
        tail = (
            "Nothing written or signed: an attestation speaks for the whole capsule."
            if attesting
            else "Nothing written; without --strict the export leaves them out and says so."
        )
        super().__init__(
            f"{capsule_dir}: {head}the capsule holds files the seal does not cover "
            f"({FILES_NOT_COVERED}) {gap}. {tail}"
        )


def refuse_uncovered(capsule_dir: Path, *, attesting: bool = False) -> None:
    """The ``--strict`` rule: refuse any file the seal does not cover.

    A broken or edited seal is refused first, as without ``--strict``. Signed evidence
    attestations follow the same rule with no flag to relax it; *attesting* words the
    refusal for them and passes over the files an anchor writes, which they never read.
    """
    seal_is_valid_or_refuse(capsule_dir)
    binding = capsule_digest_binding(capsule_dir)
    if binding is None:  # never sealed: --require-seal is the rule for that
        return
    if not binding.digests_present:
        raise StrictCoverageError(capsule_dir, f"— {PRE_DIGEST_SEAL_NOTE}", attesting=attesting)
    exempt = anchor_outputs_outside_seal(capsule_dir) if attesting else frozenset()
    gap = sorted(files_not_covered(binding) - exempt)
    if gap:
        raise StrictCoverageError(capsule_dir, named_files(gap), attesting=attesting)


def _load_profile() -> Any:
    from novafabric.trust.novaseal.config import load_signing_profile  # noqa: PLC0415

    return load_signing_profile()


def _verdict(
    capsule_dir: Path,
    must_cover: Sequence[str] = (),
    profile_loader: Callable[[], Any] | None = None,
    run_log: ConfiguredLog | None = None,
) -> SealVerdict:
    verdict = capsule_seal_verdict(
        capsule_dir, must_cover=must_cover, profile_loader=profile_loader or _load_profile
    )
    if verdict.coverage != "absent":
        return verdict
    # As `nova verify`: a seal kept or logged that no record explains was not "never there".
    from novafabric.trust.novaseal.removed_seal import (  # noqa: PLC0415
        removed_seal_finding_here,
        unexplained_seal_finding,
    )

    finding = unexplained_seal_finding(capsule_dir) or removed_seal_finding_here(
        capsule_dir, run_log
    )
    return verdict if finding is None else SealVerdict("invalid", "seal_removed", finding)


def seal_verdict(
    capsule_dir: Path,
    must_cover: Sequence[str] = (),
    *,
    profile_loader: Callable[[], Any] | None = None,
    run_log: ConfiguredLog | None = None,
) -> SealVerdict:
    """The verdict every export acts on, for a caller that words its own refusal."""
    return _verdict(capsule_dir, must_cover, profile_loader, run_log)


def broken_seal(capsule_dir: Path) -> ReportSeal:
    """``invalid`` or ``digest_mismatch`` for a seal that does not verify; else empty."""
    verdict = _verdict(capsule_dir)
    if verdict.coverage != "invalid":
        return ReportSeal()
    binding = capsule_digest_binding(capsule_dir)
    changed = binding is not None and binding.digests_present and (
        binding.mismatched or binding.missing
    )
    return ReportSeal("digest_mismatch" if changed else "invalid", verdict.reason)


def seal_is_valid_or_refuse(
    capsule_dir: Path, *, require: bool = False, must_cover: Sequence[str] = ()
) -> bool:
    """``True`` for a valid seal, ``False`` for none; raise for a broken one.

    With *require*, a capsule that carries no ``.seal`` raises :class:`CapsuleSealRequiredError`
    instead of answering ``False``. A seal that verifies but does not name every *must_cover*
    file answers ``False``: it exists, so it is not refused. A NovaSeal configuration that
    is there and cannot be used refuses too: neither a seal nor its removal can be checked.
    """
    if holds_unredacted_streams(capsule_dir):
        raise CapsuleUnredactedError(capsule_dir)
    verdict = _verdict(capsule_dir, must_cover)
    if verdict.reason == "verification_error" or (
        verdict.coverage == "absent" and removed_seal_not_checked(capsule_dir) == CONFIG_NOT_USABLE
    ):
        problem = seal_config_problem()
        if problem is not None:
            raise CapsuleSealInvalidError(capsule_dir, "seal_config_unusable", problem)
    if verdict.coverage == "invalid":
        raise CapsuleSealInvalidError(capsule_dir, verdict.reason, verdict.detail)
    if require and verdict.coverage == "absent":
        raise CapsuleSealRequiredError(capsule_dir)
    return verdict.coverage == "bound"


@dataclass(frozen=True)
class ExcludedFile:
    """A capsule file the seal does not cover, so an export leaves it out."""

    path: str
    sha256: str

    def as_record(self) -> dict[str, str]:
        return {"path": self.path, "sha256": self.sha256, "reason": EXCLUDED_REASON}


#: Why an export left a file out, as recorded beside it.
EXCLUDED_REASON = "added after sealing; not exported"
_OPERATION = "an export"

#: What the running command left out or could not cover, for the CLI to say once.
_NOTES: ContextVar[list[str] | None] = ContextVar("nova_export_notes", default=None)


def add_export_note(text: str) -> None:
    notes = _NOTES.get()
    if notes is not None and text not in notes:
        notes.append(text)


@contextmanager
def collect_export_notes() -> Iterator[list[str]]:
    """The notes exports make while this block runs."""
    notes: list[str] = []
    token = _NOTES.set(notes)
    try:
        yield notes
    finally:
        _NOTES.reset(token)


def files_outside_seal(capsule_dir: Path) -> tuple[ExcludedFile, ...]:
    """The regular files of *capsule_dir* its seal does not cover, with their digests.

    Empty for an unsealed capsule and for a seal that names no file. An edited sealed
    file is not among the exports' concern here: the gate has refused it already.
    """
    return tuple(
        ExcludedFile(name, _streamed_digest(capsule_dir, name))
        for name in uncovered_files(capsule_dir)
        if (capsule_dir / name).is_file()
    )


def _streamed_digest(capsule_dir: Path, name: str) -> str:
    """``sha256:<hex>`` of capsule file *name*, never held whole: it may be any size."""
    digest = hashlib.sha256()
    with open_capsule_file(capsule_dir, name, operation=_OPERATION) as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def note_seal_limits(capsule_dir: Path, excluded: Sequence[ExcludedFile], *, run: str) -> None:
    """Record for the CLI what an export of *capsule_dir* leaves out or cannot cover."""
    if excluded:
        add_export_note(
            f"{run}: not exported, not covered by the seal "
            f"{named_files([f.path for f in excluded])}"
        )
    if seal_predates_file_digests(capsule_dir):
        add_export_note(f"{run}: {PRE_DIGEST_SEAL_NOTE}")


@contextmanager
def sealed_view(capsule_dir: Path) -> Iterator[Path]:
    """The capsule as its seal covers it: refuse a broken seal, hide what it omits.

    Yields *capsule_dir* itself when the seal omits nothing, else a temporary copy
    without the omitted files. A path that is no directory, or is a link, is yielded
    unchanged for the exporter to refuse in its own words.
    """
    if not capsule_dir.is_dir():
        yield capsule_dir
        return
    seal_is_valid_or_refuse(capsule_dir)
    excluded = files_outside_seal(capsule_dir)
    note_seal_limits(capsule_dir, excluded, run=capsule_dir.resolve().name)
    with _without(capsule_dir, [item.path for item in excluded]) as view:
        yield view


@contextmanager
def _without(capsule_dir: Path, names: Sequence[str]) -> Iterator[Path]:
    """*capsule_dir*, or a temporary copy of it without the files *names*."""
    if not names or capsule_dir.is_symlink():
        yield capsule_dir
        return
    with tempfile.TemporaryDirectory(prefix="nova-sealed-") as raw:
        source = capsule_dir.resolve()
        view = Path(raw) / source.name
        copy_capsule_tree(source, view, operation=_OPERATION, skip=frozenset(names))
        yield view


@dataclass(frozen=True)
class ReportSeal:
    """What a regulatory report says about the seal of the capsule it was read from."""

    status: Literal["invalid", "digest_mismatch", "not_covered"] | None = None
    reason: str | None = None

    @property
    def broken(self) -> bool:
        """Nothing read from the capsule is capsule_verified."""
        return self.status in ("invalid", "digest_mismatch")

    def fields(self) -> dict[str, str]:
        if self.status is None:
            return {}
        return {"seal_status": self.status, "seal_reason": self.reason or ""}

    def marker(self) -> dict[str, str]:
        """What marks one value read over a broken seal (:class:`UnverifiedMarker`)."""
        return {
            "evidence_source": "unverifiable",
            "reason": f"the capsule's .seal failed verification (reason: {self.reason})",
        }


@contextmanager
def report_view(capsule_dir: Path) -> Iterator[tuple[Path, ReportSeal]]:
    """The capsule a regulatory report reads, and what it must say about its seal.

    Never refuses (ADR-0197 I-2). A file added after sealing is not read, as in
    every export. A changed file is read, and the report says it is unverifiable.
    """
    if not capsule_dir.is_dir():
        yield capsule_dir, ReportSeal()
        return
    verdict = _verdict(capsule_dir)
    binding = None if verdict.coverage == "absent" else capsule_digest_binding(capsule_dir)
    added = sorted((*binding.unlisted, *binding.unsealed_refs)) if binding else []
    seal = ReportSeal()
    if verdict.coverage == "invalid":
        seal = broken_seal(capsule_dir)
    elif added:
        # A count, never the names: seal_reason carries nothing read from the capsule.
        seal = ReportSeal("not_covered", f"{len(added)} file(s) added after sealing were not read")
    elif binding is not None and seal_predates_file_digests(capsule_dir):
        seal = ReportSeal("not_covered", PRE_DIGEST_SEAL_NOTE)
    if seal.status is not None:
        unverified = "; values read from this capsule are unverifiable" if seal.broken else ""
        names = f" {named_files(added)}" if seal.status == "not_covered" and added else ""
        add_export_note(
            f"{capsule_dir.resolve().name}: seal_status {seal.status} ({seal.reason})"
            f"{names}{unverified}"
        )
    view = _without(capsule_dir, [name for name in added if (capsule_dir / name).is_file()])
    try:
        path = view.__enter__()
    except (CapsuleEntryError, OSError):
        # A capsule that cannot be copied (a link in it) is read in place; the
        # readers refuse what they never follow. Never when that would read files
        # added after sealing as part of a seal that verifies.
        if added and not seal.broken:
            raise
        view, path = _without(capsule_dir, []), capsule_dir
        view.__enter__()
    try:
        yield path, seal
    finally:
        view.__exit__(None, None, None)


def capture_incomplete_reason(capsule_dir: Path) -> str | None:
    """Why nothing read from *capsule_dir* can be reported complete, or None."""
    return None if incomplete_capsule_kind(capsule_dir) is None else CAPTURE_INCOMPLETE_REASON


def partial_if_capture_incomplete(
    entries: list[CompletenessSummaryEntry], capsule_dir: Path
) -> list[CompletenessSummaryEntry]:
    """Rows read from a capsule whose record is not whole are at most ``partial``, and say why.

    An ``operator_asserted`` row is not read from the capsule, and a ``missing`` row
    already claims nothing.
    """
    reason = record_incomplete_reason(capsule_dir)
    if reason is None:
        return entries
    return [
        entry
        if entry.evidence_source is EvidenceSource.operator_asserted or entry.status == "missing"
        else entry.model_copy(update={"status": "partial", "reason": f"{entry.reason}; {reason}"})
        for entry in entries
    ]


def unverifiable_before_file_digests(
    entries: list[CompletenessSummaryEntry],
    capsule_dir: Path,
    rows_from_other_files: Collection[str],
) -> list[CompletenessSummaryEntry]:
    """A seal made before per-file digests checks ``capsule.yaml`` and nothing else.

    The rows named in *rows_from_other_files* were read from other files, so under
    such a seal they are ``unverifiable``. Every other capsule keeps its labels.
    """
    if not seal_predates_file_digests(capsule_dir):
        return entries
    demoted = {"evidence_source": EvidenceSource.unverifiable, "evidence_ref": None}
    return [
        entry.model_copy(
            update={**demoted, "reason": f"{PRE_DIGEST_SEAL_NOTE}; {entry.reason}"}
        )
        if entry.field_name in rows_from_other_files
        and entry.evidence_source is EvidenceSource.capsule_verified
        else entry
        for entry in entries
    ]


_F = TypeVar("_F", bound=Callable[..., Any])


def sealed_export(argument: str = "capsule_dir") -> Callable[[_F], _F]:
    """Run an export function on the :func:`sealed_view` of its *argument*.

    For a function whose result holds no reference into the directory it read.
    """

    def decorate(func: _F) -> _F:
        signature = inspect.signature(func)

        @functools.wraps(func)
        def inner(*args: Any, **kwargs: Any) -> Any:
            bound = signature.bind(*args, **kwargs)
            given = bound.arguments.get(argument)
            if given is None:
                return func(*args, **kwargs)
            with sealed_view(Path(given)) as view:
                bound.arguments[argument] = view if isinstance(given, Path) else str(view)
                return func(*bound.args, **bound.kwargs)

        return inner  # type: ignore[return-value]

    return decorate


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
    verdict = _verdict(capsule_dir, CAPSULE_REF_FILES)
    if verdict.coverage == "invalid":
        raise CapsuleSealInvalidError(capsule_dir, verdict.reason, verdict.detail)
    return verdict.coverage
