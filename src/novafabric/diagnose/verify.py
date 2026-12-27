"""Hypothesis verification via counterfactual intervention replay (ADR-0101).

First slice of intervention-verified attribution (NF-017 subset + the NF-022
verdict field, experimental): take the top diagnose-produced failure hypothesis
(ADR-0084), deterministically synthesize an ``InterventionSpec`` (ADR-0086) that
tests it, replay the capsule counterfactually under mocked semantics, and record
whether the intervention flips the outcome (failure -> success).

The verdict is **evidence-based, never guessed**:

* ``CONFIRMED``    — the intervention replay re-executed the capsule's command
  and the original failure flipped to success (exit code 0).
* ``REFUTED``      — the re-execution still failed after the intervention.
* ``INCONCLUSIVE`` — the flip is not measurable: no hypothesis, the original run
  did not fail, the hypothesis class is not auto-mappable, the capsule has no
  re-executable command, the replay aborted/errored, the re-run cannot carry a
  verdict (a model call refused or sent live, a network connection, a process
  not observed), or it succeeded but its capsule could not be masked. The reason
  is always recorded on the verification record.

Deterministic auto-mappable subset (this slice): **model-call hypotheses only**.
The corrective edit clears the error signal at the implicated model call via a
``mutate_payload`` substitution; the mocked re-execution then observes the
corrected model-call queue. Tool/span/run hypotheses are honestly reported as
not auto-intervenable — a tool-stream substitution never reaches the mocked
re-execution queue, so any verdict for them would be fabricated evidence.

Fidelity bound (ADR-0086, stated honestly): the counterfactual answers model
calls on the supported SDK surfaces from the recorded run; tools and calls on any
other surface run live (ADR-0300), so it can spend tokens and cause side effects.
The verdict tests control-flow and downstream handling of the recorded run, not
fresh model behavior.

This module also implements the **counterfactual root-cause search** (ADR-0101
§NF-018): given a failed capsule, sweep the NF-019 causal-root candidates — in
their existing shallowest/earliest-first rank order, which is exactly the
pruning the ADR calls for over a naive linear sweep of every step — running a
bounded number of intervention replays until one flips the
outcome. The first confirmed flip is the decisive root cause, recorded with its
counterfactual evidence; every attempt (confirmed, refuted, or honestly
unmappable) is kept on the search record so the search is itself auditable.
"""
from __future__ import annotations

import tempfile
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

import yaml

from novafabric import _bounded_yaml
from novafabric._capsule_fs import read_required_capsule_member
from novafabric._paths import default_replays_dir
from novafabric.capture.hooks._reply_blocks import CONTENT_BLOCKS_EXT
from novafabric.capture.record_roles import logical_model_calls
from novafabric.diagnose.attribution import (
    AgentErrorTaxonomy,
    RunAttribution,
    StepAttribution,
    _read_jsonl,
    _skipped_note,
    record_step_id,
)
from novafabric.diagnose.causal_graph import causal_root_candidates

_FAILURE_STATUSES = {"failure", "failed", "error", "aborted"}

_FIDELITY_NOTE = (
    "Counterfactual replay answers model calls on the supported SDK surfaces "
    "from the recorded run (ADR-0086); tools and calls on any other surface run "
    "live, so it can spend tokens and cause side effects. The verdict tests "
    "control-flow and downstream handling, not fresh model behavior (ADR-0101)."
)

#: NF-018 search bounds — a fixed default plus a hard ceiling so a caller-supplied
#: value can never make the search sweep an unbounded number of replays.
_DEFAULT_MAX_INTERVENTIONS = 8
_MAX_INTERVENTIONS_CEILING = 50

# The deterministic corrective edit: clear every error signal the attribution
# pass reads (attribution._has_error) at the implicated step.
_CORRECTIVE_PAYLOAD: dict[str, Any] = {
    "status": "ok",
    "error": None,
    "exception": None,
    "traceback_ref": None,
    "counterfactual_note": (
        "ADR-0101 auto-intervention: error signal cleared at the implicated step"
    ),
}

