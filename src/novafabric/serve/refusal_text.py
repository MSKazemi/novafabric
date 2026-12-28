"""Fixed text for refusals whose error message can quote server internals.

Shared by ``nova serve`` and ``nova server``. A message that is NovaFabric's own sentence
about the values of the request is still answered as it is; these are the others.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from novafabric.serve.safe_errors import client_error_text

#: ``DeleteBlockedError`` codes whose message and details name a file of the server.
_UNREADABLE = {
    "retention_policy_unavailable": (
        "a retention policy file cannot be read, so the deletion is refused"
    ),
    "worm_state_unavailable": "the WORM state cannot be read, so the deletion is refused",
}
_PATH_DETAILS = frozenset({"worm_db", "policy", "policies", "reason"})


#: The same codes when a command would replace a file of a capsule.
_UNCHANGEABLE = {
    "retention_policy_unavailable": "Change blocked: a retention policy cannot be read.",
    "worm_state_unavailable": "Change blocked: a WORM database cannot be read.",
    "hold_lock_unavailable": "Change blocked: the legal holds cannot be locked and read.",
}


def change_refusal(exc: Any, *, where: str) -> str:
    """The client text of a ``DeleteBlockedError`` that keeps a capsule as it is."""
    message = _UNCHANGEABLE.get(exc.code)
    if message is None:
        return str(exc)
    return client_error_text(exc, where=where, message=message)


def score_refusal(exc: Exception, *, run_id: str) -> str:
    """The client text for a refused score submission."""
    message = getattr(exc, "public_message", str(exc))
    if message == str(exc):
        return message
    return client_error_text(exc, where="score submission", message=message, run_id=run_id)


def delete_refusal(exc: Any, *, run_id: str) -> tuple[str, dict[str, object]]:
    """Message and details of a ``DeleteBlockedError``, without any file of the server."""
    details = {k: v for k, v in exc.details.items() if k not in _PATH_DETAILS}
    message = _UNREADABLE.get(exc.code)
    if message is None:
        return str(exc), details
    text = client_error_text(exc, where="capsule deletion", message=message, run_id=run_id)
    return text, details


def path_refusal(exc: Exception, *, field: str) -> str:
    """The client text for a request value that does not name an entry of its directory."""
    return client_error_text(
        exc,
        where="path check",
        message=(
            f"{field} refused: it must be one path segment that is not a symbolic link "
            "and stays inside its directory"
        ),
    )


def spec_refusal(exc: Exception, tmp_path: Path) -> str:
    """The validator's sentence about a submitted spec, without the server's temporary file.

    A file that cannot be read back is a failure of this server: the operating system's
    text goes to the log only.
    """
    if isinstance(exc.__cause__, OSError):
        return client_error_text(
            exc, where="reading the submitted spec", message="spec_yaml could not be read"
        )
    return str(exc).replace(str(tmp_path), "spec_yaml").replace(tmp_path.name, "spec_yaml")
