"""Outcome equivalence of a mocked replay with the run it replays (ADR-0321).

A replay's ``status`` says how the replayed *process* ended. It does not say
whether the replay reproduced the recorded run: a replay that repeated a side
effect or called a live service can exit 0, and a faithful replay of a run that
failed exits non-zero. The ``fidelity`` block answers the second question by
comparing the replay with what the capsule recorded:

* ``exit_code`` -- the replayed exit code against ``capsule.yaml: exit_code``;
* ``stdout_normalized_sha256`` -- the replayed stdout against
  ``outputs/stdout.txt`` after the declared volatile-token rule set
  (``replay/_normalize.py``, ``volatile-ids/1``: RFC 4122 UUIDs). Required;
* ``stdout_sha256`` / ``stderr_sha256`` -- the replayed output streams against
  ``outputs/stdout.txt`` / ``outputs/stderr.txt``, byte for byte. Both are
  **advisory**: compared and reported (``advisory: true``) but they never decide
  the verdict -- stdout because a workload prints ids it generates (the
  normalised check decides), stderr because workloads write timestamped logs
  there by convention (owner decision 2026-11-19, ADR-0321);
* ``file_effects`` -- every file the recorded workload wrote
  (``file-effects.json``, ``capture/file_effects.py``) that the replay wrote
  again must hold, after the replay, the content it held after the recording: a
  replay that appends to the file again or writes something else diverges.
  Required, and every recorded effect must be compared: a file the replay did
  not write (a served tool's included), or no usable record, is ``null``.
  Temporaries (written, then observed removed or renamed) are listed as excluded;
* ``file_writes_not_recorded`` -- files only the replay wrote or removed, listed
  by path; advisory (such names are often volatile);
* ``model_request_content`` -- the model and messages of each served request
  against the recorded ones (``_request_compare.py``). Responses are served by
  position, so a changed prompt does not change them: a changed request is also
  the divergence ``model_request_mismatch``, and one that could not be compared
  is ``null``, never ``faithful``. Advisory under ``--allow-request-changes``;
* ``model_call_sequence`` / ``tool_call_sequence`` -- the calls the replay
  served, in the order it served them, against the recorded order. Model calls
  are compared in strict order; tool calls in strict order *across* model turns
  but as a multiset *within* one (the calls between two consecutive model calls,
  which answer one model response and may run in parallel); recorded turns come
  from the records' ``started_at`` (``comparison: per-model-turn-multiset``), and
  without usable timestamps the order is strict (``comparison: strict-order``);
* ``divergence`` -- the replay contract's divergence state (ADR-0300);
* ``live_calls`` -- calls the replay reported going live or could not intercept;
* ``tool_result_echo`` -- the report-only echo check (ADR-0306 D10);
* ``undeclared_tool_calls`` -- only when a served model reply asks for a function
  the capsule holds no result for. **Advisory**: whether it then ran (live)
  cannot be observed, so the check is ``null`` and names the functions;
* ``observation`` -- the launched program is a Python interpreter the replay can
  hook, and that process reported its observers installed
  (``_launched_program.py``). Required;
* ``network_coverage`` -- only when the network observation coverage is not
  ``complete``, and then ``null``: a live call could have been made without being
  counted, so the verdict cannot be ``faithful``. Required;
* ``outcome_evidence`` -- something beyond the exit code was compared: recorded
  stdout, the content of a recorded file the replay wrote again, or a served
  call. Required. The content of an empty file is not such evidence.

Only ``stdout_normalized_sha256`` is normalised, and only by the versioned rule
set the result names in ``normalization``; a timestamp the workload prints still
makes its replay ``diverged``. A check that cannot be computed -- the capsule
never recorded the data, or recorded the output as incomplete -- is
``equal: null``, and a verdict is never ``faithful`` by default.

Pure functions over data the engine already holds, plus capsule reads that never
follow a link (``novafabric._capsule_fs``); no import-time IO.
"""

from __future__ import annotations

import hashlib
import json
import os
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from novafabric._capsule_fs import (
    CapsuleEntryError,
    CapsuleRequiredFileError,
    read_required_capsule_file,
)
from novafabric.capture.file_effects import (
    FILE_EFFECTS_REF,
    OBSERVED_OPERATIONS,
    RULE_MOVED,
    STATE_ABSENT,
    STATE_FILE,
    STATE_NOT_REGULAR,
    UNCOMPARABLE_STATES,
    VIA_DISCARDED,
    FileEffectsRecord,
    InvalidFileEffectsError,
    display_path,
    file_state,
    parse_record,
    replay_removed_paths,
    replay_truncated_paths,
    replay_written_paths,
    resolve_recorded_path,
    scope_rule,
)
from novafabric.capture.hooks._stream_fragments import MAX_FRAGMENTS
from novafabric.capture.secrets import pack_can_be_repeated
from novafabric.pii.envelope import TOKEN_RE
from novafabric.replay._child_observer import UNOBSERVED_PATHS
from novafabric.replay._contract import (
    COVERAGE_COMPLETE,
    COVERAGE_NONE,
    MAX_LISTED_LIVE_TOOLS,
    MODEL_SURFACES,
    TOOL_SURFACE_MCP,
    ReplayContractReport,
    interceptable_tool_calls,
    model_queue_key,
    model_queues,
    not_interceptable_tool_calls,
    served_model_records,
    tool_surface,
)
from novafabric.replay._normalize import NORMALIZER_ID, normalize_volatile
from novafabric.replay._reach import Reach
from novafabric.replay._request_compare import (
    REQUEST_CHECK_REWRITTEN,
    SWAPPED_REQUEST_EVENT,
    TIME_ONLY_NOTE,
    TIME_ONLY_OUTCOME,
)
from novafabric.replay._result_content import FILE_PATH_DOMAIN, WITHHELD_TEXT, ResultContent
from novafabric.replay._stream_bytes import (
    BYTES_DIFFER,
    BYTES_EXACT,
    BYTES_OTHER_BYTES,
    BYTES_OTHER_CHUNKS,
    BYTES_TOO_LONG,
    BYTES_UNRECORDED,
)
from novafabric.replay._tool_call_outcomes import collapse_tool_divergences
from novafabric.replay._undeclared_tools import note_for

#: Replay events that show a recorded call was substituted: a model call served from the
#: capsule, or a tool call mocked from its record.
SERVED_EVENTS: tuple[str, ...] = ("model_served", "tool_mocked")

#: Checks whose note, ``differences`` and ``excluded`` name files of the run.
FILE_NAME_CHECKS: tuple[str, ...] = ("file_effects", "file_writes_not_recorded")

VERDICT_FAITHFUL = "faithful"
VERDICT_DIVERGED = "diverged"
VERDICT_FAILED = "failed"
VERDICT_NOT_COMPARED = "not_compared"
VERDICTS: tuple[str, ...] = (
    VERDICT_FAITHFUL, VERDICT_DIVERGED, VERDICT_FAILED, VERDICT_NOT_COMPARED,
)

#: ``normalization`` of a result in which no check normalised anything (a replay
#: refused before it ran).
NORMALIZATION_NONE = "none"

#: Checks a verdict needs: without them nothing establishes the outcome, so a
#: verdict is ``not_compared`` (never ``faithful``) when any is ``null``.
REQUIRED_CHECKS: tuple[str, ...] = (
    "exit_code", "stdout_normalized_sha256", "file_effects", "observation", "outcome_evidence",
)

#: Checks reported only when they apply, and then required like the ones above:
#: ``stream_bytes``, when a streamed call was served from the capsule;
#: ``network_coverage``, when the replay cannot say that it saw every connection attempt;
#: ``recorded_calls_read``, when lines of a recorded call stream could not be read;
#: ``served_call_identity``, when served replies appear swapped between calls or a
#: served MCP tool result may be another call's.
REQUIRED_WHEN_PRESENT: tuple[str, ...] = (
    "stream_bytes", "network_coverage", "recorded_calls_read", "served_call_identity",
)

#: ``finding`` of the ``file_effects`` check: every recorded file effect was compared
#: and matched; the complete record lists none; one differs; or the observation of
#: either run is missing or incomplete, so the comparison was not made.
FINDING_MATCHED = "matched"
FINDING_NO_FILE_EFFECTS = "no_file_effects"
FINDING_DIFFERS = "differs"
FINDING_NOT_OBSERVED = "not_observed"

#: Most uncompared paths named in the ``file_effects`` note.
MAX_NAMED_UNCOMPARED = 5

#: Checks that are computed and reported but never decide the verdict.
ADVISORY_CHECKS: frozenset[str] = frozenset(
    {"stdout_sha256", "stderr_sha256", "file_writes_not_recorded", "model_request_content",
     "undeclared_tool_calls"}
)

#: Largest stored stream read to normalise (capture keeps at most 64 MiB).
MAX_STREAM_BYTES = 128 * 1024 * 1024

#: Most differing files listed in the ``file_effects`` check; the rest are counted.
MAX_LISTED_FILE_DIFFERENCES = 50

