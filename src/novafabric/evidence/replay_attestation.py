"""Deterministic Replay Attestation (ADR-0094 B, ``evidence/replay_attestation.py``).

A signed reproducibility certificate for a NovaFabric replay. It is an
**additive superset** of :class:`ReperformanceAttestation`
(``evidence/reperformance.py``, ADR-0087) — an extension, not a fork: every
existing re-performance field is carried unchanged, and the new fields add a
``determinism_class``, the ``pinned`` model/env block that justifies the class,
a ``bounded_equivalence`` record, an ``input_authorization``, and a
``ledger_ref`` back-link (B → A) to the ledger checkpoint that sealed the run.

The certificate matches ``schemas/replay-attestation.schema.json`` and is wrapped
as an in-toto predicate ``https://novafabric.io/replay-attestation/v0`` —
never a third top-level format (ADR-0034).

Determinism classification (normative downgrade rule, ADR-0094 §B):

- **BIT_EXACT** — a *measured* ``original == replay`` digest pair, from a replay
  that actually executed, AND every required pin concrete (model digest + seed +
  temperature present, deterministic lock mode);
- **BOUNDED_EQUIVALENT** — a *measured* named metric distance ``<= threshold``
  (``>= threshold`` when ``higher_is_closer``). No replay mode measures one between an
  original run and its replay today, so the signer refuses to issue it;
- **NON_DETERMINISTIC** — *no determinism guarantee was established*: any required pin
  null/missing, no measured comparison, a mismatch with no bounded metric, or a distance
  outside the threshold. It is not a finding that the run is nondeterministic.

Eligibility is not execution evidence. ``--mode exact`` checks the recorded run's
preconditions and re-executes nothing, so an ``exact`` verdict alone supports no
equivalence class; :func:`classify_match_verdict` returns ``NON_DETERMINISTIC``
for it, and :func:`attest_replay` refuses to sign ``BIT_EXACT`` or
``BOUNDED_EQUIVALENT`` unless the certificate carries the measurement that backs
the claim (:func:`check_claim_is_backed`). A ``BIT_EXACT`` measurement is not taken
from a caller's word: the signer re-derives the digest pair from the original and
replay capsules (``evidence/measured_outcome.py``) and refuses a pair they do not
produce. Certificates signed before this rule
are unchanged and still parse, validate and verify.
"""

from __future__ import annotations

import math
import os
import re
from pathlib import Path
from typing import Any, Literal, TypeVar

import yaml
from pydantic import BaseModel, Field

from novafabric import _bounded_yaml
from novafabric._capsule_fs import read_required_capsule_member
from novafabric.capture.record_roles import read_logical_model_calls
from novafabric.evidence.comparison_support import binding_problems, comparison_backs_match
from novafabric.evidence.intoto import dsse_sign, make_intoto_statement
from novafabric.evidence.measured_outcome import (
    MeasuredComparison,
    UnsupportedEquivalenceError,
    measure_comparison,
)
from novafabric.evidence.reperformance import ReperformanceAttestation

REPLAY_ATTESTATION_PREDICATE_TYPE = "https://novafabric.io/replay-attestation/v0"

DeterminismClass = Literal["BIT_EXACT", "BOUNDED_EQUIVALENT", "NON_DETERMINISTIC"]
LockMode = Literal["deterministic", "best-effort"]

#: A concrete digest pin, as ``schemas/replay-attestation.schema.json`` ``Sha256`` defines it.
_SHA256_RE = re.compile(r"sha256:[0-9a-f]{64}")

_T = TypeVar("_T")


class PinnedModel(BaseModel):
    """Model identity + sampling pins (from ``model-call.schema.json``)."""

    request_model: str
    response_model: str
    model_digest: str | None = None
    seed: int | None = None
    temperature: float | None = None
    top_p: float | None = None


class PinnedEnv(BaseModel):
    """Environment pins (from ``environment.schema.json``)."""

    lock_mode: LockMode
    container_image_digest: str | None = None
    python_lock_file_hash: str | None = None
    inference_deterministic: bool | None = None


