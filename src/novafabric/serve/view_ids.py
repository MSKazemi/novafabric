# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""The id of a saved view, as a role below ``admin`` gets it.

The id is made from the name: lower case, with ``-`` for what is neither a letter nor a
digit. The rules of :mod:`novafabric.serve.reader_text` do not know that form, so the id
would show what they take out of the name. Where they change the name, or the id, such a
role gets a stand-in, which the routes that take an id take too. The stored id does not
change.

The stand-in is keyed by a random secret of this process, which is stored nowhere: it
cannot confirm a guess of the name, and it changes when the server starts again. One
process is enough: ``nova serve`` runs one, and ``nova server``, which can run several
workers, has no route with a saved view. A key that several processes agree on would have
to come from the server token; an ``operate`` caller, who can save a view and read its
stand-in, could then test guesses of that token offline.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from pathlib import Path
from typing import Final

from novafabric.serve.reader_text import clean_text

__all__ = ["shown_view_id", "stored_view_ref"]

_PREFIX: Final = "view-withheld-"
_STAND_IN: Final = re.compile(_PREFIX + "[0-9a-f]{16}")
_KEY: Final = secrets.token_bytes(32)


def shown_view_id(view_id: str, name: str) -> str:
    """*view_id*, or its stand-in where the cleaning changes the view's name or id."""
    if clean_text(name) == name and clean_text(view_id) == view_id:
        return view_id
    return _PREFIX + hmac.new(_KEY, view_id.encode(), hashlib.sha256).hexdigest()[:16]


def stored_view_ref(ref: str, views_dir: Path, *, most: int, follow_links: bool = True) -> str:
    """The stored id that *ref* stands for, or *ref* itself when it stands for none.

    The first *most* view files are looked at, as many as a listing shows.
    """
    if not _STAND_IN.fullmatch(ref):
        return ref
    from novafabric.views.store import list_views  # noqa: PLC0415

    views, _ = list_views(views_dir, most=most, follow_links=follow_links)
    return next((v.view_id for v in views if shown_view_id(v.view_id, v.name) == ref), ref)