#: Counters of calls the replay did not serve from the capsule. Any non-zero
#: value makes ``faithful`` impossible. ``model_calls_not_servable`` and
#: ``child_processes_unobserved`` are read when the replay contract carries them.
#: A child that reported in is not live by itself: its connections are in
#: ``network_connections_live`` (ADR-0319); one that did not could
#: have reached anything.
LIVE_COUNTERS: tuple[str, ...] = (
    "model_calls_live",
    "model_calls_blocked",  # not live, but not answered from the capsule either
    "tool_calls_live",
    "network_connections_live",
    "model_calls_not_servable",
    "child_processes_unobserved",
)

#: Divergence kinds meaning the workload never ran under the dispatchers.
_NOT_RUN_DIVERGENCES = frozenset({"dispatcher_install_failed"})

#: Stop reasons meaning the replayed command did not run to completion.
_NOT_COMPLETED_ERRORS = frozenset({"ReplayTimeout", "ReplayLaunchError"})

#: Most sequence entries listed per side in a check; the rest are counted.
MAX_LISTED_SEQUENCE = 50

#: How ``tool_call_sequence`` compared (its ``comparison`` field): the calls of
#: each model turn as a multiset, turns in order -- or, when the recording gives
#: no usable turn boundaries, the whole sequence in strict order.
COMPARISON_PER_TURN = "per-model-turn-multiset"
COMPARISON_STRICT = "strict-order"

STDOUT_REF = "outputs/stdout.txt"
STDERR_REF = "outputs/stderr.txt"

#: The only capture mode whose capsule records the process's output streams.
_OUTPUT_CAPTURE_MODE = "cli-wrapper"

#: Adapter capsules record the framework call's outcome, not the process's
#: (ADR-0306 Q7); the re-run adapter reports its own in ``adapter_run_end``.
_ADAPTER_CAPTURE_MODE = "sdk-decorator"


@dataclass
class FidelityCheck:
    """One comparison: ``equal`` is ``None`` when it could not be computed."""

    name: str
    equal: bool | None
    recorded: Any = None
    replayed: Any = None
    note: str | None = None
    #: The rule set the compared values went through (normalised checks only).
    normalizer: str | None = None
    #: Per-item differences (``file_effects``): ``{path, recorded, replayed}``.
    differences: list[dict[str, Any]] | None = None
    #: ``file_effects`` only: one of the ``FINDING_*`` values.
    finding: str | None = None
    #: ``file_effects`` only: written paths left out of the comparison, each with
    #: the observed rule that excluded it (``{path, rule, to?}``).
    excluded: list[dict[str, str]] | None = None
    #: ``file_effects`` only: recorded file effects that were not compared.
    uncompared_files: int = 0
    #: ``file_effects`` only, not serialised: compared files that held content.
    #: One empty file equalling another is a match and no outcome evidence.
    content_compared: int = 0
    #: How a sequence check compared (``tool_call_sequence`` only):
    #: :data:`COMPARISON_PER_TURN` or :data:`COMPARISON_STRICT`.
    comparison: str | None = None
    #: Not serialised: an otherwise advisory check decides the verdict in this
    #: replay (``model_request_content`` without ``--allow-request-changes``).
    enforced: bool = False
    #: Not serialised: the note of a check that names files, without the names.
    note_without_names: str | None = None
    #: Not serialised: ``file_effects``, the files the note names as not compared,
    #: by reason. Where names are withheld, their digests are written instead.
    uncompared_named: list[tuple[str, list[str]]] | None = None

    @property
    def advisory(self) -> bool:
        return self.name in ADVISORY_CHECKS and not self.enforced

    def as_dict(self, content: ResultContent | None = None) -> dict[str, Any]:
        """The check as a result writes it; *content* (when it does not keep values)
        replaces the file names of :data:`FILE_NAME_CHECKS` with digests."""
        out: dict[str, Any] = {
            "name": self.name,
            "equal": self.equal,
            "recorded": self.recorded,
            "replayed": self.replayed,
        }
        if self.note:
            out["note"] = self.note
        if self.normalizer:
            out["normalizer"] = self.normalizer
        if self.differences:
            out["differences"] = self.differences
        if self.finding:
            out["finding"] = self.finding
        if self.excluded:
            out["excluded"] = self.excluded
        if self.uncompared_files:
            out["uncompared_files"] = self.uncompared_files
        if self.comparison:
            out["comparison"] = self.comparison
        if self.advisory:
            out["advisory"] = True
        if content is not None and not content.keep and self.name in FILE_NAME_CHECKS:
            self._withhold_names(out, content)
        return out

    def _withhold_names(self, out: dict[str, Any], content: ResultContent) -> None:
        if self.note:
            # Fail closed: a note with no name-free form is not written at all.
            out["note"] = (
                (self.note_without_names or "details withheld")
                + " (file names withheld at this capture level)"
            )
        for key, fields_named in (("differences", ("path",)), ("excluded", ("path", "to"))):
            if key not in out:
                continue
            shown = []
            for entry in out[key]:
                item = dict(entry)
                for name in fields_named:
                    if name not in item:
                        continue
                    content.add_digest(item, f"{name}_digest", item[name], FILE_PATH_DOMAIN)
                    item[name] = WITHHELD_TEXT
                shown.append(item)
            out[key] = shown
        named = []
        for reason, paths in self.uncompared_named or []:
            for path in paths[:MAX_NAMED_UNCOMPARED]:  # as many as the note would name
                item = {"reason": reason, "path": WITHHELD_TEXT}
                content.add_digest(item, "path_digest", path, FILE_PATH_DOMAIN)
                named.append(item)
        if named:
            out["uncompared"] = named
        out["content_withheld"] = True


@dataclass
class Fidelity:
    """The ``fidelity`` block of a replay result."""

    verdict: str
    checks: list[FidelityCheck] = field(default_factory=list)
    reason: str | None = None
    #: Coverage metadata, never part of the verdict (experimental): whether a recorded
    #: model or tool call was served in this replay. ``None``: unknown (the launched
    #: process was not observed, or the replay did not run), and then it is not written.
    recorded_call_substitution_exercised: bool | None = None

    @property
    def failing_checks(self) -> list[str]:
        return [c.name for c in self.checks if c.equal is False and not c.advisory]

    @property
    def advisory_differences(self) -> list[str]:
        return [c.name for c in self.checks if c.equal is False and c.advisory]

    @property
    def uncompared_checks(self) -> list[str]:
        required = REQUIRED_CHECKS + REQUIRED_WHEN_PRESENT
        return [
            c.name for c in self.checks
            if c.equal is None and (c.name in required or c.enforced)
        ]

    def as_dict(self, content: ResultContent | None = None) -> dict[str, Any]:
        normalizers = sorted({c.normalizer for c in self.checks if c.normalizer})
        out: dict[str, Any] = {
            "verdict": self.verdict,
            "normalization": normalizers[0] if normalizers else NORMALIZATION_NONE,
            "checks": [c.as_dict(content) for c in self.checks],
        }
        if self.reason:
            out["reason"] = self.reason
        if self.recorded_call_substitution_exercised is not None:
            out["recorded_call_substitution_exercised"] = self.recorded_call_substitution_exercised
        return out


def not_run(reason: str) -> Fidelity:
    """The verdict of a replay refused before its command ran."""
    return Fidelity(verdict=VERDICT_FAILED, reason=reason)


# ── recorded outputs ─────────────────────────────────────────────────────────


@dataclass
class StreamDigest:
    """A stored output stream's digest, or why there is none."""

    sha256: str | None
    note: str | None = None
    redacted: bool = False
    #: The digest after the volatile-token rule set (``_normalize.py``).
    normalized_sha256: str | None = None


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _digests(data: bytes, *, redacted: bool = False, note: str | None = None) -> StreamDigest:
    return StreamDigest(_sha(data), note, redacted, _sha(normalize_volatile(data)))


def _stored(capsule_dir: Path, rel: str) -> tuple[bytes | None, str | None, bool]:
    """``(bytes or None, problem, present)``; never follows a link."""
    try:
        data = read_required_capsule_file(
            capsule_dir, rel, operation="nova replay", max_bytes=MAX_STREAM_BYTES
        )
    except CapsuleRequiredFileError as exc:
        return None, f"{rel} is present but unusable: {exc}", True
    if data is None:
        return None, None, False
    return data, None, True


def _incomplete_names(recorded: object) -> set[str]:
    """The streams ``metadata.incomplete_streams`` names; both when it names neither."""
    both = {"stdout", "stderr"}
    named = both & set(recorded.split(",")) if isinstance(recorded, str) else set()
    return named or both