_NO_REPLY_NOTE = (
    "Without a reply (--reply or --reply-from, with --intervene) no verdict is "
    "possible for this call."
)


class Verdict(str, Enum):
    """NF-022 evidence-based verification verdicts."""

    CONFIRMED = "CONFIRMED"
    REFUTED = "REFUTED"
    INCONCLUSIVE = "INCONCLUSIVE"


class UnmappableHypothesisError(Exception):
    """Raised when no InterventionSpec can be deterministically synthesized."""


class ReplyUnavailableError(Exception):
    """Raised when the named recorded call cannot supply a reply."""


@dataclass(frozen=True)
class InterventionReply:
    """The reply an intervention puts on the implicated call, and where it came from."""

    choices: list[dict[str, Any]]
    source: dict[str, Any]


def user_reply(text: str) -> InterventionReply:
    """A reply typed by the user: the assistant's text."""
    from novafabric.replay._intervention import _served_choices

    return InterventionReply(_served_choices(text), {"origin": "user"})


def recorded_reply(capsules_dir: Path, ref: str) -> InterventionReply:
    """The reply of a successful recorded model call, named ``RUN_ID[:INDEX]``.

    *INDEX* counts the run's logical model calls from 0, as ``event_index`` does.
    It may be left out when the run has exactly one call that holds a reply: which
    of several calls is meant is never guessed.
    """
    from novafabric.replay._intervention import _served_choices

    run_id, sep, index_text = ref.partition(":")
    if run_id in ("", ".", "..") or Path(run_id).name != run_id:
        raise ReplyUnavailableError(f"'{run_id}' is not a run id")
    source_dir = Path(capsules_dir) / run_id
    if not (source_dir / "capsule.yaml").is_file():
        raise ReplyUnavailableError(f"no capsule for run id '{run_id}'")
    manifest_text = read_required_capsule_member(
        source_dir / "capsule.yaml", operation="nova diagnose"
    )
    manifest = _bounded_yaml.safe_load(manifest_text or "") or {}
    calls = _load_model_calls(source_dir, manifest)
    holding = [
        i for i, call in enumerate(calls)
        if call.get("status", "success") == "success"
        and call.get("gen_ai.response.choices")
    ]
    listed = ", ".join(map(str, holding)) or "none"
    if not sep:
        if len(holding) != 1:
            raise ReplyUnavailableError(
                f"run '{run_id}' has {len(holding)} successful calls with a recorded "
                f"reply; name one as {run_id}:INDEX (indexes: {listed})"
            )
        index = holding[0]
    else:
        index = int(index_text) if index_text.isdecimal() else -1
        if index not in holding:
            raise ReplyUnavailableError(
                f"'{ref}' is not a successful call with a recorded reply "
                f"(indexes: {listed})"
            )
    call = calls[index]
    return InterventionReply(
        _served_choices(call["gen_ai.response.choices"]),
        {
            "origin": "recorded_call",
            "run_id": run_id,
            "call_index": index,
            "model_call_id": call.get("model_call_id"),
        },
    )


@dataclass
class HypothesisVerification:
    """One verified (or honestly unverifiable) failure hypothesis."""

    verdict: Verdict
    reason: str
    hypothesis: dict[str, Any] | None
    intervention: dict[str, Any] | None
    original_outcome: dict[str, Any]
    counterfactual_outcome: dict[str, Any] | None
    intervened_capsule: str | None
    # NF-020: the AgentErrorTaxonomy tag carried onto the sealed verification
    # record itself (not just nested inside `hypothesis`), so a consumer can
    # filter/aggregate verified attributions by taxonomy without unpacking it.
    taxonomy: AgentErrorTaxonomy | None = None
    note: str = _FIDELITY_NOTE
    #: Where the intervention's reply came from, or ``None`` when none was supplied.
    reply_source: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict.value,
            "reason": self.reason,
            "hypothesis": self.hypothesis,
            "intervention": self.intervention,
            "original_outcome": self.original_outcome,
            "counterfactual_outcome": self.counterfactual_outcome,
            "intervened_capsule": self.intervened_capsule,
            "taxonomy": self.taxonomy.value if self.taxonomy is not None else None,
            "note": self.note,
            "reply_source": self.reply_source,
        }


