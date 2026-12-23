"""Resolve the project's masking pipeline (ADR-0135).

One resolution for every path that runs maskers, so a replay or an experiment
cannot read a different config than ``nova capture`` would in the same directory.
"""
from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from novafabric.masking._models import MaskerSpec, MaskingConfigError, load_masking_config
from novafabric.masking._pipeline import MaskingPipeline
from novafabric.masking._registry import load_maskers

#: Relative to the working directory of the process that writes the capsule.
PROJECT_MASKING_CONFIG = Path(".novafabric") / "masking.yaml"


def load_project_pipeline(
    config_path: Path | None = None, extra_maskers: Sequence[str] = ()
) -> MaskingPipeline | None:
    """The pipeline for *config_path* (default: the project config); ``None`` if none.

    *extra_maskers* are appended with default bounds (``nova capture --masker``).

    Raises:
        MaskingConfigError: the config cannot be looked up, read or validated.
        MaskerRegistrationError: a configured masker cannot be loaded.
    """
    if config_path is None:
        try:
            found = PROJECT_MASKING_CONFIG.is_file()
        except OSError as exc:  # e.g. an unreadable .novafabric/: unknown is not absent
            raise MaskingConfigError(
                f"cannot look up masking config {PROJECT_MASKING_CONFIG}: {exc}"
            ) from exc
        if found:
            config_path = PROJECT_MASKING_CONFIG
    specs: list[MaskerSpec] = []
    if config_path is not None:
        config = load_masking_config(config_path)
        if config.masking.enabled:
            specs.extend(config.masking.maskers)
    specs.extend(MaskerSpec(id=name) for name in extra_maskers)
    if not specs:
        return None
    return MaskingPipeline(load_maskers(specs))