def recorded_stream(
    capsule_dir: Path, manifest: dict[str, Any], rel: str, proof: dict[str, Any] | None
) -> StreamDigest:
    """What the capsule recorded for one output stream.

    Only ``nova capture`` (``capture_mode: cli-wrapper``) records the process's
    output, and it writes ``outputs/<stream>.txt`` only when the stream was not
    empty. A capsule with ADR-0251 ``evidence_digests`` binds every file it
    holds, so an absent stream there *was* empty; in an older capsule an absent
    file cannot be told apart from an unrecorded one, and is not compared.
    """
    mode = manifest.get("capture_mode")
    if mode != _OUTPUT_CAPTURE_MODE:
        return StreamDigest(None, f"capture_mode {mode!r} does not record the process output")
    metadata = manifest.get("metadata")
    if (
        isinstance(metadata, dict)
        and metadata.get("workload_output") == "incomplete"
        and Path(rel).stem in _incomplete_names(metadata.get("incomplete_streams"))
    ):
        # A partial stream equals nothing the replay prints, or equals it only up to
        # where it was cut.
        return StreamDigest(
            None,
            "capture recorded this run's output as incomplete "
            "(metadata.workload_output), so this stream is not compared",
        )
    data, problem, present = _stored(capsule_dir, rel)
    digest = _sha(data) if data is not None else None
    if problem is not None:
        return StreamDigest(None, problem)
    evidence = manifest.get("evidence_digests")
    if isinstance(evidence, dict):
        entry = evidence.get(rel)
        bound = entry.get("sha256") if isinstance(entry, dict) else None
        if not present:
            if bound is not None:
                return StreamDigest(None, f"{rel} is listed in evidence_digests but missing")
            return _digests(
                b"",
                note=f"{rel} is absent from a capsule with evidence digests: the stream was empty",
            )
        if bound is not None and bound != digest:
            return StreamDigest(None, f"{rel} does not match its evidence digest")
    elif not present:
        return StreamDigest(
            None,
            f"{rel} is absent and the capsule predates ADR-0251 evidence digests, so "
            "an empty stream cannot be told apart from an unrecorded one",
        )
    if masker_touched(proof, rel):
        return StreamDigest(
            None,
            f"operator maskers (ADR-0135) changed {rel} at capture; replay cannot "
            "apply them, so the streams are not compared",
        )
    return _digests(data or b"", redacted=rel in _finding_refs(proof, "findings"))


def replayed_stream(
    replay_capsule: Path | None, rel: str, raw: bytes | None, proof: dict[str, Any] | None
) -> StreamDigest:
    """The replayed stream as the replay capsule stores it (after the same
    built-in secret scanner capture runs), or the raw bytes' digest when no
    replay capsule could be written."""
    if raw is None:
        return StreamDigest(None, "the replayed command did not run to completion")
    if replay_capsule is None:
        return _digests(raw)
    data, problem, present = _stored(replay_capsule, rel)
    if problem is not None:
        return StreamDigest(None, problem)
    if not present:
        # Written only when not empty, as `nova capture` writes it.
        if raw:
            return StreamDigest(None, f"{rel} was not written to the replay capsule")
        return _digests(b"")
    if masker_touched(proof, rel):
        return StreamDigest(
            None,
            f"operator maskers (ADR-0135) changed {rel} in the replay capsule, so the "
            "streams are not compared",
        )
    return _digests(data or b"", redacted=rel in _finding_refs(proof, "findings"))


def _finding_refs(proof: dict[str, Any] | None, key: str) -> set[str]:
    if not isinstance(proof, dict):
        return set()
    items = proof.get(key)
    if not isinstance(items, list):
        return set()
    return {str(f.get("target_ref")) for f in items if isinstance(f, dict)}


def masker_touched(proof: dict[str, Any] | None, rel: str) -> bool:
    """Whether a masker rewrote or withheld anything in the stream *rel*.

    A finding names the line (``outputs/stdout.txt#L3``), a pipeline failure the file.
    """
    refs = _finding_refs(proof, "masker_findings") | _finding_refs(proof, "masker_errors")
    return any(ref == rel or ref.startswith(f"{rel}#") for ref in refs)


def _rules_hash(proof: dict[str, Any] | None) -> Any:
    packs = proof.get("packs") if isinstance(proof, dict) else None
    if isinstance(packs, list) and packs and isinstance(packs[0], dict):
        return packs[0].get("rules_hash")
    return None


def _same_reading(one: dict[str, Any] | None, other: dict[str, Any] | None) -> bool:
    """Whether two proofs state packs whose rules, equal by id, also read the same.

    ``rules_hash`` covers the ids only: a pack can read more with the rules it had.
    """
    versions = [
        packs[0].get("version") if isinstance(packs := (proof or {}).get("packs"), list)
        and packs and isinstance(packs[0], dict) else None
        for proof in (one, other)
    ]
    return versions[0] == versions[1] or all(map(pack_can_be_repeated, versions))


class _UncoveredProof(dict[str, Any]):
    """A proof its capsule's seal does not cover: readable, never relied on."""


def load_proof(capsule_dir: Path) -> dict[str, Any] | None:
    """``redaction-proof.json`` as a mapping, or ``None`` when absent/unreadable."""
    try:
        data = read_required_capsule_file(
            capsule_dir, "redaction-proof.json", operation="nova replay"
        )
    except CapsuleRequiredFileError:
        return None
    if data is None:
        return None
    try:
        proof = json.loads(data)
    except ValueError:
        return None
    if not isinstance(proof, dict):
        return None
    from novafabric.trust.novaseal.capsule_verify import (  # noqa: PLC0415
        redaction_proof_not_covered,
    )

    return _UncoveredProof(proof) if redaction_proof_not_covered(capsule_dir) else proof


def _stream_check(
    name: str,
    recorded: StreamDigest,
    replayed: StreamDigest,
    recorded_proof: dict[str, Any] | None,
    replayed_proof: dict[str, Any] | None,
    *,
    normalized: bool = False,
) -> FidelityCheck:
    normalizer = NORMALIZER_ID if normalized else None
    rec = recorded.normalized_sha256 if normalized else recorded.sha256
    rep = replayed.normalized_sha256 if normalized else replayed.sha256
    if rec is None:
        return FidelityCheck(name, None, None, rep, recorded.note, normalizer)
    if rep is None:
        return FidelityCheck(name, None, rec, None, replayed.note, normalizer)
    note = recorded.note
    if isinstance(recorded_proof, _UncoveredProof) or isinstance(replayed_proof, _UncoveredProof):
        return FidelityCheck(
            name, None, rec, rep,
            "a redaction proof is not covered by its capsule's seal, so whether this "
            "stream was redacted, and by which rules, is not established",
            normalizer,
        )
    if recorded.redacted or replayed.redacted:
        if _rules_hash(recorded_proof) != _rules_hash(replayed_proof) or (
            # Equal bytes are equal whichever pack masked them.
            rec != rep and not _same_reading(recorded_proof, replayed_proof)
        ):
            return FidelityCheck(
                name, None, rec, rep,
                "the secret scanner redacted this stream and its rule pack differs "
                "between capture and replay, so the stored streams are not comparable",
                normalizer,
            )
        note = (
            "compared as stored: the built-in secret scanner (same rules) redacted "
            + " and ".join(
                side for side, d in (("the recorded", recorded), ("the replayed", replayed))
                if d.redacted
            )
            + " stream"
        )
    return FidelityCheck(name, rec == rep, rec, rep, note, normalizer)


# ── file effects ─────────────────────────────────────────────────────────────


def _uncompared_files(note: str) -> FidelityCheck:
    """*note* states why nothing was compared; it never names a file of the run."""
    return FidelityCheck(
        "file_effects", None, None, None, note, finding=FINDING_NOT_OBSERVED,
        note_without_names=note,
    )


def _names_file_effects(ref: str) -> bool:
    """Is *ref* ``file-effects.json`` or a locator inside it (``<file> <path>``)?"""
    return ref == FILE_EFFECTS_REF or ref.startswith(FILE_EFFECTS_REF + " ")


def _manifest_field_paths(capsule_dir: Path) -> list[str]:
    """``redaction_manifest.json`` field paths; empty when absent or unreadable (a
    replaced path is still recognised by its marker)."""
    data = _stored(capsule_dir, "redaction_manifest.json")[0]
    try:
        entries = json.loads(data or b"{}")["entries"]
        return [str(e.get("field_path")) for e in entries]
    except (ValueError, KeyError, TypeError, AttributeError):
        return []


def _recorded_file_effects(
    capsule_dir: Path, manifest: dict[str, Any], proof: dict[str, Any] | None
) -> tuple[FileEffectsRecord | None, str | None]:
    """The record of what the run did to files, or ``(None, why it cannot be used)``."""
    mode = manifest.get("capture_mode")
    if mode != _OUTPUT_CAPTURE_MODE:
        return None, (
            f"capture_mode {mode!r} does not record file effects, so the files the run "
            "wrote cannot be compared"
        )
    data, problem, present = _stored(capsule_dir, FILE_EFFECTS_REF)
    if problem is not None:
        return None, problem
    evidence = manifest.get("evidence_digests")
    entry = evidence.get(FILE_EFFECTS_REF) if isinstance(evidence, dict) else None
    bound = entry.get("sha256") if isinstance(entry, dict) else None
    if not present or data is None:
        if bound is not None:
            return None, f"{FILE_EFFECTS_REF} is listed in evidence_digests but missing"
        return None, (
            f"file effects were not recorded for this capsule (no {FILE_EFFECTS_REF}: "
            "captured before file effects were recorded, a non-Python workload, or a "
            "container or batch runner), so the files the run wrote cannot be compared"
        )
    if bound is not None and bound != _sha(data):
        return None, f"{FILE_EFFECTS_REF} does not match its evidence digest"
    redacted = (
        f"redaction changed {FILE_EFFECTS_REF} at capture, so its paths cannot be "
        "resolved at replay"
    )
    refs = set().union(
        *(_finding_refs(proof, k) for k in ("findings", "masker_findings", "masker_errors"))
    )
    if any(map(_names_file_effects, refs | set(_manifest_field_paths(capsule_dir)))):
        return None, redacted
    try:
        record = parse_record(data)
    except InvalidFileEffectsError as exc:
        return None, str(exc)
    if set(OBSERVED_OPERATIONS) - set(record.operations):
        return None, (
            "the file effects were recorded by an earlier release, which did not observe "
            "everything now compared (renames and removals among them), so the files the "
            "run changed cannot be compared"
        )
    paths = [f.path for f in record.files]
    paths += [v for e in record.excluded for k, v in e.items() if k != "rule"]
    if any("[REDACTED:" in p or TOKEN_RE.search(p) for p in paths):
        return None, redacted
    if not record.complete:
        return None, "the recorded file effects are incomplete: " + (record.reason or "unknown")
    return record, None


