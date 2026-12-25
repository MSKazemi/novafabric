"""The path parameters of the routes that remove a role or a membership.

A role subject or membership principal can hold a ``/``. The server decodes ``%2F`` before it
matches a route, and ``{subject}`` stops at a ``/``, so such a role could not be taken away.

A route declares ``{subject:name}`` and ``{role:last}``, and every reader of route templates
writes them ``{subject}`` and ``{role}``, as the documentation does. Import this module before
such a route is declared.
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


register_url_convertor("name", _Name())
register_url_convertor("last", _Last())


def plain_template(template: str) -> str:
    """*template* as the route tables, metrics and documentation write it."""
    return re.sub(r":(?:name|last)\}", "}", template)
