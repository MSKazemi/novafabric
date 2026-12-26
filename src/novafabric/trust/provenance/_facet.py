"""Read one provenance facet of a capsule back, and say when it is not one."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

_FacetT = TypeVar("_FacetT", bound=BaseModel)

#: Characters of a field's position that a message repeats: a key is the capsule's text.
_SHOWN_CHARS = 200


class ProvenanceFacetError(ValueError):
    """A provenance facet is in the capsule but is not one.

    Raised instead of returning ``None``: an edited or corrupt facet read as "no
    facet" says that there was nothing to show or verify. The message names the
    facet and the first failing field, never a value.
    """


def read_facet(capsule: Mapping[str, Any], name: str, model: type[_FacetT]) -> _FacetT | None:
    """``facets.<name>`` as *model*; ``None`` only when the capsule has none.

    Raises:
        ProvenanceFacetError: it is there and is not one.
    """
    facets = capsule.get("facets")
    if facets is None:
        return None
    if not isinstance(facets, Mapping):
        raise ProvenanceFacetError(f"facets is a {type(facets).__name__}, not a mapping")
    if name not in facets:
        return None
    body = facets[name]
    if not isinstance(body, Mapping):
        raise ProvenanceFacetError(f"facets.{name} is a {type(body).__name__}, not a mapping")
    try:
        return model.model_validate(dict(body))
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"]) or "(the facet)"
        raise ProvenanceFacetError(
            f"facets.{name} is malformed: {where[:_SHOWN_CHARS]}: {first['msg']} "
            f"({exc.error_count()} problem(s))"
        ) from None