def _counted(groups: list[tuple[str, list[str]]]) -> list[str]:
    """:func:`_named` without the names: how many files each reason covers."""
    return [f"{label}: {len(paths)} file(s)" for label, paths in groups]


def _named(label: str, paths: list[str]) -> str:
    more = len(paths) - MAX_NAMED_UNCOMPARED
    return (
        f"{label}: " + ", ".join(paths[:MAX_NAMED_UNCOMPARED])
        + (f" (+{more} more)" if more > 0 else "")
    )


def _signature(path: Path, reach: Reach | None) -> tuple[int, int, int, int] | None:
    """Identity, modification time and size: what a write changes. Not the change
    time, which ``chmod`` alone moves."""
    try:
        if reach is None:
            st = os.stat(path)
        else:
            fd = reach.open(path)
            try:
                st = os.fstat(fd)
            finally:
                os.close(fd)
    except (OSError, CapsuleEntryError):
        return None
    return st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size


def recorded_file_signatures(
    capsule_dir: Path, manifest: dict[str, Any], *, cwd: Path, home: Path,
    reach: Reach | None = None,
) -> dict[str, tuple[int, int, int, int]]:
    """Each recorded file as it is **before** the replayed command starts.

    A replay runs where the capture's files still are, so a file it opened and did
    not change looks reproduced. One whose signature is the same afterwards was
    not written by the replay, and is not compared."""
    record, _problem = _recorded_file_effects(capsule_dir, manifest, None)
    out: dict[str, tuple[int, int, int, int]] = {}
    for rec in record.files if record is not None else []:
        target = resolve_recorded_path(rec.path, cwd=cwd, home=home)
        signature = _signature(target, reach)
        if signature is not None:
            out[os.path.abspath(target)] = signature
    return out


def file_effects_check(
    capsule_dir: Path,
    manifest: dict[str, Any],
    proof: dict[str, Any] | None,
    *,
    cwd: Path,
    home: Path,
    replay_writes: tuple[set[str] | None, str | None],
    replay_removals: set[str] | None = None,
    replay_truncations: set[str] | None = None,
    served_tools: bool = False,
    files_before: Mapping[str, tuple[int, int, int, int]] | None = None,
    reach: Reach | None = None,
) -> FidelityCheck:
    """Every recorded file effect, compared with what the replay did to that path.

    *replay_writes*: the absolute paths the replayed processes opened for writing
    or renamed into place (``capture/file_effects.py:replay_written_paths``), or
    ``(None, why unknown)``; *replay_removals*: the paths they removed, tried to
    remove, or renamed away.

    ``equal`` is ``True`` only when **every** recorded effect was compared and
    matched (``finding: matched``), or the complete record lists none
    (``no_file_effects``). ``False`` (``differs``) when a compared one differs, or
    the replay leaves behind a file the recorded run had removed again. ``None``
    (``not_observed``) -- the verdict is then ``not_compared`` -- when anything is
    missing or incomplete: no usable record, unknown replay writes, a recorded
    file the replay never wrote, removed or renamed (whether a served tool
    explains that or not: the file was not compared), one it opened and left as
    *files_before* found it, one too large, unreadable or not a regular file, one
    the recorded run wrote and discarded, or one absent with neither a removal nor
    a rename observed. What the record excludes is listed with its rule; nothing
    is excluded for its name or for having been deleted.

    *reach*: set for a confined replay. A path outside it is not read or looked
    up, and is not compared.
    """
    record, problem = _recorded_file_effects(capsule_dir, manifest, proof)
    if record is None:
        return _uncompared_files(problem or "no file effects recorded")
    written, unknown = replay_writes
    total = len(record.files)
    excluded = record.excluded
    if written is None:
        if total:
            why = (
                (unknown or "the replay's file writes are unknown")
                + "; the recorded files cannot be compared"
            )
            return FidelityCheck(
                "file_effects", None, total, None, why,
                finding=FINDING_NOT_OBSERVED, excluded=excluded, uncompared_files=total,
                note_without_names=why,
            )
        written = set()  # nothing recorded to compare: the replay's writes do not matter
    touched = written | (replay_removals or set())
    differences: list[dict[str, Any]] = []
    missing: list[str] = []
    unexplained: list[str] = []
    uncomparable: list[str] = []
    discarded: list[str] = []
    unchanged: list[str] = []
    outside: list[str] = []
    unread_moves: list[str] = []
    opener = None if reach is None else reach.open
    matched: set[str] = set()
    compared = content_compared = 0
    for rec in record.files:
        target = resolve_recorded_path(rec.path, cwd=cwd, home=home)
        key = os.path.abspath(target)
        if key not in touched:
            missing.append(rec.path)
            continue
        matched.add(key)
        if reach is not None and not reach.contains(target):
            outside.append(rec.path)
            continue
        if (
            files_before is not None and key in written and rec.state == STATE_FILE
            and key not in (replay_removals or set())
            and key not in (replay_truncations or set())
            and files_before.get(key) is not None and files_before[key] == _signature(target, reach)
        ):
            unchanged.append(rec.path)
            continue
        now = file_state(target, rec.path, database=rec.database, opener=opener)
        if rec.state in UNCOMPARABLE_STATES or now.state in UNCOMPARABLE_STATES:
            uncomparable.append(rec.path)
            continue
        if rec.state == now.state == STATE_NOT_REGULAR:
            uncomparable.append(rec.path)
            continue
        if rec.state == now.state == STATE_ABSENT and rec.via in (None, VIA_DISCARDED):
            (discarded if rec.via else unexplained).append(rec.path)
            continue
        compared += 1
        content_compared += bool(
            rec.sha256 and rec.sha256 != _sha(b"") and not rec.database
        )
        if (rec.state, rec.sha256) != (now.state, now.sha256):
            differences.append(
                {"path": rec.path, "recorded": rec.describe(), "replayed": now.describe()}
            )
    for entry in excluded:
        target = resolve_recorded_path(entry["path"], cwd=cwd, home=home)
        key = os.path.abspath(target)
        matched.add(key)
        # Only a moved file says anything about what should be there afterwards.
        if entry["rule"] != RULE_MOVED or key not in written:
            continue
        if reach is not None and not reach.contains(target):
            unread_moves.append(entry["path"])
            continue
        now = file_state(target, entry["path"], opener=opener)
        if now.state != STATE_ABSENT:  # the recorded run did not leave it behind
            differences.append({
                "path": entry["path"], "recorded": "absent (moved away)",
                "replayed": now.describe(),
            })
    uncompared = sum(map(len, (
        missing, unexplained, uncomparable, discarded, unchanged, outside
    )))
    rules = ", ".join(sorted({e["rule"] for e in excluded}))
    summary = (
        f"{compared} of {total} recorded file effect(s) compared; {len(excluded)} "
        f"path(s) excluded{f' ({rules})' if rules else ''}; "
        f"{len({p for p in written - matched if not scope_rule(p)})} file(s) written only by "
        "the replay (advisory)"
    )
    groups = [(label, paths) for label, paths in (
        ("the replay did not write, remove or rename", missing),
        ("opened but not written by the replay (what is there is what the capture left)",
         unchanged),
        ("written and then discarded, so what was written cannot be compared", discarded),
        ("absent with neither a removal nor a rename observed, so why it is absent is "
         "not known", unexplained),
        ("too large, unreadable, not a regular file, or a database with a pending journal",
         uncomparable),
        ("outside the directory this replay may read, so not compared",
         outside + unread_moves),
    ) if paths]
    reasons = [_named(label, paths) for label, paths in groups]
    counted = _counted(groups)
    if missing and served_tools:
        hint = "a served tool result may explain that, but does not compare the file"
        reasons.insert(1, hint)
        counted.insert(1, hint)
    if differences:
        listed = differences[:MAX_LISTED_FILE_DIFFERENCES]
        more = len(differences) - len(listed)
        note = (
            f"{len(differences)} file(s) differ after the replay: "
            + ", ".join(d["path"] for d in listed)
            + (f" (+{more} more)" if more else "")
            + ". " + "; ".join([*reasons, summary])
        )
        return FidelityCheck(
            "file_effects", False, total, compared, note, differences=listed,
            finding=FINDING_DIFFERS, excluded=excluded, uncompared_files=uncompared,
            content_compared=content_compared,
            note_without_names=f"{len(differences)} file(s) differ after the replay. "
            + "; ".join([*counted, summary]),
            uncompared_named=groups,
        )
    if uncompared or unread_moves:
        note = (
            f"{uncompared} of {total} recorded file effect(s) not compared -- "
            + "; ".join([*reasons, summary])
        )
        return FidelityCheck(
            "file_effects", None, total, compared, note, finding=FINDING_NOT_OBSERVED,
            excluded=excluded, uncompared_files=uncompared,
            note_without_names=f"{uncompared} of {total} recorded file effect(s) not "
            "compared -- " + "; ".join([*counted, summary]),
            uncompared_named=groups,
        )
    if not total:
        note = f"the record is complete and lists no file effect; {summary}"
        return FidelityCheck(
            "file_effects", True, 0, 0, note, finding=FINDING_NO_FILE_EFFECTS,
            excluded=excluded, note_without_names=note,
        )
    return FidelityCheck(
        "file_effects", True, total, compared, summary, finding=FINDING_MATCHED,
        excluded=excluded, content_compared=content_compared, note_without_names=summary,
    )


