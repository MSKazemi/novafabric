"""Experimental Airflow 3 operators for NovaFabric.

Importing this package does not import Airflow. The operators are loaded on
first access.
"""

from __future__ import annotations

import importlib
from typing import Any

from novafabric_airflow.versions import SUPPORTED_AIRFLOW

__version__ = "0.1.0"
__all__ = ["NovaCaptureOperator", "NovaVerifyOperator", "get_provider_info"]


def get_provider_info() -> dict[str, Any]:
    """Provider metadata for Airflow's provider discovery."""
    return {
        "package-name": "novafabric-airflow",
        "name": "NovaFabric",
        "description": "Capture a task as a NovaFabric Run Capsule (experimental).",
        "versions": [__version__],
    }


def __getattr__(name: str) -> Any:
    if name not in ("NovaCaptureOperator", "NovaVerifyOperator"):
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    try:
        operators = importlib.import_module(f"{__name__}.operators")
    except ImportError as exc:
        raise ImportError(
            f"{name} needs Airflow {SUPPORTED_AIRFLOW} (apache-airflow-task-sdk) "
            f"in this environment: {exc}"
        ) from exc
    return getattr(operators, name)
