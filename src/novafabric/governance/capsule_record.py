"""The AI system a run capsule declares, for risk-tier classification.

One reading of the ``asset`` block, shared by ``nova classify from-capsule`` and
the dashboard's classify route, so both answer the same for the same capsule.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from novafabric.governance.models import AISystemRecord


class CapsuleSystemError(ValueError):
    """The manifest declares no system that can be classified.

    The message names the fields at fault and never carries their values.
    """


def record_from_manifest(manifest: Mapping[str, Any], run_label: str) -> AISystemRecord:
    """The :class:`AISystemRecord` declared by *manifest*'s ``asset`` block.

    ``asset.domain`` and ``asset.description`` are required. Nothing stands in
    for them: a tier for a system nobody described reads as a verdict. *run_label*
    names the system when ``asset.name`` does not.

    Raises:
        CapsuleSystemError: ``asset`` is not a mapping, a required field is
            missing or blank, or a declared field has an invalid value.
    """
    asset: Any = manifest.get("asset") or {}
    if not isinstance(asset, dict):
        raise CapsuleSystemError("capsule.yaml: 'asset' is not a mapping.")
    missing = [
        f"asset.{key}"
        for key in ("domain", "description")
        if not (isinstance(asset.get(key), str) and asset[key].strip())
    ]
    if missing:
        raise CapsuleSystemError(
            f"capsule.yaml has no {' or '.join(missing)}, so nothing was classified. "
            "Describe the system with 'nova classify run'."
        )

    data = {k: v for k, v in asset.items() if k in AISystemRecord.model_fields}
    data["name"] = str(asset.get("name") or run_label)
    data["use_case_domain"] = asset["domain"]
    data["deployment_context"] = str(
        asset.get("deployment_context") or asset.get("use_case") or asset["domain"]
    )
    try:
        return AISystemRecord.model_validate(data)
    except ValidationError as exc:
        fields = ", ".join(sorted({str(e["loc"][0]) for e in exc.errors() if e["loc"]}))
        raise CapsuleSystemError(f"Invalid input field(s): {fields}") from exc