def replay_only_writes_check(
    capsule_dir: Path,
    manifest: dict[str, Any],
    proof: dict[str, Any] | None,
    *,
    cwd: Path,
    home: Path,
    replay_writes: tuple[set[str] | None, str | None],
    replay_removed: set[str] | None = None,
    reach: Reach | None = None,
) -> FidelityCheck:
    """Advisory: files the replayed process wrote or removed that the recording never did
    (fidelity control S6b -- a report named after the run, say). Listed with their
    state now (first 50), never in the verdict: such paths are often volatile.
    ``null`` when the replay's writes or the recorded ones are unknown."""
    name = "file_writes_not_recorded"
    written, unknown = replay_writes
    if written is None:
        return FidelityCheck(name, None, 0, None, unknown, note_without_names=unknown)
    record, problem = _recorded_file_effects(capsule_dir, manifest, proof)
    if record is None:
        why = (
            (problem or "no usable record")
            + "; the files the replay wrote cannot be told apart from recorded ones"
        )
        return FidelityCheck(name, None, 0, len(written), why, note_without_names=why)
    known = {
        os.path.abspath(resolve_recorded_path(r, cwd=cwd, home=home))
        for r in [*(f.path for f in record.files), *(e["path"] for e in record.excluded)]
    }
    def outside(path: str) -> bool:
        return reach is not None and not reach.contains(Path(path))

    def gone_now(path: str) -> bool:
        if reach is None:
            return not os.path.lexists(path)
        if outside(path):
            return True  # not looked up: listed, as not compared
        return file_state(Path(path), path, opener=reach.open).state == STATE_ABSENT

    def state_now(path: str, shown: str) -> str:
        if outside(path):
            return "not compared"
        opener = None if reach is None else reach.open
        return file_state(Path(path), shown, opener=opener).describe()

    gone = {p for p in (replay_removed or set()) - written if gone_now(p)}
    new = sorted(p for p in (written | gone) - known if not scope_rule(p))
    if not new:
        return FidelityCheck(name, True, 0, 0)
    listed = [
        {"path": shown, "recorded": "not written", "replayed": state_now(p, shown)}
        for p in new[:MAX_LISTED_FILE_DIFFERENCES]
        for shown in (display_path(p, cwd=cwd, home=home),)
    ]
    more = len(new) - len(listed)
    headline = (
        f"{len(new)} file(s) written or removed by the replay that the recording never did "
        "(advisory, not in the verdict: only the replay touched them)"
    )
    note = (
        headline + ": " + ", ".join(d["path"] for d in listed)
        + (f" (+{more} more)" if more else "")
    )
    return FidelityCheck(
        name, False, 0, len(new), note, differences=listed, note_without_names=headline
    )


# ── call sequences ───────────────────────────────────────────────────────────


def _listed(seq: list[str]) -> list[str]:
    return seq[:MAX_LISTED_SEQUENCE]


def _sequence_check(name: str, recorded: list[str], replayed: list[str]) -> FidelityCheck:
    equal = recorded == replayed
    note = None
    if not equal:
        first = next(
            (i for i, (a, b) in enumerate(zip(recorded, replayed)) if a != b),
            min(len(recorded), len(replayed)),
        )
        note = (
            f"first difference at position {first + 1} "
            f"({len(recorded)} recorded, {len(replayed)} replayed)"
        )
    if len(recorded) > MAX_LISTED_SEQUENCE or len(replayed) > MAX_LISTED_SEQUENCE:
        note = (note + "; " if note else "") + f"first {MAX_LISTED_SEQUENCE} entries listed"
    return FidelityCheck(name, equal, _listed(recorded), _listed(replayed), note)


def _recorded_model_calls(
    model_calls: list[dict[str, Any]], events: list[dict[str, Any]]
) -> list[tuple[str, int, dict[str, Any]]]:
    """The servable records a replay is expected to request, in recorded order, as
    ``(queue, index in queue, record)``: every servable record less those a served
    nested ``record.tool`` boundary covered (never requested, ADR-0306 slice 4)."""
    queues = model_queues(model_calls)
    order: list[tuple[str, int]] = []
    seen: dict[str, int] = {}
    for served in served_model_records(model_calls):
        key = str(model_queue_key(served))
        order.append((key, seen.get(key, 0)))
        seen[key] = seen.get(key, 0) + 1
    covered = {
        (str(ev.get("queue")), int(ev.get("call_index") or 0))
        for ev in events if ev.get("event") == "model_covered"
    }
    return [(q, i, queues[q][i]) for q, i in order if (q, i) not in covered]


def _model_entry(queue: str, index: int, record: dict[str, Any] | None) -> str:
    surface = MODEL_SURFACES.get(queue, queue)
    call_id = record.get("model_call_id") if isinstance(record, dict) else None
    return f"{surface}#{index + 1}:{call_id}"


def model_sequences(
    model_calls: list[dict[str, Any]], events: list[dict[str, Any]]
) -> tuple[list[str], list[str]]:
    """Recorded and replayed model-call sequences, as ``surface#n:model_call_id``.

    Recorded: every servable record in recorded order, less the records a served
    nested ``record.tool`` boundary covered (never requested, ADR-0306 slice 4).
    Replayed: the records the dispatcher served, in the order it served them, and
    ``live:<surface>`` for each call that went live.
    """
    queues = model_queues(model_calls)
    recorded = [
        _model_entry(q, i, record) for q, i, record in _recorded_model_calls(model_calls, events)
    ]
    replayed: list[str] = []
    for ev in events:
        kind = ev.get("event")
        if kind == "model_served":
            queue = str(ev.get("queue") or ev.get("provider"))
            index = int(ev.get("call_index") or 0)
            records = queues.get(queue) or []
            replayed.append(
                _model_entry(queue, index, records[index] if 0 <= index < len(records) else None)
            )
        elif kind == "model_live":
            how = "blocked" if ev.get("blocked") else "live"
            replayed.append(f"{how}:{ev.get('surface') or ev.get('provider')}")
    return recorded, replayed


def _tool_entry(surface: Any, name: Any, ident: Any) -> str:
    return f"{surface or TOOL_SURFACE_MCP}:{name}:{ident}"


def _recorded_tool_calls(
    tool_calls: list[dict[str, Any]], events: list[dict[str, Any]]
) -> list[tuple[str, dict[str, Any]]]:
    """``(entry, record)`` for each intercepted recorded tool call the replay is
    expected to make, in recorded order (less those a served boundary covered)."""
    covered = {
        ev.get("record_id") for ev in events if ev.get("event") == "tool_covered"
    }
    return [
        (_tool_entry(tool_surface(r), r.get("tool_name"), r.get("tool_call_id")), r)
        for r in interceptable_tool_calls(tool_calls)
        if r.get("tool_call_id") is None or r.get("tool_call_id") not in covered
    ]


def _replayed_tool_calls(events: list[dict[str, Any]]) -> list[tuple[str, int]]:
    """``(entry, model turn)`` for each tool call the replay made, in event order.

    The turn is the number of model calls (served or live) the replay made before
    the tool call: 0 before the first model call, *k* after the *k*-th."""
    out: list[tuple[str, int]] = []
    turn = 0
    # A divergence then a live run (or refusal) of the same call is one call.
    for ev in collapse_tool_divergences(events):
        kind = ev.get("event")
        if kind in ("model_served", "model_live"):
            turn += 1
        elif kind == "tool_mocked":
            out.append(
                (_tool_entry(ev.get("surface"), ev.get("tool_name"), ev.get("record_id")), turn)
            )
        elif kind in ("tool_live", "tool_refused"):
            out.append((
                _tool_entry(ev.get("surface"), ev.get("tool_name"), kind.removeprefix("tool_")),
                turn,
            ))
        elif kind == "divergence" and ev.get("kind") in (
            "tool_call_unmatched", "tool_result_not_servable",
        ):
            out.append((_tool_entry(ev.get("surface"), ev.get("tool_name"), "unmatched"), turn))
    return out


