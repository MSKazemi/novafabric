"""Names of URL query parameters whose value is a credential or a request signature.

One list for the recorded-URL mask (:mod:`novafabric.capture.events`) and the
``url-credential`` rule of the secret scanner, so the two cannot drift apart.
Names are lower case; both compare them without regard to case.
"""

from __future__ import annotations

__all__ = ["CODE_MIN_CHARS", "CREDENTIAL_PARAMS"]

CREDENTIAL_PARAMS: tuple[str, ...] = (
    "key", "api_key", "apikey", "api-key", "x-api-key", "x-goog-api-key", "subscription-key",
    "access_key", "token", "auth_token", "access_token", "client_secret", "password",
    "refresh_token", "id_token", "secret",
    "sig", "signature", "x-amz-credential", "x-amz-security-token", "x-amz-signature",
    "x-goog-signature", "code",
)

#: ``code`` is more often a status, country, language or error code. It is taken for a
#: credential (an OAuth authorization code, an Azure Functions key) from this length only.
CODE_MIN_CHARS = 16
