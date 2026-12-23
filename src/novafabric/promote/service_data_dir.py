"""The promote bundle store's directory for the REST server and the dashboard.

Both read and write the store ``nova seal`` uses, so a proposal made on the command line is
the one they show: :func:`novafabric._paths.seal_data_dir`. With ``NOVAFABRIC_HOME`` unset
they used ``~/.novafabric`` before that was one rule; what is there is still read
(:func:`novafabric._paths.seal_fallback_data_dirs`), and the first call that finds a bundle
not yet copied logs one warning naming both places.
"""

from __future__ import annotations

import logging
from pathlib import Path

from novafabric import _paths
from novafabric.promote.state_migration import uncopied_capsules

logger = logging.getLogger(__name__)

_warned = False


def service_seal_data_dir() -> Path:
    """The store directory for the server and the dashboard: ``seal_data_dir()``.

    Logs one warning per process when an older directory holds bundles this one does not.
    """
    global _warned  # noqa: PLW0603 — once per process, not per request
    chosen = _paths.seal_data_dir()
    if _warned:
        return chosen
    for old in _paths.seal_fallback_data_dirs(chosen):
        if not uncopied_capsules(chosen, old):
            continue
        _warned = True
        logger.warning(
            "seal bundles under %s are read from there but not written there: the server "
            "and the dashboard write to the directory `nova seal` uses, %s. "
            "`nova seal migrate-bundles` lists what it would copy.",
            old,
            chosen,
        )
        break
    return chosen