def tool_sequences(
    tool_calls: list[dict[str, Any]], events: list[dict[str, Any]]
) -> tuple[list[str], list[str]]:
    """Recorded and replayed intercepted tool-call sequences, as
    ``surface:tool_name:tool_call_id``. A replayed call that was not served is
    ``...:live``, ``...:refused`` or ``...:unmatched``."""
    return (
        [entry for entry, _ in _recorded_tool_calls(tool_calls, events)],
        [entry for entry, _ in _replayed_tool_calls(events)],
    )


class TurnBoundariesUnavailable(ValueError):
    """The recording does not say which model turn each tool call belongs to."""


def _started_at(record: dict[str, Any], what: str) -> datetime:
    value = record.get("started_at")
    if not isinstance(value, str):
        raise TurnBoundariesUnavailable(f"a recorded {what} has no started_at")
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError as exc:
        raise TurnBoundariesUnavailable(
            f"a recorded {what} has an unreadable started_at"
        ) from exc
    if stamp.tzinfo is None:
        raise TurnBoundariesUnavailable(f"a recorded {what} started_at has no time zone")
    return stamp


def recorded_tool_turns(
    model_calls: list[dict[str, Any]],
    tool_records: list[dict[str, Any]],
    events: list[dict[str, Any]],
) -> list[int]:
    """The model turn of each recorded tool call: how many of the model calls the
    replay is expected to make had started before it (``started_at``).

    Raises :class:`TurnBoundariesUnavailable` when a timestamp is missing or
    unreadable, or the recorded model calls did not start in recorded order
    (concurrent agents): turns are then unknown, never guessed."""
    boundaries = [
        _started_at(record, "model call")
        for _, _, record in _recorded_model_calls(model_calls, events)
    ]
    if any(later < earlier for earlier, later in zip(boundaries, boundaries[1:])):
        raise TurnBoundariesUnavailable("the recorded model calls did not start in time order")
    return [bisect_right(boundaries, _started_at(r, "tool call")) for r in tool_records]


def _by_turn(entries: list[tuple[str, int]]) -> dict[int, Counter[str]]:
    turns: dict[int, Counter[str]] = {}
    for entry, turn in entries:
        turns.setdefault(turn, Counter())[entry] += 1
    return turns


def _turn_order(entries: list[tuple[str, int]]) -> dict[int, list[str]]:
    turns: dict[int, list[str]] = {}
    for entry, turn in entries:
        turns.setdefault(turn, []).append(entry)
    return turns


def tool_sequence_check(
    model_calls: list[dict[str, Any]],
    tool_calls: list[dict[str, Any]],
    events: list[dict[str, Any]],
) -> FidelityCheck:
    """``tool_call_sequence``: the same tool calls in the same model turns.

    Within one model turn -- the tool calls between two consecutive model calls,
    which answer the same model response -- the calls are compared as a multiset:
    parallel calls may complete, and be served, in another order. Across turns the
    order is strict. Without usable turn boundaries
    (:class:`TurnBoundariesUnavailable`) the whole sequence is compared in strict
    order, as before."""
    recorded_pairs = _recorded_tool_calls(tool_calls, events)
    replayed_turns = _replayed_tool_calls(events)
    recorded = [entry for entry, _ in recorded_pairs]
    replayed = [entry for entry, _ in replayed_turns]
    try:
        turns = recorded_tool_turns(model_calls, [r for _, r in recorded_pairs], events)
    except TurnBoundariesUnavailable as exc:
        check = _sequence_check("tool_call_sequence", recorded, replayed)
        check.comparison = COMPARISON_STRICT
        check.note = (check.note + "; " if check.note else "") + (
            f"turn boundaries unavailable ({exc}): compared in strict order"
        )
        return check
    recorded_turns = list(zip(recorded, turns, strict=True))
    want, got = _by_turn(recorded_turns), _by_turn(replayed_turns)
    differing = sorted(t for t in set(want) | set(got) if want.get(t) != got.get(t))
    note: str | None = None
    if differing:
        first = differing[0]
        note = (
            f"first difference in model turn {first} "
            f"({sum(want.get(first, Counter()).values())} recorded, "
            f"{sum(got.get(first, Counter()).values())} replayed in that turn; "
            f"{len(recorded)} recorded, {len(replayed)} replayed in all)"
        )
    else:
        want_order, got_order = _turn_order(recorded_turns), _turn_order(replayed_turns)
        reordered = sorted(t for t in want_order if want_order[t] != got_order.get(t))
        if reordered:
            note = (
                f"order within model turn {', '.join(str(t) for t in reordered)} differed "
                "(calls in one turn are compared as a multiset: parallel tool calls)"
            )
    if len(recorded) > MAX_LISTED_SEQUENCE or len(replayed) > MAX_LISTED_SEQUENCE:
        note = (note + "; " if note else "") + f"first {MAX_LISTED_SEQUENCE} entries listed"
    return FidelityCheck(
        "tool_call_sequence", not differing, _listed(recorded), _listed(replayed), note,
        comparison=COMPARISON_PER_TURN,
    )


def not_interceptable_tool_count(tool_calls: list[dict[str, Any]]) -> int:
    """How many recorded tool calls replay does not intercept: at replay they
    re-run live, unobserved."""
    return len(not_interceptable_tool_calls(tool_calls))


# ── verdict ──────────────────────────────────────────────────────────────────


def _live_check(
    report: ReplayContractReport, contract: dict[str, Any], tool_calls: list[dict[str, Any]]
) -> FidelityCheck:
    counts: dict[str, int] = {}
    for name in LIVE_COUNTERS:
        value = contract.get(name, getattr(report, name, 0))
        if isinstance(value, bool) or not isinstance(value, int):
            continue
        if value:
            counts[name] = value
    not_interceptable = not_interceptable_tool_count(tool_calls)
    if not_interceptable:
        counts["tool_calls_not_interceptable"] = not_interceptable
    note = None
    if counts:
        note = (
            "the replay made or could not intercept calls the capsule answers: "
            + ", ".join(f"{k}={v}" for k, v in counts.items())
        )
        if not_interceptable:
            names = report.not_interceptable_tools[:MAX_LISTED_LIVE_TOOLS]
            note += f" ({', '.join(names)})" if names else ""
    elif report.undeclared_deciding:
        # None was counted, and it is known that this count misses some.
        return FidelityCheck(
            "live_calls", None, 0, 0,
            "none was counted, but a tool replay does not intercept ran live or may have "
            "(undeclared_tool_calls)",
        )
    return FidelityCheck("live_calls", not counts, 0, sum(counts.values()), note)


def _echo_check(report: ReplayContractReport) -> FidelityCheck:
    checked = report.echo_matched + len(report.echo_mismatches)
    if not checked:
        return FidelityCheck(
            "tool_result_echo", None, None, None,
            "no undeclared tool result was echoed to a model (ADR-0306 D10)",
        )
    return FidelityCheck(
        "tool_result_echo", not report.echo_mismatches, checked, report.echo_matched,
        None if not report.echo_mismatches
        else f"{len(report.echo_mismatches)} tool result(s) differ from capture",
    )


def _undeclared_check(report: ReplayContractReport) -> FidelityCheck | None:
    """Did a served reply ask for a tool replay has no result for? ``None`` when none did.

    ``null``, never unequal: nothing was seen to differ, but what followed rests on a
    result the capsule does not hold. It decides the verdict when the tool ran live or may
    have; structured output and a hand-off run no tool, and are only reported.
    """
    counts = report.undeclared_tools
    if not counts:
        return None
    return FidelityCheck(
        "undeclared_tool_calls", None, 0, _listed(list(dict.fromkeys(n for n, _ in counts))),
        note_for(counts, report.undeclared_similar), enforced=report.undeclared_deciding,
    )


def _observation_check(report: ReplayContractReport) -> FidelityCheck:
    """A count of zero live calls means something only when the launched
    process is one the replay observes, and it reported that it was."""
    problem = report.launch_unobserved_reason
    if problem is None:
        return FidelityCheck(
            "observation", True,
            note="the launched Python process reported that its observers were installed",
        )
    return FidelityCheck(
        "observation", None,
        note=f"{problem}, so the absence of a counted live call says nothing",
    )


def coverage_gap_words(gaps: Iterable[Any]) -> str:
    """Name the ``network_observation_gaps``: what a process loaded, or a path it used."""
    names = [str(g) for g in gaps]
    native = [n for n in names if n not in UNOBSERVED_PATHS]
    parts = []
    if native:
        parts.append(f"native transport {', '.join(native)} loaded")
    parts += [f"a {n} connection made" for n in names if n in UNOBSERVED_PATHS]
    return " and ".join(parts)


def _unlisted_library_words(libraries: Iterable[str]) -> str:
    """Name the ``unlisted_native_libraries``, the first few of them."""
    names = sorted(libraries)
    more = f" and {len(names) - 5} more" if len(names) > 5 else ""
    return f"compiled code that can open connections ({', '.join(names[:5])}{more}) loaded"