def synthesize_intervention_payload(
    step: StepAttribution,
    model_calls: list[dict[str, Any]],
    reply: InterventionReply | None = None,
) -> dict[str, Any]:
    """Deterministically map a hypothesis to an InterventionSpec payload.

    Only model-call hypotheses are auto-mappable in this slice; anything else
    raises :class:`UnmappableHypothesisError` with an honest reason.
    """
    if step.kind != "model":
        raise UnmappableHypothesisError(
            f"cannot auto-intervene for this hypothesis class: '{step.kind}' — "
            "only model-call hypotheses are auto-mappable in this slice "
            "(ADR-0101 first slice)"
        )
    for index, record in enumerate(model_calls):
        rid = record_step_id(record)
        if rid is not None and str(rid) == step.step_id:
            edit = dict(_CORRECTIVE_PAYLOAD)
            if reply is not None:
                # "success" is the only status replay serves a reply under.
                edit["status"] = "success"
                edit["gen_ai.response.choices"] = reply.choices
                extensions = record.get("extensions")
                if isinstance(extensions, dict) and CONTENT_BLOCKS_EXT in extensions:
                    # The recorded thinking and other blocks belong to the old reply.
                    edit["extensions"] = {
                        k: v for k, v in extensions.items() if k != CONTENT_BLOCKS_EXT
                    }
            return {
                "target": {"stream": "model-calls", "event_index": index},
                "mutate_payload": edit,
            }
    raise UnmappableHypothesisError(
        f"cannot auto-intervene: implicated step '{step.step_id}' was not found "
        "in the model-calls stream"
    )


def _unfit_for_a_verdict(meta: dict[str, Any]) -> str | None:
    """Why the re-run of an intervention replay proves nothing either way, or ``None``."""
    # First: what follows (a refused call, the same failure again) is its effect. Only a
    # re-executed model-call intervention gets here; the engine's note says which way the
    # substitution missed the workload.
    if meta.get("substitution_delivered_to_workload") is False:
        from novafabric.replay._engine import UNSERVED_SUBSTITUTION_NOTE

        if meta.get("substitution_note") != UNSERVED_SUBSTITUTION_NOTE:
            return (
                "the substitution never reached the workload, so the re-execution says "
                f"nothing about the hypothesis: {meta.get('substitution_note')}"
            )
        return (
            "the substitution never reached the workload: the implicated call was recorded "
            "as failed, and clearing its error leaves no reply for replay to serve, so the "
            "re-execution says nothing about the hypothesis"
        )
    if meta.get("model_calls_live"):
        return (
            f"the re-execution made {meta['model_calls_live']} live model call(s), so its "
            "outcome is not an effect of the substitution alone"
        )
    if meta.get("model_calls_refused"):
        return (
            f"{meta['model_calls_refused']} model call(s) with no recorded answer were "
            "refused and not sent, so the re-execution did not run to a comparable outcome"
        )
    if meta.get("replay_observed") is not True:
        return (
            "the re-executed process was not observed in full by the replay dispatcher, "
            "so live model calls cannot be ruled out"
        )
    if meta.get("network_connection_observed"):
        return (
            "the re-execution opened a live network connection (a tool or other code, not "
            "a served model call), so its outcome is not an effect of the substitution alone"
        )
    if meta.get("child_process_unobserved"):
        return (
            "the re-execution started a child process whose network activity was not "
            "observed, so a live connection cannot be ruled out"
        )
    return None


