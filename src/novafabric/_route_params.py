"""Path parameters that can hold a ``/``: role subjects, members and asset names.

The server decodes ``%2F`` before it matches a route, and ``{subject}`` or ``{name}`` stops at a
``/``, so such a role could not be taken away, nor such an asset viewed or promoted.

A route declares ``{subject:name}``, ``{role:last}``, ``{name:asset}`` or
``{version:asset_version}``, and every reader of route templates writes them ``{subject}``,
``{role}``, ``{name}`` and ``{version}``, as the documentation does. Import this module before
such a route is declared.

When a path ends in ``/`` and matches nothing, the router redirects to it without the ``/``.
In that ``Location`` a decoded ``#`` or ``?`` ends the path early, so a name holding a ``/``
could send a client that follows to another route. ``last``, ``asset`` and ``asset_version``
are written to prevent that.
"""

from __future__ import annotations

import re

from starlette.convertors import Convertor, register_url_convertor


class _Text(Convertor[str]):
    def convert(self, value: str) -> str:
        return value

    def to_string(self, value: str) -> str:
        return value


class _Name(_Text):
    # Not ``{x:path}``: that stops at a line break, which a name stored by an earlier
    # version can hold.
    regex = r"[\s\S]+"


class _Last(_Text):
    # The last segment takes any slashes after it, and then names nothing: a 404. Otherwise
    # the router redirects to the path without them, where a decoded "#" or "?" of the name
    # ends the path early, and a client that follows removes the role of another name.
    regex = r"[^/]+/*"


class _Asset(_Text):
    # An asset name, slashes and all; it is only ever looked up in the registry. Not matched,
    # see the module text: one whose text up to a "#" or "?" reads as the path of a POST
    # route, and one with a "." or ".." segment, which a redirected client would resolve.
    regex = (
        r"(?!(?:[\s\S]*/)?\.\.?(?:[/?#]|$))"
        r"(?![\s\S]*/(?:approve|eval|promote|rollback)/*[?#])[\s\S]+"
    )


class _AssetVersion(_Text):
    # A version followed by slashes is served as it is, not redirected. Only what reads as a
    # version, so "/{id}/approvals/" still redirects.
    regex = r"(?:(?:v?[0-9][^/]*|latest)/+|[^/]+)"

    def convert(self, value: str) -> str:
        return value.rstrip("/")


register_url_convertor("name", _Name())
register_url_convertor("last", _Last())
register_url_convertor("asset", _Asset())
register_url_convertor("asset_version", _AssetVersion())


def plain_template(template: str) -> str:
    """*template* as the route tables, metrics and documentation write it."""
    return re.sub(r":(?:name|last|asset|asset_version)\}", "}", template)