class PinnedBlock(BaseModel):
    """The pinned dimensions that justify the determinism class."""

    model: PinnedModel
    env: PinnedEnv


class BoundedEquivalence(BaseModel):
    """Quantitative bound that justifies ``BOUNDED_EQUIVALENT``."""

    metric: str
    distance: float
    threshold: float
    higher_is_closer: bool | None = None


class InputAuthorization(BaseModel):
    """Binds the certificate to a specific authorized input set."""

    inputs_digest: str
    authorized_by: str | None = None
    authorized_at: str | None = None


class LedgerRef(BaseModel):
    """B → A back-link to the ledger checkpoint that sealed the source run."""

    checkpoint_id: str
    capsule_id: str | None = None
    merkle_root: str | None = None


class ReplayAttestation(BaseModel):
    """Signed reproducibility certificate (``replay-attestation`` v0.1)."""

    schema_version: str = "0.1.0"
    run_id: str
    capsule_hash: str
    replayed_at: str
    replay_mode: Literal["forensic", "mocked", "semantic", "exact", "intervention"]
    outcome_digest: str
    match: Literal["exact", "semantic-match", "mismatch", "not-compared"]
    determinism_class: DeterminismClass
    pinned: PinnedBlock
    bounded_equivalence: BoundedEquivalence | None = None
    comparison: MeasuredComparison | None = None
    #: The fidelity comparison a ``semantic-match`` rests on, carried from the base record.
    fidelity: dict[str, Any] | None = None
    input_authorization: InputAuthorization | None = None
    ledger_ref: LedgerRef | None = None
    reasons: list[str] | None = None
    replayer: dict[str, str] | None = Field(
        default_factory=lambda: {"name": "novafabric", "version": "unknown"}
    )
    notes: str | None = None
    extensions: dict[str, Any] | None = None

    def to_record(self) -> dict[str, Any]:
        """Schema-valid record (drops unset optional blocks)."""
        return self.model_dump(exclude_none=True)


def _is_fully_pinned(pinned: PinnedBlock) -> list[str]:
    """Return the list of missing required-for-BIT_EXACT pins (empty = fully pinned)."""
    missing: list[str] = []
    if pinned.model.model_digest is None:
        missing.append("model_digest")
    if pinned.model.seed is None:
        missing.append("seed")
    # The schema: an unpinned temperature precludes BIT_EXACT. ``temperature`` is
    # None when any logical call lacks one, carries a non-finite one, or the calls
    # disagree (pinned_block_from_capsule).
    if pinned.model.temperature is None:
        missing.append("temperature")
    if pinned.env.lock_mode != "deterministic":
        missing.append("lock_mode!=deterministic")
    return missing


def classify_determinism(
    original_outcome_digest: str,
    replay_outcome_digest: str,
    pinned: PinnedBlock,
    *,
    bounded_metric: str | None = None,
    distance: float | None = None,
    threshold: float | None = None,
    higher_is_closer: bool = False,
) -> DeterminismClass:
    """Classify the reproducibility property of a replay.

    - ``BIT_EXACT`` iff two **measured** (non-blank) digests are equal AND the
      environment is fully pinned deterministic. The caller owns the measurement:
      this function compares the strings it is given and cannot tell a digest from
      a placeholder, so a certificate to be signed goes through
      :func:`check_claim_is_backed`, which does;
    - ``BOUNDED_EQUIVALENT`` iff a named metric distance is within threshold;
    - ``NON_DETERMINISTIC`` otherwise.
    """
    fully_pinned = not _is_fully_pinned(pinned)
    measured = bool(original_outcome_digest.strip() and replay_outcome_digest.strip())
    if measured and original_outcome_digest == replay_outcome_digest and fully_pinned:
        return "BIT_EXACT"

    if (
        bounded_metric is not None
        and distance is not None
        and threshold is not None
        and bounded_metric.strip()
        and math.isfinite(distance)
        and math.isfinite(threshold)
    ):
        within = distance >= threshold if higher_is_closer else distance <= threshold
        if within:
            return "BOUNDED_EQUIVALENT"

    return "NON_DETERMINISTIC"


