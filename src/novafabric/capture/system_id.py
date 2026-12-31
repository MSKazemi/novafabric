"""The declared system identifier of a capsule (experimental).

``system_id`` is the name an operator gives the system a run belongs to, the same
name they put in an assessment cycle file (``nova diff --cycles``). NovaFabric
records it from an explicit source and never derives it from the host, the image,
the repository or the framework.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping

logger = logging.getLogger(__name__)

SYSTEM_ID_ENV_VAR = "NOVAFABRIC_SYSTEM_ID"
#: The rule an assessment cycle's ``system_id`` has: 1 to 200 characters, no control ones.
_SYSTEM_ID = re.compile(r"[^\x00-\x1f\x7f]{1,200}")


class InvalidSystemIdError(ValueError):
    """A system identifier given by flag or argument is not one."""


def is_system_id(value: object) -> bool:
    return isinstance(value, str) and _SYSTEM_ID.fullmatch(value) is not None


def _refusal(value: str) -> str | None:
    """Why *value* cannot name a system, or ``None`` when it can."""
    if not is_system_id(value):
        return "1 to 200 characters, without control characters"
    from novafabric.capture.secrets import scan_text_rule_ids  # noqa: PLC0415

    # The capsule would hold it redacted, and no cycle file would then match it.
    if scan_text_rule_ids(value):
        return "it looks like a secret, so the capsule would store it redacted"
    return None


def resolve_system_id(
    cli_value: str | None = None,
    sdk_value: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> str | None:
    """``--system-id``, else ``NOVAFABRIC_SYSTEM_ID``, else the SDK argument.

    An empty or blank value is not supplied. ``None`` when no source supplies one.

    Raises:
        InvalidSystemIdError: a flag or argument value is not an identifier, or
            looks like a secret. Such an environment value is warned about and
            skipped instead: it must not stop the workload.
    """
    env = os.environ if environ is None else environ
    for value, source in (
        (cli_value, "--system-id"),
        (env.get(SYSTEM_ID_ENV_VAR), SYSTEM_ID_ENV_VAR),
        (sdk_value, "system_id"),
    ):
        if value is None or not value.strip():
            continue
        reason = _refusal(value)
        if reason is None:
            return value
        # The value is not repeated: it is whatever was given, perhaps a secret.
        if source != SYSTEM_ID_ENV_VAR:
            raise InvalidSystemIdError(f"invalid system identifier from {source}: {reason}")
        logger.warning(
            "Ignoring invalid %s (%s): the capsule names no system", SYSTEM_ID_ENV_VAR, reason
        )
    return None
