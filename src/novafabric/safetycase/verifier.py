"""Safety-case verifier (ADR-0095, slice C1).

``verify_safety_case(case, capsule_dir)`` re-checks a compiled case against the
capsule it was built from:

1. **Artifact integrity.** Every :class:`Evidence` ``artifact_ref`` that points
   inside the bundle (``path_in_bundle`` not null) is re-hashed and compared to its
   recorded ``sha256``. External refs (``path_in_bundle`` null) are skipped — they
   are not in the bundle to re-hash.
2. **case_hash.** Recompute the canonical digest and compare it to the stored
   ``case_hash`` — a mutated body is detected.
3. **Invariant I1 — no naked claims.** A claim that is ``SUPPORTED``/``CONTESTED``/
   ``UNKNOWN`` must reference at least one child claim or evidence node (an argument
   strategy is not support by itself). A case lists a claim's argument strategy, not
   the claims argued under it, so those come from the template named by
   ``template_id``; an unknown template fails. A claim with no support and no
   ``UNSUPPORTED`` flag is a naked claim and fails, as do a claim stated stronger
   than its weakest child claim, and a claim argued through its strategy with one of
   those child claims missing from the case. Every reference
   must resolve: ``evidence_ids`` to Evidence nodes, ``children`` to claims or
   argument strategies, ``top_claim_id`` to a claim (review misc-1-03).
4. **Replay claims.** A claim stored SUPPORTED on a replay attestation is re-judged from the
   attestation file with the rule the compiler uses (no key needed: the signature was checked
   when the case was compiled and the file's digest is re-checked above). A case compiled
   before replay claims were checked against a comparison can hold one the file does not back;
   it is reported as *stale*, not tampered: the case is intact, rebuild it.
5. **Subject.** The case must describe *this* capsule: ``subject.capsule_hash`` is
   the SHA-256 of its ``capsule.yaml`` now, and a capsule directory named by a ULID
   is among ``subject.run_ids``. ``case_hash`` is an unkeyed self-hash anyone can
   recompute, so without this a case built for — or forged against — another
   capsule verified (review misc-1-03).

Artifact paths come from the case file, which is untrusted: each is read through
the capsule's no-follow reader, so an absolute path, a ``..`` or a link is refused,
and hashed in chunks (review misc-1-04).

``verify_exit_code`` maps a verdict to a process exit code for CLI use.
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath

from novafabric._capped_list import CappedList
from novafabric._capsule_fs import (
    CapsuleEntryError,
    CapsuleFileTooLargeError,
    CapsuleSpecialFileError,
    open_capsule_file,
    read_capsule_file,
)
from novafabric.capsule.ulid_util import is_valid_ulid
from novafabric.safetycase.compiler import (
    _STATE_STRENGTH,
    REPLAY_RULES,
    judge_replay_predicate,
)
from novafabric.safetycase.models import (
    ArgumentStrategy,
    BackingState,
    Claim,
    Evidence,
    EvidenceKind,
    SafetyCase,
)
from novafabric.safetycase.templates import (
    ClaimSpec,
    TemplateError,
    iter_claims,
    load_template,
)

_OPERATION = "nova safety-case verify"
_CHUNK = 1 << 20
#: The most of an id, a path or a reason that a failure message quotes. A case file can
#: name one long text from many places, and each place makes a message.
_MAX_QUOTED = 256
_NOT_AN_ATTESTATION = "its replay attestation cannot be read as an attestation"


def _shown(text: str) -> str:
    return text if len(text) <= _MAX_QUOTED else f"{text[:_MAX_QUOTED]}…"


@dataclass
class Verdict:
    """The outcome of verifying a safety case."""

    case_hash_ok: bool = True
    i1_ok: bool = True
    artifact_failures: list[str] = field(default_factory=list)
    i1_failures: list[str] = field(default_factory=list)
    subject_failures: list[str] = field(default_factory=list)
    #: Replay claims stored SUPPORTED that their attestation no longer backs (the case is
    #: intact but was compiled under an older rule; rebuild it).
    stale_failures: list[str] = field(default_factory=list)
    #: Evidence that names nothing in the capsule, so no artifact of it was re-hashed.
    unchecked_artifacts: int = 0
    #: Evidence that names a file of the capsule, which was looked up to be re-hashed.
    checked_artifacts: int = 0

    @property
    def intact(self) -> bool:
        """The case itself verifies: hash, artifacts, I1 and subject (staleness aside)."""
        return (
            self.case_hash_ok
            and self.i1_ok
            and not self.artifact_failures
            and not self.subject_failures
        )

    @property
    def ok(self) -> bool:
        return self.intact and not self.stale_failures

    def summary(self) -> str:
        unchecked = (
            f"; {self.unchecked_artifacts} artifact(s) not checked (not in the capsule)"
            if self.unchecked_artifacts
            else ""
        )
        if self.ok:
            if unchecked:
                return f"safety case OK: case_hash matches, I1 holds{unchecked}"
            if not self.checked_artifacts:
                return (
                    "safety case OK: case_hash matches, I1 holds; the case names no "
                    "artifact, so none was checked"
                )
            return "safety case OK: artifacts verified, case_hash matches, I1 holds"
        if self.intact:
            return (
                "safety case STALE: it is intact, but "
                + "; ".join(self.stale_failures)
                + " — rebuild it with `nova safety-case build`"
                + unchecked
            )
        parts: list[str] = []
        if not self.case_hash_ok:
            parts.append("case_hash mismatch (body tampered)")
        if self.artifact_failures:
            parts.append(
                f"{len(self.artifact_failures)} artifact failure(s): "
                + "; ".join(self.artifact_failures)
            )
        if not self.i1_ok:
            parts.append("invariant I1 violated: " + "; ".join(self.i1_failures))
        if self.subject_failures:
            parts.append("subject mismatch: " + "; ".join(self.subject_failures))
        if self.stale_failures:
            parts.append("stale replay claim(s): " + "; ".join(self.stale_failures))
        return "safety case FAILED: " + " | ".join(parts) + unchecked


def verify_safety_case(
    case: SafetyCase,
    capsule_dir: Path,
    *,
    check: Callable[[], None] | None = None,
    name_errors: bool = True,
    max_attestation_bytes: int | None = None,
    max_failures: int | None = None,
    may_read: Callable[[str], bool] | None = None,
) -> Verdict:
    """Re-verify a compiled safety case against its capsule.

    Each artifact is hashed once, and each attestation judged once for each replay scope,
    however many nodes name it.
    *check* is called in every loop and may raise to stop. With ``name_errors=False`` a
    failure says what was refused and leaves out the error's own text, which can hold a
    path of this host. Each list of failures keeps at most *max_failures* (at least 1);
    a message quotes at most the first 256 characters of an id or a path.

    With *may_read*, for a caller who is not shown the whole capsule, an artifact path it
    answers ``False`` to is refused without being looked at, and a folder or special file
    is reported as missing: neither answer depends on what is there.

    Raises:
        CapsuleFileTooLargeError: an attestation is over *max_attestation_bytes*.
    """
    verdict = Verdict(
        artifact_failures=CappedList(max_failures), i1_failures=CappedList(max_failures)
    )
    look = check or (lambda: None)

    def why(exc: Exception) -> str:
        return f": {exc}" if name_errors else ""

    hashes: dict[str, str] = {}
    absent: tuple[type[Exception], ...] = (FileNotFoundError,)
    if may_read is not None:
        absent += (CapsuleSpecialFileError,)

    # 1. recompute case_hash over the canonical body
    verdict.case_hash_ok = case.case_hash == case.compute_case_hash()

    # 2. re-hash each in-bundle evidence artifact
    for node in case.nodes:
        look()
        if not isinstance(node, Evidence):
            continue
        ref = node.artifact_ref
        if ref.path_in_bundle is None:
            verdict.unchecked_artifacts += 1  # external: not in the bundle to re-hash
            continue
        # One name for "a", "./a" and "a//", so one file is hashed once.
        member = PurePosixPath(ref.path_in_bundle).as_posix()
        refused = (
            f"{_shown(node.id)}: artifact path {_shown(ref.path_in_bundle)!r} refused"
        )
        verdict.checked_artifacts += 1
        if may_read is not None and not may_read(member):
            verdict.artifact_failures.append(refused)
            continue
        try:
            actual = hashes.get(member)
            if actual is None:
                actual = hashes[member] = _hash_capsule_file(capsule_dir, member, look)
        except absent:
            verdict.artifact_failures.append(
                f"{_shown(node.id)}: missing artifact {_shown(ref.path_in_bundle)}"
            )
            continue
        except (ValueError, CapsuleEntryError, OSError) as exc:
            if check is not None and isinstance(exc, TimeoutError):
                raise  # an OSError, but the caller's deadline and not a refused path
            verdict.artifact_failures.append(f"{refused}{why(exc)}")
            continue
        if actual != ref.sha256:
            verdict.artifact_failures.append(
                f"{_shown(node.id)}: digest mismatch for {_shown(ref.path_in_bundle)}"
            )

    # 3. invariant I1 — no naked claims, and every reference resolves
    evidence_ids = {n.id for n in case.nodes if isinstance(n, Evidence)}
    structural_ids = {n.id for n in case.nodes if isinstance(n, (Claim, ArgumentStrategy))}
    # strongest first, so a repeated claim id counts at its weakest state
    claim_states = {
        n.id: n.backing_state
        for n in sorted(
            (n for n in case.nodes if isinstance(n, Claim)),
            key=lambda n: _STATE_STRENGTH[n.backing_state],
            reverse=True,
        )
    }
    specs: dict[str, ClaimSpec] = {}
    try:
        specs = {c.id: c for c in iter_claims(load_template(case.template_id))}
    except TemplateError as exc:
        verdict.i1_failures.append(f"claim tree cannot be checked{why(exc)}")
    if case.top_claim_id not in claim_states:
        verdict.i1_failures.append(
            f"top_claim_id {_shown(case.top_claim_id)!r} names no claim"
        )
    for node in case.nodes:
        look()
        if not isinstance(node, Claim):
            continue
        name = _shown(node.id)
        for ref_id in node.evidence_ids:
            look()
            if ref_id not in evidence_ids:
                verdict.i1_failures.append(
                    f"{name}: evidence {_shown(ref_id)!r} does not exist"
                )
        for ref_id in node.children:
            look()
            if ref_id not in structural_ids:
                verdict.i1_failures.append(f"{name}: child {_shown(ref_id)!r} does not exist")
        supported_states = {
            BackingState.SUPPORTED,
            BackingState.CONTESTED,
            BackingState.UNKNOWN,
        }
        listed = [c for c in node.children if c in claim_states]
        # An argument strategy supports a claim only through the claims the
        # template argues under it.
        spec = specs.get(node.id)
        expected = [c.id for c in spec.children] if spec else []
        argued = (
            spec is not None
            and spec.strategy is not None
            and spec.strategy.id in node.children
        )
        present = [c for c in expected if c in claim_states]
        support = listed or (argued and present)
        if argued or present:
            verdict.i1_failures.extend(
                f"{name}: child claim {c!r} of the template is not in the case"
                for c in expected
                if c not in claim_states
            )
        child_states = [claim_states[c] for c in {*listed, *expected} if c in claim_states]
        if node.backing_state in supported_states and not (support or node.evidence_ids):
            verdict.i1_failures.append(
                f"{name}: {node.backing_state.value} claim with no child claim "
                "and no evidence (naked claim)"
            )
        if child_states:
            weakest = min(child_states, key=lambda s: _STATE_STRENGTH[s])
            if _STATE_STRENGTH[node.backing_state] > _STATE_STRENGTH[weakest]:
                verdict.i1_failures.append(
                    f"{name}: {node.backing_state.value} is stronger than its "
                    f"weakest child claim ({weakest.value})"
                )
    verdict.i1_ok = not verdict.i1_failures

    # 4. the case describes this capsule
    verdict.subject_failures = _subject_failures(case, capsule_dir, name_errors)

    # 5. replay claims still backed by their attestation
    verdict.stale_failures = _stale_replay_claims(
        case, capsule_dir, specs, look, max_attestation_bytes, max_failures, may_read
    )

    # Plain lists again: ``dataclasses.asdict`` rebuilds a list by its own type.
    verdict.artifact_failures = list(verdict.artifact_failures)
    verdict.i1_failures = list(verdict.i1_failures)
    verdict.stale_failures = list(verdict.stale_failures)
    return verdict


def _stale_replay_claims(
    case: SafetyCase,
    capsule_dir: Path,
    specs: dict[str, ClaimSpec],
    check: Callable[[], None],
    max_bytes: int | None,
    most: int | None,
    may_read: Callable[[str], bool] | None,
) -> list[str]:
    """Claims stored SUPPORTED on a replay attestation that the file does not back now."""
    evidence = {n.id: n for n in case.nodes if isinstance(n, Evidence)}
    try:
        manifest = read_capsule_file(capsule_dir, "capsule.yaml", operation=_OPERATION)
    except FileNotFoundError:
        manifest = b""  # the subject check takes this for an empty manifest: judged below
    except (ValueError, CapsuleEntryError, OSError):
        return []  # the subject check reports it
    current = hashlib.sha256(manifest).hexdigest()
    stale: CappedList[str] = CappedList(most)
    # Only the judgement is kept: a predicate can be as large as its file.
    judged: dict[tuple[str, str], tuple[BackingState, str]] = {}
    for claim in case.nodes:
        if not isinstance(claim, Claim) or claim.backing_state is not BackingState.SUPPORTED:
            continue
        for ev_id in claim.evidence_ids:
            check()
            ev = evidence.get(ev_id)
            if (
                ev is None
                or ev.evidence_kind is not EvidenceKind.REPLAY_ATTESTATION
                or ev.artifact_ref.path_in_bundle is None
            ):
                continue
            spec = specs.get(claim.id)
            scope = spec.binding_spec.replay_scope if spec and spec.binding_spec else "equivalence"
            member = PurePosixPath(ev.artifact_ref.path_in_bundle).as_posix()
            if not manifest.strip():  # nothing for an attestation to be bound to
                state = BackingState.UNKNOWN
                why = "there is no capsule.yaml to judge its replay attestation against"
            elif may_read is not None and not may_read(member):
                state, why = BackingState.UNKNOWN, _NOT_AN_ATTESTATION
            else:
                if (member, scope) not in judged:
                    judged[member, scope] = _judge_attestation(
                        capsule_dir, member, scope, current, max_bytes
                    )
                state, why = judged[member, scope]
            if _STATE_STRENGTH[state] < _STATE_STRENGTH[claim.backing_state]:
                stale.append(
                    f"{_shown(claim.id)} is stored SUPPORTED but "
                    f"{why[:1].lower()}{why[1:]} "
                    f"(now {state.value})"
                )
    return stale


def _judge_attestation(
    capsule_dir: Path, rel: str, scope: str, current: str, max_bytes: int | None
) -> tuple[BackingState, str]:
    """What the attestation at *rel* backs for a claim of *scope*, and why not more."""
    predicate = _attestation_predicate(capsule_dir, rel, max_bytes)
    if predicate is None:
        return BackingState.UNKNOWN, _NOT_AN_ATTESTATION
    state, _, reason = judge_replay_predicate(predicate, scope, current)
    return state, _shown((reason or "the replay attestation does not back it").rstrip("."))


def _attestation_predicate(
    capsule_dir: Path, rel: str, max_bytes: int | None = None
) -> dict[str, object] | None:
    """The predicate of the DSSE-wrapped re-performance statement at *rel*, unverified."""
    try:
        envelope = json.loads(
            read_capsule_file(capsule_dir, rel, operation=_OPERATION, max_bytes=max_bytes)
        )
        statement = json.loads(base64.b64decode(envelope["payload"]))
        predicate = statement["predicate"]
    except CapsuleFileTooLargeError:
        raise  # skipped, the claim would pass as if its attestation still backed it
    except (ValueError, KeyError, TypeError, RecursionError, CapsuleEntryError, OSError):
        return None
    return predicate if isinstance(predicate, dict) else None


def _hash_capsule_file(
    capsule_dir: Path, rel: str, check: Callable[[], None] = lambda: None
) -> str:
    """``sha256:<hex>`` of capsule file *rel*, read no-follow and in bounded chunks."""
    digest = hashlib.sha256()
    with open_capsule_file(capsule_dir, rel, operation=_OPERATION) as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            check()
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def _subject_failures(case: SafetyCase, capsule_dir: Path, name_errors: bool) -> list[str]:
    failures: list[str] = []
    try:
        manifest = read_capsule_file(capsule_dir, "capsule.yaml", operation=_OPERATION)
    except FileNotFoundError:
        manifest = b""  # the compiler hashes an absent manifest as empty, too
    except (ValueError, CapsuleEntryError, OSError) as exc:
        return [f"capsule.yaml not read: {exc}" if name_errors else "capsule.yaml not read"]
    current = "sha256:" + hashlib.sha256(manifest).hexdigest()
    if case.subject.capsule_hash != current:
        failures.append(
            "subject.capsule_hash is not this capsule's capsule.yaml — the case was "
            "built for another capsule, or the capsule changed since"
        )
    if is_valid_ulid(capsule_dir.name) and capsule_dir.name not in case.subject.run_ids:
        failures.append(f"run {capsule_dir.name} is not among subject.run_ids")
    return failures


def verify_exit_code(verdict: Verdict) -> int:
    """Map a verdict to a process exit code.

    0 — OK; 3 — case_hash mismatch; 4 — artifact failure; 5 — I1 violation;
    6 — the case's subject is not this capsule; 7 — the case is intact but holds a
    replay claim its attestation no longer backs (stale: rebuild it). The first failing
    check (in that order) determines the code.
    """
    if verdict.ok:
        return 0
    if not verdict.case_hash_ok:
        return 3
    if verdict.artifact_failures:
        return 4
    if not verdict.i1_ok:
        return 5
    if verdict.subject_failures:
        return 6
    return 7


def verification_record(verdict: Verdict) -> dict[str, object]:
    """*verdict* as ``nova safety-case verify --json`` prints it."""
    return {
        "ok": verdict.ok,
        "intact": verdict.intact,
        "exit_code": verify_exit_code(verdict),
        "summary": verdict.summary(),
        **asdict(verdict),
    }


STALE_NOTE = (
    "stale: this case was compiled before replay claims were checked against the comparison "
    "evidence, so the claim is not shown as supported; rebuild it with `nova safety-case "
    "build` and re-verify"
)


def unchecked_replay_claims(case: SafetyCase) -> dict[str, str]:
    """Claims a reader without the capsule cannot take as supported, with why.

    A claim stored SUPPORTED on a replay attestation in a case that does not carry the
    current replay rule (:data:`REPLAY_RULES`) was not checked against a comparison when it
    was compiled, and the claims that rest on it with it. Empty for a current case.
    """
    if case.created_by.replay_rules == REPLAY_RULES:
        return {}
    evidence = {n.id: n for n in case.nodes if isinstance(n, Evidence)}
    flagged = {
        c.id: STALE_NOTE
        for c in case.nodes
        if isinstance(c, Claim)
        and c.backing_state is BackingState.SUPPORTED
        and any(
            (ev := evidence.get(i)) is not None
            and ev.evidence_kind is EvidenceKind.REPLAY_ATTESTATION
            for i in c.evidence_ids
        )
    }
    if not flagged:
        return {}
    try:
        specs = {c.id: c for c in iter_claims(load_template(case.template_id))}
    except TemplateError:
        return flagged
    changed = True
    while changed:  # a claim rests on its children: withdraw it with them
        changed = False
        for claim_id, spec in specs.items():
            if claim_id in flagged:
                continue
            if any(child.id in flagged for child in spec.children):
                node = case.get_claim(claim_id)
                if node is not None and node.backing_state is BackingState.SUPPORTED:
                    flagged[claim_id] = "stale: it rests on a replay claim that is stale"
                    changed = True
    return flagged


PRESENTATION_WITHDRAWN = "stale-replay-claims-withdrawn"
PRESENTATION_STORED = "stored-not-a-statement-of-support"


def present_case(case: SafetyCase) -> SafetyCase:
    """*case* as a reader should see it: stale replay claims shown UNKNOWN with the reason.

    Presentation only; the case on disk is not changed. The result names the withdrawn claims
    in ``stale_replay_claims`` and carries a recomputed ``case_hash`` over what it shows, so an
    exported file is a valid case of its own. A case with nothing to withdraw is returned as is.
    """
    flagged = unchecked_replay_claims(case)
    if not flagged:
        return case
    nodes = [
        n.model_copy(
            update={"backing_state": BackingState.UNKNOWN, "contest_reason": flagged[n.id]}
        )
        if isinstance(n, Claim) and n.id in flagged
        else n
        for n in case.nodes
    ]
    update: dict[str, object] = {
        "nodes": nodes,
        "presentation": PRESENTATION_WITHDRAWN,
        "stale_replay_claims": sorted(flagged),
    }
    root = case.get_claim(case.top_claim_id)
    if (
        case.residual_risk is not None
        and root is not None
        and root.id in flagged
        and "Top claim backing_state" not in case.residual_risk.caveat
    ):
        caveat = (case.residual_risk.caveat + " Top claim backing_state is UNKNOWN.").strip()
        update["residual_risk"] = case.residual_risk.model_copy(update={"caveat": caveat})
    return case.model_copy(update=update).with_case_hash()


def stored_case(case: SafetyCase) -> SafetyCase:
    """*case* exactly as compiled, marked as history and naming the claims that would be stale."""
    flagged = unchecked_replay_claims(case)
    return case.model_copy(
        update={
            "presentation": PRESENTATION_STORED,
            "stale_replay_claims": sorted(flagged) if flagged else None,
        }
    )
