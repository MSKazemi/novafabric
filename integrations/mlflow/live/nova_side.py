"""Runs in NovaFabric's environment for ``check.py``: calls the documented functions.

One JSON request per line on stdin, ``[action, [arguments], {keywords}]``; one JSON
answer per line on stdout, ``{"value": ...}`` or ``{"raised": type, "message": text}``.
"""

from __future__ import annotations

import dataclasses
import json
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

from novafabric.adapters.mlflow import lookup_run
from novafabric.assure.baseline import baseline_run_from_capsule, pin_baseline
from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.interop.mlflow_compare import compare_run
from novafabric.interop.mlflow_feedback import import_feedback
from novafabric.interop.mlflow_link import MlflowLinkReceipt, check_link, link_run
from novafabric.interop.mlflow_otlp import export_to_mlflow
from novafabric.interop.mlflow_outcomes import WindowSelection, score_window, window_alarm
from novafabric.interop.mlflow_registry import (
    check_registered_model,
    read_registered_model,
    record_registered_model,
)
from novafabric.interop.mlflow_registry_attest import (
    attest_model_version,
    verify_model_version_attestation,
)
from novafabric.interop.mlflow_scores import ScoreReceipt, check_score_receipt, score_receipt
from novafabric.interop.mlflow_sync import publish_run
from novafabric.interop.mlflow_trigger import TriggerPolicy, TriggerReport, evaluate_trigger
from novafabric.interop.otlp_delivery import deliver_capsule
from novafabric.interop.otlp_export import build_trace_request
from novafabric.interop.proof_card import build_proof_card, render_markdown
from novafabric.provenance import RegisteredModelRef


def _check_link(receipt: dict[str, Any], capsule: str, tracking_uri: str) -> object:
    from mlflow.tracking import MlflowClient  # noqa: PLC0415 -- as in the guide, optional

    return check_link(
        MlflowLinkReceipt.model_validate(receipt),
        capsule,
        client=MlflowClient(tracking_uri=tracking_uri),
    )


def _check_scores(receipt: dict[str, Any], tracking_uri: str) -> object:
    return check_score_receipt(ScoreReceipt.model_validate(receipt), tracking_uri=tracking_uri)


def _attest_model(capsule: str, name: str, version: str, registry_uri: str, keys: str) -> object:
    """Sign with a new key, then check the statement offline; the predicate."""
    private, public = generate_keypair(Path(keys))
    envelope = attest_model_version(
        capsule, name, version, signer=LocalSigner(private), registry_uri=registry_uri
    )
    return verify_model_version_attestation(envelope, capsule, public.read_bytes())


def _check_model(model: dict[str, Any], registry_uri: str) -> object:
    return check_registered_model(
        RegisteredModelRef.model_validate(model), registry_uri=registry_uri
    )


def _alarm(
    capsules: list[str], receipts: list[dict[str, Any]], baseline: list[int], **selection: Any
) -> object:
    """The guide's window and alarm over receipts that ``scores`` returned."""
    window = score_window(
        capsules,
        [ScoreReceipt.model_validate(receipt) for receipt in receipts],
        name="exact_match",
        scorer_version="v1",
        selection=WindowSelection(**selection),
    )
    return {
        "reasons": [run.reason for run in window.runs],
        "outcomes": window.outcomes,
        # Far apart, so that four passes are already enough for a verdict.
        "alarm": window_alarm(window, baseline, p0=0.9, p1=0.4).model_dump(mode="json"),
    }


def _trigger(
    capsules: list[str],
    receipts: list[dict[str, Any]],
    baseline: str,
    previous: dict[str, Any] | None = None,
) -> object:
    """The guide's drift trigger, with *baseline* as the pinned capsule."""
    manifest = yaml.safe_load((Path(baseline) / "capsule.yaml").read_text(encoding="utf-8"))
    run_id = str(manifest["run_id"])
    now = datetime.now(timezone.utc)
    pin = pin_baseline(
        "live", [baseline_run_from_capsule(run_id, Path(baseline))], "goal",
        pinned_at=now.isoformat(),
    )
    saved = [ScoreReceipt.model_validate(receipt) for receipt in receipts]
    # The source as MLflow reports it for the code scorer of the evaluation.
    said = next(s for r in saved for s in r.scores if s.name == "exact_match")
    policy = TriggerPolicy(
        score_name="exact_match", scorer_version="v1",
        source_type=said.source_type, scorer=said.scorer,
        max_score_age_seconds=3600, as_of=now,
        baseline_id="live", baseline_outcomes=[1] * 20, min_evaluated=len(capsules),
        p0=0.9, p1=0.4,
    )
    return evaluate_trigger(
        capsules, saved, policy, baseline_pin=pin, baseline_capsules={run_id: baseline},
        selection=WindowSelection(rule="the runs of this check", candidates=len(capsules)),
        previous=None if previous is None else TriggerReport.model_validate(previous),
    )


def _log_card(capsule: str, run_id: str, name: str, tracking_uri: str) -> object:
    """As in the guide: NovaFabric writes the text, the user's own client logs it."""
    from mlflow.tracking import MlflowClient  # noqa: PLC0415 -- as in the guide, optional

    card = build_proof_card(capsule)
    text = render_markdown(card)
    MlflowClient(tracking_uri).log_text(run_id, text, name)
    return {"verdict": card.verdict, "text": text}


def _record_model(capsule: str, model: dict[str, Any]) -> object:
    return {"added": record_registered_model(capsule, RegisteredModelRef.model_validate(model))}


ACTIONS: dict[str, Callable[..., object]] = {
    "alarm": _alarm,
    "attest_model": _attest_model,
    "check_link": _check_link,
    "check_model": _check_model,
    "check_scores": _check_scores,
    "compare": compare_run,
    "deliver": deliver_capsule,
    "export": export_to_mlflow,
    "feedback": import_feedback,
    "link": link_run,
    "log_card": _log_card,
    "lookup": lookup_run,
    "publish": publish_run,
    "read_model": read_registered_model,
    "record_model": _record_model,
    "request": build_trace_request,
    "scores": score_receipt,
    "trigger": _trigger,
}


def _plain(value: object) -> object:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    return value


def main() -> None:
    answers, sys.stdout = sys.stdout, sys.stderr  # so that a library's print is not an answer
    for line in sys.stdin:
        action, arguments, keywords = json.loads(line)
        try:
            answer = {"value": _plain(ACTIONS[action](*arguments, **keywords))}
        except Exception as exc:  # noqa: BLE001 -- a check may expect it
            answer = {"raised": type(exc).__name__, "message": str(exc)}
        print(json.dumps(answer, default=str), file=answers, flush=True)


if __name__ == "__main__":
    main()