def _coverage_check(report: ReplayContractReport) -> FidelityCheck | None:
    """``None`` when every process of the tree reported in and no gap is known.

    Otherwise "no live call was counted" does not show that none was made, so the check is
    ``null``, never unequal: nothing was seen to differ either.
    """
    coverage = report.network_observation_coverage
    if coverage == COVERAGE_COMPLETE:
        return None
    if coverage == COVERAGE_NONE:
        why = "no network observer reported in"
    elif report.network_observation_gaps or report.unlisted_native_libraries:
        parts = []
        if report.network_observation_gaps:
            parts.append(coverage_gap_words(sorted(report.network_observation_gaps)))
        if report.unlisted_native_libraries:
            parts.append(_unlisted_library_words(report.unlisted_native_libraries))
        why = f"{' and '.join(parts)} in an observed process, whose connections are not seen"
    elif report.child_processes_unobserved:
        why = f"{report.child_processes_unobserved} child process(es) did not report in"
    elif report.native_libraries_unexamined:
        why = (
            "compiled libraries could not be examined on this system, where only the listed "
            "native transports are recognised"
        )
    else:
        why = report.launch_unobserved_reason or "child processes were not counted"
    return FidelityCheck(
        "network_coverage", None, COVERAGE_COMPLETE, coverage,
        f"network_observation_coverage is {coverage}: {why}, so the live-call count is a "
        "lower bound and a live call cannot be ruled out",
    )


def unread_lines_note(unreadable: Mapping[str, int]) -> str:
    """The files and line counts a replay left out, worded the same in every mode."""
    lines = ", ".join(
        f"{n} line{'' if n == 1 else 's'} of {name}" for name, n in unreadable.items()
    )
    return (
        f"{lines} could not be read and had no part in this replay, so a recorded "
        "call may be missing from it"
    )


def _records_read_check(unreadable: Mapping[str, int] | None) -> FidelityCheck | None:
    """``None`` when every line of the recorded call streams was read.

    A skipped line may have been a call. The replay did not know of it, so nothing here
    compared it: the check is ``null``, never unequal.
    """
    if not unreadable:
        return None
    return FidelityCheck(
        "recorded_calls_read", None,
        note=f"{unread_lines_note(unreadable)} and from this comparison",
    )