def _verify_step(
    capsule_dir: Path,
    step: StepAttribution,
    model_calls: list[dict[str, Any]],
    original_outcome: dict[str, Any],
    base_dir: Path,
    reply: InterventionReply | None = None,
) -> HypothesisVerification:
    """Drive one intervention replay for *step* and record the NF-022 verdict.

    Shared by :func:`verify_hypothesis` (tests the single top hypothesis) and
    :func:`search_root_cause` (NF-018, sweeps several ranked candidates) so the
    replay-driving logic — synthesize, replay, classify the outcome — is written
    once. Never raises for an unverifiable/unflippable step; that is always an
    ``INCONCLUSIVE`` or ``REFUTED`` verdict with the reason recorded.
    """
    from novafabric.replay._engine import MASKING_ERROR_TYPE, ReplayEngine
    from novafabric.replay._errors import INTERVENTION_PERMISSIVE_ADVICE
    from novafabric.replay._flags import ReplayFlags
    from novafabric.replay._intervention import InterventionError, InterventionSpec
    from novafabric.replay._policy import ReplayPolicyMalformedError

    hypothesis = step.as_dict()
    taxonomy = step.taxonomy
    reply_source = dict(reply.source) if reply is not None else None

    def _inconclusive(
        reason: str,
        *,
        intervention: dict[str, Any] | None = None,
        counterfactual: dict[str, Any] | None = None,
        intervened: str | None = None,
    ) -> HypothesisVerification:
        return HypothesisVerification(
            verdict=Verdict.INCONCLUSIVE,
            reason=reason,
            hypothesis=hypothesis,
            intervention=intervention,
            original_outcome=original_outcome,
            counterfactual_outcome=counterfactual,
            intervened_capsule=intervened,
            taxonomy=taxonomy,
            reply_source=reply_source,
        )

    try:
        payload = synthesize_intervention_payload(step, model_calls, reply)
    except UnmappableHypothesisError as exc:
        return _inconclusive(str(exc))

    spec = InterventionSpec.model_validate(payload)
    intervention_meta: dict[str, Any] = {
        **spec.describe(),
        # The reply's text stays in the capsules; the record names its origin only.
        "payload": {
            k: v for k, v in payload["mutate_payload"].items()
            if k not in ("gen_ai.response.choices", "extensions")
        },
    }

    with tempfile.TemporaryDirectory(prefix="nf_diagnose_intervene_") as tmp:
        spec_path = Path(tmp) / "intervention.yaml"
        spec_path.write_text(yaml.dump(payload, allow_unicode=True))
        flags = ReplayFlags(mode="intervention", intervention_file=spec_path)
        engine = ReplayEngine(capsule_dir=capsule_dir, flags=flags, base_dir=base_dir)
        try:
            result = engine.run()
        except (InterventionError, ReplayPolicyMalformedError) as exc:
            # An unreadable replay.yaml override stops the replay as a deny does.
            return _inconclusive(
                f"intervention replay failed: {exc}", intervention=intervention_meta
            )

    counterfactual = {
        "replay_id": result.replay_id,
        "status": result.status,
        "exit_code": result.exit_code,
    }
    intervened = str(base_dir / result.replay_id)
    error_type = (result.error or {}).get("type")

    if result.status == "aborted":
        message = (result.error or {}).get("message", "replay aborted")
        # `nova diagnose` has no --permissive to pass.
        message = str(message).replace(INTERVENTION_PERMISSIVE_ADVICE, "")
        return _inconclusive(
            f"intervention replay aborted: {message}",
            intervention=intervention_meta,
            counterfactual=counterfactual,
            intervened=intervened,
        )
    if result.exit_code is None:
        return _inconclusive(
            "capsule has no re-executable command; the outcome flip is not "
            "measurable under mocked semantics",
            intervention=intervention_meta,
            counterfactual=counterfactual,
            intervened=intervened,
        )
    # CONFIRMED and REFUTED both say what the workload did with replayed answers: neither
    # holds when a model call was refused or sent live, something else may have reached a
    # live service, or the process was not observed.
    # Asked first: these disqualify the run itself, at any exit code, and a masking
    # failure may since have replaced the refusal in ``result.error``.
    unfit = _unfit_for_a_verdict(result.intervention or {})
    if unfit is not None:
        delivered = (result.intervention or {}).get("substitution_delivered_to_workload")
        if reply is None and delivered is False:
            unfit = f"{unfit}. {_NO_REPLY_NOTE}"
        return _inconclusive(
            unfit,
            intervention=intervention_meta,
            counterfactual=counterfactual,
            intervened=intervened,
        )
    if error_type == MASKING_ERROR_TYPE and result.exit_code == 0:
        # The command succeeded; the replay is a failure because its own capsule
        # could not be masked. That says nothing about the hypothesis either way.
        return _inconclusive(
            (result.error or {}).get("message", error_type),
            intervention=intervention_meta,
            counterfactual=counterfactual,
            intervened=intervened,
        )
    with_reply = ""
    if reply is not None:
        with_reply = (
            " with the reply the user supplied"
            if reply.source["origin"] == "user"
            else f" with the reply recorded in run {reply.source['run_id']} "
            f"(call {reply.source['call_index']})"
        )
    if result.status == "success":
        return HypothesisVerification(
            verdict=Verdict.CONFIRMED,
            reason=(
                "intervention flipped the outcome: the original failure "
                f"re-executed to success (exit code 0){with_reply}"
            ),
            hypothesis=hypothesis,
            intervention=intervention_meta,
            original_outcome=original_outcome,
            counterfactual_outcome=counterfactual,
            intervened_capsule=intervened,
            taxonomy=taxonomy,
            reply_source=reply_source,
        )
    return HypothesisVerification(
        verdict=Verdict.REFUTED,
        reason=(
            "intervention did not flip the outcome: the re-execution still "
            f"failed (exit code {result.exit_code}){with_reply}"
        ),
        hypothesis=hypothesis,
        intervention=intervention_meta,
        original_outcome=original_outcome,
        counterfactual_outcome=counterfactual,
        intervened_capsule=intervened,
        taxonomy=taxonomy,
        reply_source=reply_source,
    )