def _sha256_pin(value: object) -> str | None:
    """*value* when it is a concrete ``sha256:<64 lowercase hex>`` digest, else ``None``."""
    return value if isinstance(value, str) and _SHA256_RE.fullmatch(value) else None


def _int_pin(value: object) -> int | None:
    """*value* when it is an integer (not a bool), else ``None``."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _number_pin(value: object) -> float | None:
    """*value* when it is a finite number (not a bool), else ``None``.

    ``json.loads`` reads ``NaN`` and ``Infinity`` from ``model-calls.jsonl``, and
    ``json.dumps`` writes them back: a non-finite temperature reached the signed
    certificate as a ``NaN`` token, which is not JSON (RFC 8259), so a strict
    verifier cannot parse the payload it is asked to trust.
    """
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            number = float(value)
        except OverflowError:  # an int too large for a float
            return None
        return number if math.isfinite(number) else None
    return None


def _shared_pin(values: list[_T | None]) -> _T | None:
    """The pin when **every** call carries the **same** one, else ``None``.

    One unpinned call makes the run unpinned: a pin read from the first call
    alone would certify the calls after it without looking at them. Calls
    pinned to different values make it unpinned too: the certificate has one
    ``model_digest``, one ``seed`` and one ``temperature``, and reporting the first call's would
    sign a statement that is false for the others (a run whose second call
    answered from another model, under the first model's digest).
    """
    if not values or any(v is None for v in values):
        return None
    first = values[0]
    return first if all(v == first for v in values) else None


def _mapping(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def pinned_block_from_capsule(capsule_dir: Path) -> PinnedBlock:
    """Extract the pinned model/env dimensions recorded in a capsule.

    Reads every logical record of ``model-calls.jsonl`` (OTel ``gen_ai.*`` pins,
    plus the optional ``model_digest`` extension) and ``env.lock`` (lock mode,
    container image digest, python lock-file hash, inference determinism).
    The model ids and top_p describe the first logical call; ``model_digest``,
    ``seed`` and ``temperature`` are reported only when **every** logical call
    carries the same one, so a single unpinned call, or calls pinned to
    different digests, seeds or temperatures, preclude ``BIT_EXACT``.
    Missing values, and values of the wrong type or shape (a digest that is
    not ``sha256:<hex>``, a seed that is not an integer), are recorded as
    ``None`` — never fabricated — which honestly precludes ``BIT_EXACT`` via
    the normative downgrade rule.
    """
    model = PinnedModel(request_model="unknown", response_model="unknown")
    calls_path = capsule_dir / "model-calls.jsonl"
    if os.path.lexists(calls_path):
        # ADR-0305: LOGICAL calls only -- a transport record only mirrors
        # the request model, never the model that actually answered. A stream
        # that is present but unusable raises CapsuleRequiredFileError.
        calls = read_logical_model_calls(calls_path, required=True)
        if calls:
            first = calls[0]
            model = PinnedModel(
                request_model=str(first.get("gen_ai.request.model", "unknown")),
                # Never the requested model: that would sign for a model nothing named.
                response_model=str(first.get("gen_ai.response.model", "unknown")),
                model_digest=_shared_pin([_sha256_pin(c.get("model_digest")) for c in calls]),
                seed=_shared_pin([_int_pin(c.get("gen_ai.request.seed")) for c in calls]),
                temperature=_shared_pin(
                    [_number_pin(c.get("gen_ai.request.temperature")) for c in calls]
                ),
                top_p=_number_pin(first.get("gen_ai.request.top_p")),
            )

    env = PinnedEnv(lock_mode="best-effort")
    # Present but unusable (a link, FIFO, directory): CapsuleRequiredFileError,
    # never a signed attestation that silently downgrades to best-effort.
    capsule_text = read_required_capsule_member(
        capsule_dir / "env.lock", operation="replay attestation"
    )
    if capsule_text is not None:
        try:
            data = _bounded_yaml.safe_load(capsule_text) or {}
        except _bounded_yaml.YamlLimitError:
            raise
        except yaml.YAMLError:
            data = {}
        if isinstance(data, dict):
            mode = data.get("mode")
            container = _mapping(data.get("container"))
            python = _mapping(data.get("python"))
            inference = _mapping(_mapping(data.get("hardware")).get("inference"))
            deterministic = inference.get("deterministic")
            env = PinnedEnv(
                lock_mode=mode if mode == "deterministic" else "best-effort",
                container_image_digest=_sha256_pin(container.get("image_digest")),
                python_lock_file_hash=_sha256_pin(python.get("lock_file_hash")),
                inference_deterministic=(
                    deterministic if isinstance(deterministic, bool) else None
                ),
            )
    return PinnedBlock(model=model, env=env)


def _digest_hex(value: str) -> str | None:
    """The 64 lowercase hex digits of a ``[sha256:]<hex>`` digest, else ``None``."""
    hex_digits = value.removeprefix("sha256:")
    return hex_digits if re.fullmatch(r"[0-9a-f]{64}", hex_digits) else None


def _comparison_problems(comparison: MeasuredComparison) -> list[str]:
    """Why *comparison* is not a measurement (empty = it is one).

    A placeholder, a blank, or a digest that is not a SHA-256 is not something a
    replay produced, and ``executed`` is the claim that a run happened at all.
    """
    problems: list[str] = []
    if not comparison.executed:
        problems.append(
            "the comparison records no execution (executed is false); "
            "eligibility is not execution evidence"
        )
    for name, value in (
        ("original_outcome_digest", comparison.original_outcome_digest),
        ("replay_outcome_digest", comparison.replay_outcome_digest),
    ):
        if _digest_hex(value) is None:
            problems.append(f"{name} is not a sha256 digest")
    return problems


def classify_match_verdict(
    match: str,
    pinned: PinnedBlock,
    comparison: MeasuredComparison | None = None,
) -> tuple[DeterminismClass, list[str]]:
    """Classify a replay's match verdict; an equivalence class needs a measurement.

    A match verdict is not a measurement. ``exact`` mode checks the recorded run's
    preconditions and re-executes nothing, so with no *comparison* every verdict
    downgrades to ``NON_DETERMINISTIC`` (normative downgrade rule, ADR-0094 §B) and
    the reasons say why. With a *comparison* -- the digest pair measured by a replay
    that executed -- the class follows :func:`classify_determinism`, and a failed
    replay (``mismatch``) is never ``BIT_EXACT`` whatever its digests.

    Raises:
        UnsupportedEquivalenceError: *comparison* is not a measurement (not
            executed, blank, a placeholder or not a SHA-256 digest): nothing is
            invented to stand in for one.

    Returns the class plus the honest reasons for any downgrade.
    """
    reasons: list[str] = []
    missing = _is_fully_pinned(pinned)
    determinism_class: DeterminismClass = "NON_DETERMINISTIC"
    if comparison is None:
        if match == "exact":
            reasons.append(
                "no measured comparison: an exact verdict reports eligibility only, "
                "nothing was re-executed, so no BIT_EXACT or BOUNDED_EQUIVALENT "
                "claim is made"
            )
        elif match == "not-compared":
            reasons.append(
                "no measured comparison: the replay compared no output with the recorded run, "
                "so no BIT_EXACT or BOUNDED_EQUIVALENT claim is made"
            )
        else:
            reasons.append(
                f"replay verdict is '{match}' (not exact) and no bounded metric was measured"
            )
            reasons.append(
                "no measured digest comparison of the original and replay capsules (a mocked "
                "replay's fidelity check, when recorded, is not one): no BIT_EXACT or "
                "BOUNDED_EQUIVALENT claim is made"
            )
        reasons.append(
            "NON_DETERMINISTIC records that no determinism guarantee was established; "
            "it is not a finding that the workload is nondeterministic"
        )
    else:
        problems = _comparison_problems(comparison)
        if problems:
            raise UnsupportedEquivalenceError("; ".join(problems))
        original = _digest_hex(comparison.original_outcome_digest) or ""
        replayed = _digest_hex(comparison.replay_outcome_digest) or ""
        if match == "mismatch":
            reasons.append("replay verdict is 'mismatch': a failed replay is not BIT_EXACT")
        else:
            determinism_class = classify_determinism(original, replayed, pinned)
        if original != replayed:
            reasons.append("measured outcome digests differ and no bounded metric was measured")
    if missing:
        reasons.append("missing required pins for BIT_EXACT: " + ", ".join(missing))
    return determinism_class, reasons


def from_reperformance(
    base: ReperformanceAttestation,
    *,
    determinism_class: DeterminismClass,
    pinned: PinnedBlock,
    bounded_equivalence: BoundedEquivalence | None = None,
    comparison: MeasuredComparison | None = None,
    input_authorization: InputAuthorization | None = None,
    ledger_ref: LedgerRef | None = None,
    reasons: list[str] | None = None,
) -> ReplayAttestation:
    """Lift a :class:`ReperformanceAttestation` into a :class:`ReplayAttestation`.

    Every base field is carried unchanged (the superset invariant); the new
    determinism dimensions are layered on top.
    """
    return ReplayAttestation(
        run_id=base.run_id,
        capsule_hash=base.capsule_hash,
        replayed_at=base.replayed_at,
        replay_mode=base.replay_mode,  # type: ignore[arg-type]
        outcome_digest=base.outcome_digest,
        match=base.match,
        fidelity=base.fidelity,
        determinism_class=determinism_class,
        pinned=pinned,
        bounded_equivalence=bounded_equivalence,
        comparison=comparison,
        input_authorization=input_authorization,
        ledger_ref=ledger_ref,
        reasons=reasons,
        replayer=base.replayer,
        notes=base.notes,
    )


def _bit_exact_problems(
    attestation: ReplayAttestation,
    original_capsule: Path | None,
    replay_capsule: Path | None,
) -> list[str]:
    comparison = attestation.comparison
    if comparison is None:
        return [
            "no measured comparison is recorded (eligibility is not execution "
            "evidence; exact mode re-executes nothing)"
        ]
    problems = _comparison_problems(comparison)
    original = _digest_hex(comparison.original_outcome_digest)
    replayed = _digest_hex(comparison.replay_outcome_digest)
    if original is not None and replayed is not None and original != replayed:
        problems.append("the measured outcome digests differ")
    if attestation.replay_mode != "exact":
        problems.append(
            f"replay_mode '{attestation.replay_mode}' does not re-run the workload "
            "to reproduce a recorded outcome; only exact mode can back BIT_EXACT"
        )
    if attestation.match != "exact":
        problems.append(f"match is '{attestation.match}', BIT_EXACT needs 'exact'")
    missing = _is_fully_pinned(attestation.pinned)
    if missing:
        problems.append("missing required pins: " + ", ".join(missing))
    problems.extend(_derivation_problems(attestation, original_capsule, replay_capsule))
    return problems


def _derivation_problems(
    attestation: ReplayAttestation,
    original_capsule: Path | None,
    replay_capsule: Path | None,
) -> list[str]:
    """Re-derive the recorded pair from the capsules; a flag and two strings are not evidence."""
    if original_capsule is None or replay_capsule is None:
        return [
            "the recorded comparison is not evidence by itself: the signer needs the "
            "original and replay capsules to derive the digests from"
        ]
    try:
        derived = measure_comparison(original_capsule, replay_capsule)
    except UnsupportedEquivalenceError as exc:
        return [str(exc)]
    problems: list[str] = []
    recorded = attestation.comparison
    if recorded is None or derived.model_dump() != recorded.model_dump():
        problems.append(
            "the recorded comparison is not what the capsules measure (digests, run "
            "identities, capsule digests, mode, scope or method differ)"
        )
    if derived.original_run_id != attestation.run_id or derived.original_capsule_sha256 != (
        _digest_hex(attestation.capsule_hash)
    ):
        problems.append("the original capsule is not the run this certificate attests")
    if derived.replay_mode != attestation.replay_mode:
        problems.append(
            f"the replay capsule ran in mode '{derived.replay_mode}', "
            f"not '{attestation.replay_mode}'"
        )
    return problems


def _bounded_problems(attestation: ReplayAttestation) -> list[str]:
    """A bounded-equivalence metric cannot yet be derived from evidence, so none is signed.

    ``BoundedEquivalence`` is a distance and a threshold a caller types in. Unlike the
    ``BIT_EXACT`` pair, nothing in the product measures one between an original run and
    its replay: the ``semantic`` replay compares the recorded responses with each other.
    A number the signer cannot re-derive is an assertion, so the class is refused until a
    producer exists (owner decision recorded in ADR-0094 amendment). Certificates that
    already carry the class still parse and verify.
    """
    detail = (
        "no bounded_equivalence record" if attestation.bounded_equivalence is None
        else "the recorded metric cannot be re-derived from the capsules"
    )
    return [
        f"{detail}; no replay mode measures a bounded metric between an original run and "
        "its replay, so a typed-in distance is not evidence"
    ]


def check_claim_is_backed(
    attestation: ReplayAttestation,
    *,
    original_capsule: Path | None = None,
    replay_capsule: Path | None = None,
) -> None:
    """Raise unless the certificate carries the measurement behind its class.

    ``NON_DETERMINISTIC`` claims nothing and always passes. ``BIT_EXACT`` needs a
    measured, equal digest pair, from ``exact`` mode, under every required pin,
    that the signer re-derives from *original_capsule* and *replay_capsule* (the
    replay capsule names the original and records the mode); a hand-built
    comparison does not pass.
    ``BOUNDED_EQUIVALENT`` is refused: no producer measures a metric the signer can
    re-derive.

    Raises:
        UnsupportedEquivalenceError: the class is stronger than the evidence.
    """
    problems: list[str] = []
    if attestation.match == "semantic-match":
        record = attestation.model_dump()
        if not comparison_backs_match(record):
            problems.append(
                "match 'semantic-match' needs the fidelity comparison it rests on, and this "
                "record carries none that shows the outputs agreed for this run"
            )
        else:
            problems += binding_problems(record, replay_capsule, original_capsule)
    if attestation.match == "exact" and attestation.determinism_class != "BIT_EXACT":
        problems.append(
            "match 'exact' needs a measured, backed BIT_EXACT comparison; this record's "
            f"class is {attestation.determinism_class}"
        )
    if attestation.determinism_class == "BIT_EXACT":
        problems += _bit_exact_problems(attestation, original_capsule, replay_capsule)
    elif attestation.determinism_class == "BOUNDED_EQUIVALENT":
        problems = _bounded_problems(attestation)
    if problems:
        raise UnsupportedEquivalenceError(
            f"cannot sign {attestation.determinism_class}: " + "; ".join(problems)
        )


def attest_replay(
    attestation: ReplayAttestation,
    signer: Any,
    *,
    original_capsule: Path | None = None,
    replay_capsule: Path | None = None,
) -> dict[str, Any]:
    """Wrap the attestation in an in-toto statement and DSSE-sign it.

    Refuses (nothing is signed) a ``BIT_EXACT`` or ``BOUNDED_EQUIVALENT`` class the
    certificate carries no measurement for (:func:`check_claim_is_backed`); a
    ``BIT_EXACT`` also needs the two capsules the digests are derived from.
    """
    check_claim_is_backed(
        attestation, original_capsule=original_capsule, replay_capsule=replay_capsule
    )
    statement = make_intoto_statement(
        predicate_type=REPLAY_ATTESTATION_PREDICATE_TYPE,
        subject_name=f"run-capsule/{attestation.run_id}",
        subject_sha256=attestation.capsule_hash,
        predicate=attestation.to_record(),
    )
    envelope: dict[str, Any] = dsse_sign(statement, signer)
    return envelope
