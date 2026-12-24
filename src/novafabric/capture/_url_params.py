"""Names of URL query parameters whose value is a credential or a request signature.

One list for the recorded-URL mask (:mod:`novafabric.capture.events`) and the
``url-credential`` rule of the secret scanner, so the two cannot drift apart. The
support-bundle redactor reads nested names (``user[password]``) from here too.
Names are lower case; all compare them without regard to case.
"""

from __future__ import annotations

__all__ = [
    "CODE_MIN_CHARS",
    "CREDENTIAL_PARAMS",
    "INNER_APOSTROPHE",
    "NESTED_CREDENTIAL_PARAMS",
    "RECORDED_CREDENTIAL_PARAMS",
    "flat_name",
    "innermost_name",
]

CREDENTIAL_PARAMS: tuple[str, ...] = (
    "key", "api_key", "apikey", "api-key", "x-api-key", "x-goog-api-key", "subscription-key",
    "access_key", "token", "auth_token", "access_token", "client_secret", "password",
    "refresh_token", "id_token", "secret", "session_token", "client_assertion",
    "passwd", "pwd", "passphrase", "password_confirmation", "confirm_password",
    "current_password", "new_password", "old_password", "private_key", "secret_key",
    "sig", "signature", "x-amz-credential", "x-amz-security-token", "x-amz-signature",
    "x-goog-credential", "x-goog-signature", "code",
)

#: What the recorded-URL mask and the scanner rule read: the shared list and ``auth``.
#: ``auth`` is kept apart because the shared list is part of the replay match key.
RECORDED_CREDENTIAL_PARAMS: tuple[str, ...] = (*CREDENTIAL_PARAMS, "auth")

#: ``code`` is more often a status, country, language or error code. It is taken for a
#: credential (an OAuth authorization code, an Azure Functions key) from this length only.
CODE_MIN_CHARS = 16

#: Pattern: an apostrophe inside an unquoted value in a log line (``?token=it's-x``;
#: ``encodeURIComponent`` leaves it as it is), not the quote that closes the text around the
#: value: something other than a delimiter follows.
INNER_APOSTROPHE = r"""'(?![\s"',:;}\])>\\]|\Z)"""

#: The names that mark a credential inside brackets too (``user[password]=``,
#: ``token[]=``). ``key`` and ``code`` are left out: ``filter[key]=`` and
#: ``filter[code]=`` usually hold a plain field name or code.
NESTED_CREDENTIAL_PARAMS: tuple[str, ...] = tuple(
    name for name in CREDENTIAL_PARAMS if name not in ("key", "code")
)


def flat_name(name: str) -> str:
    """*name* without its indexes: ``key`` of ``key[]`` and ``key[0]``.

    A repeated parameter is no nested one: ``key[]=`` holds a key, ``filter[key]=`` the
    name of a field. A name that is nested, or not closed, is returned unchanged.
    """
    base, bracket, indexes = name.partition("[")
    if not bracket or not indexes.endswith("]"):
        return name
    if all(not part or part.isdigit() for part in indexes[:-1].split("][")):
        return base
    return name


def innermost_name(name: str) -> str:
    """The name that says what a nested parameter holds: ``password`` of ``user[password]``.

    An index is no name, so ``token[]`` and ``token[0]`` give ``token``. Only the
    innermost counts: the value of ``token_filter[status]`` is a status. Empty for a
    name that is not nested.
    """
    if not name.endswith("]"):
        return ""
    parts = name.replace("]", "").split("[")
    while parts and (not parts[-1] or parts[-1].isdigit()):
        parts.pop()
    return parts[-1] if parts else ""