def _load_model_calls(capsule_dir: Path, manifest: dict[str, Any]) -> list[dict[str, Any]]:
    model_calls_ref = str(manifest.get("model_calls_ref", "model-calls.jsonl"))
    # ADR-0305: logical calls only (transport records are wire attempts).
    return logical_model_calls(_read_jsonl(capsule_dir, model_calls_ref))


def verify_hypothesis(
    capsule_dir: Path,
    attribution: RunAttribution,
    replays_base_dir: Path | None = None,
    reply: InterventionReply | None = None,
) -> HypothesisVerification:
    """Verify the top hypothesis of *attribution* with an intervention replay.

    Drives the shipped ADR-0086 engine in-process (never reimplements it); the
    source capsule stays read-only and the intervened output capsule is
    hard-marked ``replay_mode: intervention``. Returns the NF-022 verification
    record; never raises for an unverifiable hypothesis — that is an
    ``INCONCLUSIVE`` verdict with the reason recorded. *reply* is put on the
    implicated call; without one a call recorded as failed gives replay nothing
    to serve.
    """
    capsule_dir = Path(capsule_dir)
    base_dir = replays_base_dir or default_replays_dir()
    original_outcome = {"status": attribution.status}

    if attribution.responsible is None:
        return HypothesisVerification(
            verdict=Verdict.INCONCLUSIVE,
            reason="no failure hypothesis produced by attribution; nothing to intervene on",
            hypothesis=None,
            intervention=None,
            original_outcome=original_outcome,
            counterfactual_outcome=None,
            intervened_capsule=None,
            reply_source=dict(reply.source) if reply is not None else None,
        )

    if attribution.status.lower() not in _FAILURE_STATUSES:
        return HypothesisVerification(
            verdict=Verdict.INCONCLUSIVE,
            reason=(
                f"original run status is '{attribution.status}', not a failure; "
                "there is no failure outcome to flip"
            ),
            hypothesis=attribution.responsible.as_dict(),
            intervention=None,
            original_outcome=original_outcome,
            counterfactual_outcome=None,
            intervened_capsule=None,
            taxonomy=attribution.responsible.taxonomy,
            reply_source=dict(reply.source) if reply is not None else None,
        )

    manifest_text = read_required_capsule_member(
        capsule_dir / "capsule.yaml", operation="nova diagnose"
    )
    manifest = _bounded_yaml.safe_load(manifest_text or "") or {}
    model_calls = _load_model_calls(capsule_dir, manifest)
    return _verify_step(
        capsule_dir, attribution.responsible, model_calls, original_outcome, base_dir,
        reply,
    )


