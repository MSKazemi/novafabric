"""Resolve the project's masking pipeline (ADR-0135).

One resolution for every path that runs maskers, so a replay or an experiment
cannot read a different config than ``nova capture`` would in the same directory.
"""
from __future__ import annotations

import os
import stat
from collections.abc import Sequence
from pathlib import Path

from novafabric.masking._models import MaskerSpec, MaskingConfigError, load_masking_config
from novafabric.masking._pipeline import MaskingPipeline
from novafabric.masking._registry import MaskerRegistrationError, inside, load_maskers

#: Relative to the working directory of the process that writes the capsule.
PROJECT_MASKING_CONFIG = Path(".novafabric") / "masking.yaml"


def _project_config_present() -> bool:
    """``False`` only when there is no entry; anything else unusable raises.

    Not ``Path.is_file()``: that answers ``False`` for a dangling or looping
    link, a directory and (Python 3.14) an unreadable parent, so a project that
    asks for masking would run without it.
    """
    try:
        for entry in (PROJECT_MASKING_CONFIG.parent, PROJECT_MASKING_CONFIG):
            try:
                os.lstat(entry)
            except (FileNotFoundError, NotADirectoryError):
                return False
            mode = os.stat(entry).st_mode  # a link that leads nowhere raises here
    except OSError as exc:
        raise MaskingConfigError(
            f"cannot look up masking config {PROJECT_MASKING_CONFIG}: {exc}"
        ) from exc
    if not stat.S_ISREG(mode):
        raise MaskingConfigError(f"masking config {PROJECT_MASKING_CONFIG} is not a file")
    return True


def project_maskers_configured() -> bool:
    """Whether the project config names a masker.

    For a step that cannot run them, such as recovery. A config that cannot be looked
    up, read or understood counts as yes (fail closed). No masker code is imported.
    """
    try:
        if not _project_config_present():
            return False
        config = load_masking_config(PROJECT_MASKING_CONFIG)
    except Exception:  # noqa: BLE001 — unknown is "configured"
        return True
    return config.masking.enabled and bool(config.masking.maskers)


def load_project_pipeline(
    config_path: Path | None = None,
    extra_maskers: Sequence[str] = (),
    *,
    untrusted_root: Path | None = None,
) -> MaskingPipeline | None:
    """The pipeline for *config_path* (default: the project config); ``None`` if none.

    *extra_maskers* are appended with default bounds (``nova capture --masker``).
    Neither the config, a masker module nor anything a masker imports, as it loads
    or later in ``mask()``, is taken from *untrusted_root* (the capsule being
    replayed): loading any of them runs its code.

    Raises:
        MaskingConfigError: the config cannot be looked up, read or validated.
        MaskerRegistrationError: a configured masker cannot be loaded.
    """
    if config_path is None and _project_config_present():
        config_path = PROJECT_MASKING_CONFIG
    specs: list[MaskerSpec] = []
    if config_path is not None:
        if untrusted_root is not None and inside(config_path, untrusted_root):
            raise MaskingConfigError(
                f"masking config {config_path} is inside the source capsule; refusing to "
                "load it (run the replay from your own project directory)"
            )
        config = load_masking_config(config_path)
        if config.masking.enabled:
            specs.extend(config.masking.maskers)
    for name in extra_maskers:
        if not name.strip():
            raise MaskerRegistrationError("a masker name is empty")
        specs.append(MaskerSpec(id=name))
    if not specs:
        return None
    return MaskingPipeline(load_maskers(specs, untrusted_root), untrusted_root=untrusted_root)
