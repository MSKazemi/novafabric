"""``WWW-Authenticate`` on the ``401`` answers of ``nova server`` (RFC 9110, section 11.6.1).

The scheme is always ``Bearer``. A browser opens its own sign-in window only for a scheme it
implements itself (``Basic``, ``Digest``, ``Negotiate``, ``NTLM``), so none of those is ever
named here.
"""

from __future__ import annotations

from typing import Final

from fastapi import Request

__all__ = ["SCIM_REALM", "SERVER_REALM", "bearer_challenge", "step_up_challenge"]

SERVER_REALM: Final[str] = "nova-server"
#: The provisioning token of ``/scim/v2`` is another credential than the ``/v0`` ones.
SCIM_REALM: Final[str] = "nova-server-scim"


def bearer_challenge(request: Request, *, realm: str = SERVER_REALM) -> dict[str, str]:
    """The header for a refused *request*.

    ``error`` is there only when a bearer token was sent (RFC 6750, section 3.1). Why it was
    refused stays in the body.
    """
    challenge = f'Bearer realm="{realm}"'
    if request.headers.get("Authorization", "").lower().startswith("bearer "):
        challenge += ', error="invalid_token"'
    return {"WWW-Authenticate": challenge}


def step_up_challenge(max_age_seconds: int) -> dict[str, str]:
    """The header for a valid sign-in that is too old (RFC 9470, section 3)."""
    return {
        "WWW-Authenticate": f'Bearer realm="{SERVER_REALM}", '
        f'error="insufficient_user_authentication", max_age="{max_age_seconds}"'
    }
