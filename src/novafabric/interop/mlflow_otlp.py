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

"""Opt-in export of one capsule's call metadata to an MLflow tracing server (experimental).

It is :func:`novafabric.interop.otlp_export.export_capsule` plus the header
MLflow needs to file a trace under an experiment. The refusals, the metadata-only
request and the status values are that module's. ``mlflow`` is not imported and
no environment variable is read, so there is no default destination.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Final

from novafabric.interop.otlp_export import (
    OtlpEncoding,
    OtlpExportError,
    OtlpExportResult,
    export_capsule,
)

_EXPERIMENT_HEADER: Final = "x-mlflow-experiment-id"
_EXPERIMENT_ID: Final = re.compile(r"[0-9A-Za-z_-]{1,64}")


def export_to_mlflow(
    capsule_dir: str | Path,
    endpoint: str,
    *,
    experiment_id: str,
    headers: Mapping[str, str] | None = None,
    timeout_s: float = 10.0,
    encoding: OtlpEncoding = "json",
) -> OtlpExportResult:
    """Send the capsule's call metadata to an MLflow experiment, once.

    *endpoint* is the full traces URL, for example ``https://host/v1/traces``;
    nothing is appended. *headers* carries any authentication. A delivery
    failure is reported in ``status``, not raised. *encoding* is that of
    :func:`~novafabric.interop.otlp_export.export_capsule`.

    Raises:
        OtlpExportError: an experiment id that is missing, malformed or also
            given in *headers*, or anything ``export_capsule`` refuses. Nothing
            has been sent.
    """
    if not _EXPERIMENT_ID.fullmatch(experiment_id):
        raise OtlpExportError(
            "experiment_id must be 1 to 64 letters, digits, hyphens or underscores"
        )
    given = dict(headers or {})
    if any(name.lower() == _EXPERIMENT_HEADER for name in given):
        raise OtlpExportError(f"pass experiment_id, not the {_EXPERIMENT_HEADER} header")
    given[_EXPERIMENT_HEADER] = experiment_id
    return export_capsule(
        capsule_dir, endpoint, headers=given, timeout_s=timeout_s, encoding=encoding
    )