@dataclass
class RootCauseAttempt:
    """One candidate tested during an NF-018 counterfactual root-cause search."""

    step_id: str
    name: str
    kind: str
    taxonomy: AgentErrorTaxonomy
    verdict: Verdict
    reason: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "name": self.name,
            "kind": self.kind,
            "taxonomy": self.taxonomy.value,
            "verdict": self.verdict.value,
            "reason": self.reason,
        }


@dataclass
class RootCauseSearch:
    """Result of an NF-018 counterfactual root-cause search over a failed run."""

    run_id: str
    status: str
    confirmed: HypothesisVerification | None
    attempts: list[RootCauseAttempt] = field(default_factory=list)
    candidates_considered: int = 0
    bounded: bool = False
    note: str = ""
    #: Stream ref -> lines the candidate back-trace could not parse. A failing
    #: step on one of them was never a candidate, so the note names them.
    skipped_malformed_lines: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "status": self.status,
            "confirmed": self.confirmed.as_dict() if self.confirmed else None,
            "attempts": [a.as_dict() for a in self.attempts],
            "candidates_considered": self.candidates_considered,
            "bounded": self.bounded,
            "note": self.note,
            "skipped_malformed_lines": dict(self.skipped_malformed_lines),
        }


def search_root_cause(
    capsule_dir: Path,
    replays_base_dir: Path | None = None,
    max_interventions: int = _DEFAULT_MAX_INTERVENTIONS,
) -> RootCauseSearch:
    """NF-018: find the earliest step whose correction flips failure -> success.

    Sweeps the NF-019 causal-root candidates (:func:`causal_root_candidates`) in
    their existing shallowest/earliest-first rank order — the pruning ADR-0101
    calls for over a naive linear sweep of every step — driving a bounded number
    of intervention replays (:func:`_verify_step`, the same
    machinery :func:`verify_hypothesis` uses) until one flips the outcome. The
    search is capped at *max_interventions* (clamped to
    ``[1, _MAX_INTERVENTIONS_CEILING]``) replays so a pathological capsule with
    many causal roots can never make this run unboundedly long. Every attempt —
    confirmed, refuted, or honestly unmappable — is kept on the result so the
    search itself is auditable, not just its winner.

    Returns a :class:`RootCauseSearch` with ``confirmed=None`` when no candidate
    within the bound flips the outcome; ``bounded=True`` then records that more
    causal-root candidates existed than were searched. The note calls the search
    exhaustive only when every candidate was searched *and* refuted by replay: an
    ``INCONCLUSIVE`` attempt was never measured, so it is counted as untested.
    """
    capsule_dir = Path(capsule_dir)
    capped = max(1, min(int(max_interventions), _MAX_INTERVENTIONS_CEILING))

    causal = causal_root_candidates(capsule_dir)
    skipped = dict(causal.skipped_malformed_lines)
    skipped_note = _skipped_note(skipped)

    def _noted(note: str) -> str:
        # Never a "no root cause" (or any other) answer that hides the lines
        # the back-trace could not read: a failing step there was never searched.
        return f"{note} {skipped_note}" if skipped_note else note

    if causal.status.lower() not in _FAILURE_STATUSES:
        return RootCauseSearch(
            run_id=causal.run_id,
            status=causal.status,
            confirmed=None,
            note=_noted(
                f"original run status is '{causal.status}', not a failure; "
                "there is no failure outcome to search for"
            ),
            skipped_malformed_lines=skipped,
        )

    if not causal.root_candidates:
        return RootCauseSearch(
            run_id=causal.run_id,
            status=causal.status,
            confirmed=None,
            note=_noted(
                "no failing causal-root candidate found in the lines that could be "
                "parsed; nothing to search"
                if skipped
                else "no failing causal-root candidate found; nothing to search"
            ),
            skipped_malformed_lines=skipped,
        )

    manifest_text = read_required_capsule_member(
        capsule_dir / "capsule.yaml", operation="nova diagnose"
    )
    manifest = _bounded_yaml.safe_load(manifest_text or "") or {}
    model_calls = _load_model_calls(capsule_dir, manifest)
    base_dir = replays_base_dir or default_replays_dir()
    original_outcome = {"status": causal.status}

    considered = causal.root_candidates[:capped]
    attempts: list[RootCauseAttempt] = []
    confirmed: HypothesisVerification | None = None

    for candidate in considered:
        step = StepAttribution(
            step_id=candidate.step_id,
            name=candidate.name,
            kind=candidate.kind,
            score=candidate.rank_score,
            taxonomy=candidate.taxonomy,
            rationale=candidate.rationale,
        )
        verification = _verify_step(
            capsule_dir, step, model_calls, original_outcome, base_dir
        )
        attempts.append(
            RootCauseAttempt(
                step_id=candidate.step_id,
                name=candidate.name,
                kind=candidate.kind,
                taxonomy=candidate.taxonomy,
                verdict=verification.verdict,
                reason=verification.reason,
            )
        )
        if verification.verdict is Verdict.CONFIRMED:
            confirmed = verification
            break

    bounded = confirmed is None and len(causal.root_candidates) > capped
    # An INCONCLUSIVE attempt was never measured (unmappable, no re-executable
    # command, aborted replay): it neither confirms nor refutes its candidate,
    # so a search that hit one cannot call itself exhaustive.
    untested = sum(1 for a in attempts if a.verdict is Verdict.INCONCLUSIVE)
    if confirmed is not None:
        note = (
            f"decisive root cause found after {len(attempts)} of "
            f"{len(causal.root_candidates)} causal-root candidate(s) "
            "(NF-018 search, confirmed by replay — NF-022)."
        )
    elif bounded:
        note = (
            f"no candidate flipped the outcome within the bound of {capped} "
            f"intervention(s); {len(causal.root_candidates)} causal-root "
            "candidate(s) existed in total — search was bounded, not exhaustive."
        )
        if untested:
            note += (
                f" {untested} of the {len(attempts)} searched candidate(s) could "
                "not be tested (INCONCLUSIVE)."
            )
    elif untested:
        note = (
            f"no candidate flipped the outcome, but {untested} of "
            f"{len(causal.root_candidates)} causal-root candidate(s) could not be "
            "tested (INCONCLUSIVE — see each attempt's reason); only "
            f"{len(attempts) - untested} were refuted by replay — the search was "
            "not exhaustive."
        )
    else:
        note = (
            f"no candidate flipped the outcome across all "
            f"{len(causal.root_candidates)} causal-root candidate(s) — "
            "the search was exhaustive over this ranking."
        )

    return RootCauseSearch(
        run_id=causal.run_id,
        status=causal.status,
        confirmed=confirmed,
        attempts=attempts,
        candidates_considered=len(attempts),
        bounded=bounded,
        note=_noted(note),
        skipped_malformed_lines=skipped,
    )
