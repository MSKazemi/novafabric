"""The Airflow version these operators support, and what happens on another one.

This is the one place that states it. ``pyproject.toml``, the README and
``live/check.py`` are held to it by ``tests/test_airflow_versions.py``.
No Airflow import.
"""

from __future__ import annotations

import logging
import re
from importlib import metadata

log = logging.getLogger(__name__)

#: The supported Airflow release line, and the Task SDK that comes with it: Task
#: SDK 1.4.x requires Airflow 3.4.x.
SUPPORTED_AIRFLOW = "3.4"
SUPPORTED_TASK_SDK = "1.4"
#: The release ``live/check.py`` installs.
TESTED_AIRFLOW = "3.4.1"

_DISTRIBUTION = "apache-airflow-task-sdk"
_NO_VERSION = "of unknown version"


class UnsupportedAirflowError(ImportError):
    """The installed Airflow is older than the operators support."""


def _line(version: str) -> tuple[int, int] | None:
    match = re.match(r"(\d+)\.(\d+)", version)
    return (int(match[1]), int(match[2])) if match else None


def check() -> None:
    """Refuse an older Task SDK; warn about a newer or unknown one.

    An older one never satisfied this package's own requirement. A newer one arrives
    with an Airflow upgrade, and an untested version alone must not stop a workload.
    """
    try:
        # Broken metadata without a version gives None here, or a KeyError.
        installed = metadata.version(_DISTRIBUTION) or _NO_VERSION
    except (metadata.PackageNotFoundError, KeyError):
        installed = _NO_VERSION
    line, supported = _line(installed), _line(SUPPORTED_TASK_SDK)
    if line == supported:
        return
    found = f"this environment has Task SDK {installed}"
    if line is not None and supported is not None and line < supported:
        raise UnsupportedAirflowError(
            f"the NovaFabric operators support Airflow {SUPPORTED_AIRFLOW} "
            f"(Task SDK {SUPPORTED_TASK_SDK}) and {found}"
        )
    log.warning(
        "the NovaFabric operators are tested on Airflow %s only and %s; they are used anyway",
        SUPPORTED_AIRFLOW, found,
    )
