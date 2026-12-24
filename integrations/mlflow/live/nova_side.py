"""Runs in NovaFabric's environment for ``check.py``: calls the documented functions.

One JSON request per line on stdin, ``[action, [arguments], {keywords}]``; one JSON
answer per line on stdout, ``{"value": ...}`` or ``{"raised": type, "message": text}``.
"""

from __future__ import annotations

import dataclasses
import json
import sys
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel

from novafabric.adapters.mlflow import lookup_run
from novafabric.interop.mlflow_feedback import import_feedback
from novafabric.interop.mlflow_link import MlflowLinkReceipt, check_link, link_run
from novafabric.interop.mlflow_otlp import export_to_mlflow
from novafabric.interop.mlflow_scores import ScoreReceipt, check_score_receipt, score_receipt
from novafabric.interop.mlflow_sync import publish_run
from novafabric.interop.otlp_delivery import deliver_capsule
from novafabric.interop.otlp_export import build_trace_request


def _check_link(receipt: dict[str, Any], capsule: str, tracking_uri: str) -> object:
    from mlflow.tracking import MlflowClient  # noqa: PLC0415 -- as in the guide, optional

    return check_link(
        MlflowLinkReceipt.model_validate(receipt),
        capsule,
        client=MlflowClient(tracking_uri=tracking_uri),
    )


def _check_scores(receipt: dict[str, Any], tracking_uri: str) -> object:
    return check_score_receipt(ScoreReceipt.model_validate(receipt), tracking_uri=tracking_uri)


ACTIONS: dict[str, Callable[..., object]] = {
    "check_link": _check_link,
    "check_scores": _check_scores,
    "deliver": deliver_capsule,
    "export": export_to_mlflow,
    "feedback": import_feedback,
    "link": link_run,
    "lookup": lookup_run,
    "publish": publish_run,
    "request": build_trace_request,
    "scores": score_receipt,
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