def _request_outcomes(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The ``model_request`` events, those later shown to be swapped marked so."""
    swapped = {
        (ev.get("surface"), ev.get("call_index"))
        for ev in events if ev.get("event") == SWAPPED_REQUEST_EVENT
    }
    return [
        {**ev, "outcome": "mismatched", "swapped": True}
        if (ev.get("surface"), ev.get("call_index")) in swapped else ev
        for ev in events if ev.get("event") == "model_request"
    ]


def _served_identity_check(events: list[dict[str, Any]]) -> FidelityCheck | None:
    """``None`` unless a served reply or tool result is, or may be, another recorded
    call's.

    Neither is a divergence here, so the check is ``null``: the verdict is not
    ``faithful``, and nothing is reported unequal.
    """
    requests = _request_outcomes(events)
    swapped = [ev for ev in requests if ev.get("swapped")]
    unknown = [ev for ev in requests if ev.get("uncertain") and not ev.get("swapped")]
    uncertain = [
        ev for ev in events
        if ev.get("event") == "tool_mocked" and ev.get("answer_uncertain")
    ]
    if not swapped and not unknown and not uncertain:
        return None
    notes = []
    if swapped:
        listed = ", ".join(
            f"{ev.get('surface')}:{ev.get('model_call_id')}" for ev in swapped[:5]
        )
        if len(swapped) > 5:
            listed += f" (+{len(swapped) - 5} more)"
        notes.append(
            f"{len(swapped)} served call(s) sent exactly another recorded call's request, "
            "and the two calls finished in the other order than they were made, or each "
            f"was sent the other's, so their replies appear swapped: {listed}"
        )
    if unknown:
        notes.append(
            f"{len(unknown)} served call(s) may have been given another call's reply: their "
            "requests differ only in dates or times from more than one recorded request, "
            "and those calls finished in another order than they were made and were "
            f"answered differently: {_listed_requests(unknown)}"
        )
    if uncertain:
        listed = ", ".join(
            f"{ev.get('tool_name')}:{ev.get('record_id')}" for ev in uncertain[:5]
        )
        if len(uncertain) > 5:
            listed += f" (+{len(uncertain) - 5} more)"
        notes.append(
            f"{len(uncertain)} served MCP call(s) may have been given another call's result: "
            "calls of one tool with the same arguments, on one server or on another MCP "
            "server of the same or no name, ran at the same time, or were made on "
            "another connection than the recorded one, and were answered "
            f"differently: {listed}"
        )
    return FidelityCheck("served_call_identity", None, note="; ".join(notes))


def served_recorded_call(events: list[dict[str, Any]]) -> bool:
    """Was at least one recorded model or tool call served from the capsule?"""
    return any(ev.get("event") in SERVED_EVENTS for ev in events)


def _evidence_check(checks: list[FidelityCheck], events: list[dict[str, Any]]) -> FidelityCheck:
    """Was anything beyond the exit code actually compared?"""
    by_name = {c.name: c for c in checks}
    compared = []
    stdout = by_name.get("stdout_normalized_sha256")
    if stdout is not None and stdout.equal is not None and stdout.recorded != _sha(b""):
        compared.append("the recorded stdout")
    files = by_name.get("file_effects")
    if files is not None and files.equal is not None and files.content_compared:
        compared.append("recorded file(s) written again")
    if served_recorded_call(events):
        compared.append("served model or tool call(s)")
    if compared:
        return FidelityCheck("outcome_evidence", True, note="compared: " + ", ".join(compared))
    return FidelityCheck(
        "outcome_evidence", None,
        note="nothing beyond the exit code was compared: no recorded stdout, no content of "
        "a recorded file written again and no recorded model or tool call served",
    )


def _listed_requests(events: list[dict[str, Any]]) -> str:
    listed = ", ".join(
        f"{ev.get('surface')}#{int(ev.get('call_index') or 0) + 1}:"
        f"{ev.get('model_call_id')} ({', '.join(ev.get('fields') or [])})"
        for ev in events[:5]
    )
    return listed + (f" (+{len(events) - 5} more)" if len(events) > 5 else "")


def model_request_check(
    events: list[dict[str, Any]], *, enforced: bool = False
) -> FidelityCheck:
    """Did the replay send the recorded model requests?
    ``recorded`` counts the requests compared, ``replayed`` those that matched.
    ``null`` when any could not be compared and none differs. A request that
    differs only in dates or times counts as matched and is named in the note
    (a heuristic). *enforced*: the
    check decides the verdict once a served request exists (else advisory)."""
    name = "model_request_content"
    outcomes = _request_outcomes(events)
    differing = [ev for ev in outcomes if ev.get("outcome") == "mismatched"]
    time_only = [ev for ev in outcomes if ev.get("outcome") == TIME_ONLY_OUTCOME]
    matched = sum(1 for ev in outcomes if ev.get("outcome") == "matched")
    compared = len(differing) + len(time_only) + matched
    skipped = len(outcomes) - compared
    notes = []
    if differing:
        notes.append(
            f"{len(differing)} of {compared} compared model requests differ from the "
            "recording; the recorded responses were served anyway: "
            f"{_listed_requests(differing)}"
        )
    if time_only:
        notes.append(
            f"{TIME_ONLY_NOTE} in {len(time_only)} of {compared} compared requests, "
            f"counted as matched (heuristic): {_listed_requests(time_only)}"
        )
    if skipped:
        note = f"{skipped} served request(s) could not be compared"
        rewritten = sum(1 for ev in outcomes if ev.get("reason") == REQUEST_CHECK_REWRITTEN)
        if rewritten:
            note += (
                f"; {rewritten} of them hold values a masker or a PII token rewrote at "
                "capture, or follow a reply that does"
            )
        notes.append(note)
    if not outcomes:
        notes.append("no served model request to compare")
    equal = False if differing else True if compared and not skipped else None
    return FidelityCheck(
        name, equal, compared if outcomes else None,
        compared - len(differing) if outcomes else None, "; ".join(notes) or None,
        enforced=enforced and bool(outcomes),
    )


def stream_bytes_check(events: list[dict[str, Any]]) -> FidelityCheck | None:
    """Did the served streams carry the recorded content and tool-call argument
    strings, piece by piece, in chunks of the recorded kinds? ``None`` when no
    streamed call was served. ``recorded``
    counts the streams served, ``replayed`` those that did."""
    outcomes = [ev.get("bytes") for ev in events if ev.get("event") == "stream_served"]
    if not outcomes:
        return None
    differing = outcomes.count(BYTES_DIFFER)
    unrecorded = outcomes.count(BYTES_UNRECORDED)
    too_long = outcomes.count(BYTES_TOO_LONG)
    other_chunks = outcomes.count(BYTES_OTHER_CHUNKS)
    other_bytes = outcomes.count(BYTES_OTHER_BYTES)
    notes = []
    if differing:
        notes.append(
            f"{differing} served stream(s) differ from the recorded one in their content "
            "or tool-call argument strings, compared piece by piece"
        )
    if unrecorded:
        notes.append(
            f"{unrecorded} served stream(s) could not be compared: recorded before stream "
            "chunks were kept, or by a recorder that does not keep them; re-record to compare"
        )
    if too_long:
        notes.append(
            f"{too_long} served stream(s) could not be compared: more than {MAX_FRAGMENTS} "
            "fragments, which capture does not keep, so re-recording does not help"
        )
    if other_chunks:
        notes.append(
            f"{other_chunks} served stream(s) could not be compared in full: the recorded "
            "stream held chunks or blocks replay does not serve as they arrived (for "
            "example thinking, signature or citation blocks, or an extra delta field)"
        )
    if other_bytes:
        notes.append(
            f"{other_bytes} served Ollama or Bedrock stream(s) could not be rebuilt byte for "
            "byte from what was recorded (for example a field replay does not serve), so "
            "re-recording may not help"
        )
    scope = "checks where each stream was cut and how it was laid out, not the values in it"
    if any(str(ev.get("queue")).startswith("aws.bedrock")
           for ev in events if ev.get("event") == "stream_served"):
        scope += " (Bedrock's random padding field is ignored)"
    notes.append(scope)
    uncompared = unrecorded or too_long or other_chunks or other_bytes
    equal = False if differing else None if uncompared else True
    return FidelityCheck(
        "stream_bytes", equal, len(outcomes), outcomes.count(BYTES_EXACT),
        "; ".join(notes) or None,
    )


def _adapter_outcome_check(
    recorded_exit: int, events: list[dict[str, Any]], process_exit: int | None
) -> FidelityCheck:
    """The ``exit_code`` check of an adapter capsule re-run from its recorded
    process invocation: the first adapter run's outcome against the one the
    capsule recorded -- never the process's exit code, which it did not record."""
    ends = [
        ev for ev in events
        if ev.get("event") == "adapter_run_end" and ev.get("ordinal") == 1
    ]
    replayed = ends[0].get("exit_code") if ends else None
    if isinstance(replayed, bool) or not isinstance(replayed, int):
        return FidelityCheck(
            "exit_code", None, recorded_exit, None,
            "an adapter capsule records the outcome of its framework call, not the "
            "process exit code, and the replayed process reported no finished framework "
            f"call (the process exited {process_exit})",
        )
    return FidelityCheck(
        "exit_code", recorded_exit == replayed, recorded_exit, replayed,
        "the framework call's outcome: an adapter capsule records it, not the process "
        f"exit code (the replayed process exited {process_exit})",
    )


def compute_fidelity(
    *,
    capsule_dir: Path,
    manifest: dict[str, Any],
    model_calls: list[dict[str, Any]],
    tool_calls: list[dict[str, Any]],
    events: list[dict[str, Any]],
    report: ReplayContractReport,
    exit_code: int | None,
    run_error: dict[str, Any] | None,
    stdout: bytes | None,
    stderr: bytes | None,
    replay_capsule: Path | None,
    cwd: Path | None = None,
    home: Path | None = None,
    files_before: Mapping[str, tuple[int, int, int, int]] | None = None,
    enforce_requests: bool = False,
    reach: Reach | None = None,
    unreadable: Mapping[str, int] | None = None,
) -> Fidelity:
    """The fidelity verdict of one mocked replay (ADR-0321).

    ``failed``: the replayed command did not run to completion (timeout, launch
    error, dispatcher not installed). ``diverged``: any computed check is
    unequal. ``not_compared``: a required check (exit code, normalised stdout,
    file effects, observation, outcome evidence) could not be computed, the network
    observation coverage is not ``complete``, or a line of a recorded call stream could
    not be read, whatever the reason: unknown is never "not applicable".
    ``faithful``: none of these -- which needs positive evidence that every required
    comparison succeeded, that the launched process was observed and that something beyond
    the exit code was compared, never merely that no live call was counted.

    *cwd* / *home*: the directories the replayed process ran in, against which
    recorded file paths resolve (default: this process's). *reach*: the only
    directory the file checks of a confined replay may read. *unreadable*: per call
    stream, the lines that are in neither *model_calls* nor *tool_calls* because they
    could not be read.
    """
    completed = run_error is None or run_error.get("type") not in _NOT_COMPLETED_ERRORS
    recorded_exit = manifest.get("exit_code")
    if isinstance(recorded_exit, bool) or not isinstance(recorded_exit, int):
        exit_check = FidelityCheck(
            "exit_code", None, None, exit_code if completed else None,
            "capsule.yaml records no exit_code",
        )
    elif not completed:
        exit_check = FidelityCheck(
            "exit_code", None, recorded_exit, None,
            f"the replayed command did not exit on its own ({(run_error or {}).get('type')})",
        )
    elif manifest.get("capture_mode") == _ADAPTER_CAPTURE_MODE:
        exit_check = _adapter_outcome_check(recorded_exit, events, exit_code)
    else:
        exit_check = FidelityCheck(
            "exit_code", recorded_exit == exit_code, recorded_exit, exit_code
        )

    recorded_proof = load_proof(capsule_dir)
    replayed_proof = load_proof(replay_capsule) if replay_capsule is not None else None
    checks = [exit_check]
    for rel, raw, names in (
        (STDOUT_REF, stdout, (("stdout_normalized_sha256", True), ("stdout_sha256", False))),
        (STDERR_REF, stderr, (("stderr_sha256", False),)),
    ):
        recorded = recorded_stream(capsule_dir, manifest, rel, recorded_proof)
        replayed = replayed_stream(
            replay_capsule, rel, raw if completed else None, replayed_proof
        )
        for name, normalized in names:
            checks.append(_stream_check(
                name, recorded, replayed, recorded_proof, replayed_proof,
                normalized=normalized,
            ))
    if completed:
        run_cwd = cwd if cwd is not None else Path.cwd()
        run_home = home if home is not None else Path.home()
        writes = replay_written_paths(events)
        removals, removed = replay_removed_paths(events)
        checks.append(file_effects_check(
            capsule_dir, manifest, recorded_proof,
            cwd=run_cwd, home=run_home, replay_writes=writes, replay_removals=removals,
            replay_truncations=replay_truncated_paths(events),
            served_tools=any(
                ev.get("event") in ("tool_mocked", "tool_covered") for ev in events
            ),
            files_before=files_before, reach=reach,
        ))
        checks.append(replay_only_writes_check(
            capsule_dir, manifest, recorded_proof,
            cwd=run_cwd, home=run_home, replay_writes=writes, replay_removed=removed,
            reach=reach,
        ))
    else:
        checks.append(_uncompared_files("the replayed command did not run to completion"))

    checks.append(_sequence_check("model_call_sequence", *model_sequences(model_calls, events)))
    checks.append(tool_sequence_check(model_calls, tool_calls, events))
    requests = model_request_check(events, enforced=enforce_requests)
    checks.append(requests)
    stream_bytes = stream_bytes_check(events)
    if stream_bytes is not None:
        checks.append(stream_bytes)
    checks.append(FidelityCheck(
        "divergence", not report.diverged, 0, len(report.divergences), report.divergence_reason
    ))
    checks.append(_live_check(report, report.as_dict(), tool_calls))
    checks.append(_echo_check(report))
    undeclared = _undeclared_check(report)
    if undeclared is not None:
        checks.append(undeclared)
    checks.append(_observation_check(report))
    coverage = _coverage_check(report)
    if coverage is not None:
        checks.append(coverage)
    records_read = _records_read_check(unreadable)
    if records_read is not None:
        checks.append(records_read)
    identity = _served_identity_check(events)
    if identity is not None:
        checks.append(identity)
    checks.append(_evidence_check(checks, events))

    not_run_kinds = {str(d.get("kind")) for d in report.divergences} & _NOT_RUN_DIVERGENCES
    if not completed or not_run_kinds:
        reason = (
            (run_error or {}).get("message")
            if not completed
            else "the replay dispatcher could not be installed in the replayed process"
        )
        return Fidelity(verdict=VERDICT_FAILED, checks=checks, reason=reason)
    fidelity = Fidelity(verdict=VERDICT_FAITHFUL, checks=checks)
    # Known only when the launched process was observed; otherwise absent, never false.
    if any(c.name == "observation" and c.equal is True for c in checks):
        fidelity.recorded_call_substitution_exercised = served_recorded_call(events)
    if fidelity.failing_checks:
        fidelity.verdict = VERDICT_DIVERGED
    elif fidelity.uncompared_checks:
        fidelity.verdict = VERDICT_NOT_COMPARED
        if records_read is not None:
            fidelity.reason = records_read.note
        elif identity is not None:
            fidelity.reason = identity.note
        elif stream_bytes is not None and stream_bytes.equal is None:
            fidelity.reason = stream_bytes.note
        elif requests.enforced and requests.equal is None:
            fidelity.reason = requests.note
        elif undeclared is not None and undeclared.enforced:
            fidelity.reason = undeclared.note
        elif coverage is not None:
            fidelity.reason = coverage.note
    return fidelity
