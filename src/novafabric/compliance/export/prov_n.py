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
"""W3C PROV-N text export for NovaFabric Run Capsules (ADR-0176).

PROV-N (https://www.w3.org/TR/prov-n/) is the human-readable notation of the
same W3C PROV data model that :mod:`prov_json` already emits. To guarantee the
two serializations describe the **same** provenance graph, this module builds
the PROV-JSON document first (:func:`export_prov_json`) and renders it to PROV-N
— there is a single source of truth for the graph, and only the surface syntax
differs.

Faithful for entities, activities, and the three relation types NovaFabric emits
(``wasGeneratedBy``, ``used``, ``wasDerivedFrom``). Optional activity start/end
times are carried in PROV-JSON; in PROV-N they are emitted positionally only when
they are an xsd:dateTime, otherwise omitted (`-`) so output stays valid.
Usage and generation record no time of their own, so theirs is always ``-``: the
grammar does not allow the second argument without it.
"""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Any

from novafabric.compliance.export._seal_guard import sealed_export
from novafabric.compliance.export.prov_json import export_prov_json

# PROV-N writes dateTime literals bare, so the whole value must be a dateTime: a
# prefix match let the rest of a capsule's timestamp become PROV-N statements.
_DATETIME_RE = re.compile(
    r"\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])"
    r"T([01]\d|2[0-3]):[0-5]\d:[0-5]\d(\.\d+)?(Z|[+-]((0\d|1[0-3]):[0-5]\d|14:00))?",
    re.ASCII,
)
# Half a surrogate pair (a command argument or a name that is not UTF-8), or text spelled
# like its escape, with the backslashes before it. The lookbehind starts a match only at
# the head of a run of backslashes, so a long run is scanned once.
_SURROGATE_RE = re.compile(r"(?<!\\)(\\*)(?:([\ud800-\udfff])|(?=ud[89a-f][0-9a-f]{2}))")
# PROV-N predeclares these; a document must not declare them (section 3.7.4).
_PREDECLARED = frozenset({"prov", "xsd"})


@sealed_export()
def export_prov_n(capsule_dir: Path) -> str:
    """Generate a W3C PROV-N document (as text) from a capsule's lineage graph.

    Args:
        capsule_dir: Path to the capsule directory containing ``lineage.jsonl``.

    Returns:
        A PROV-N document string (``document`` … ``endDocument``).

    Raises:
        FileNotFoundError: If ``capsule_dir`` does not exist.
    """
    return prov_json_to_prov_n(export_prov_json(capsule_dir))


def _escape_string(value: str) -> str:
    """Escape a PROV-N string literal: backslash, double-quote and line breaks.

    A surrogate has no UTF-8 form and PROV-N has no escape for one, so it is spelled
    as the text ``\\udXXX``, as PROV-JSON and the HTML export spell it. Backslashes that
    are in *value* before such text are doubled, so an odd number of them means a
    surrogate and an even number means text that was already there.
    """
    value = _SURROGATE_RE.sub(_spell_surrogate, value)
    value = value.replace("\\", "\\\\").replace('"', '\\"')
    return value.replace("\n", "\\n").replace("\r", "\\r")


def _spell_surrogate(match: re.Match[str]) -> str:
    backslashes, half = match.groups()
    return backslashes * 2 + (f"\\u{ord(half):04x}" if half else "")


def _qname(name: str) -> str:
    """A ``prefix:local`` id as a PROV-N qualified name.

    A local part cannot start with ``-`` or ``.``, or end with ``.``, unless that
    character is backslash-escaped; the name it stands for is unchanged.
    """
    prefix, colon, local = name.partition(":")
    if local.endswith("."):
        local = f"{local[:-1]}\\."
    if local.startswith(("-", ".")):
        local = f"\\{local}"
    return f"{prefix}{colon}{local}"


def _render_attrs(attrs: dict[str, Any]) -> str:
    """Render an optional-attribute list ``[k=v, ...]`` or ``""`` if empty.

    ``prov:type`` values are qualified names (e.g. ``nf:Capsule``) → single-quoted
    per PROV-N; positional time keys are skipped (handled by the caller).
    """
    parts: list[str] = []
    for key, val in attrs.items():
        if key in ("prov:startTime", "prov:endTime"):
            continue  # positional on activity(), never an attribute
        if key == "prov:type":
            parts.append(f"{key}='{val}'")
        else:
            parts.append(f'{key}="{_escape_string(str(val))}"')
    return f"[{', '.join(parts)}]" if parts else ""


def _time_or_dash(value: Any) -> str:
    if not isinstance(value, str) or not _DATETIME_RE.fullmatch(value):
        return "-"
    try:
        date.fromisoformat(value[:10])  # the pattern accepts 30 February
    except ValueError:
        return "-"
    return value


def prov_json_to_prov_n(doc: dict[str, Any]) -> str:
    """Render a PROV-JSON ``dict`` (as produced by :func:`export_prov_json`) to PROV-N."""
    lines: list[str] = ["document"]

    prefixes = {k: v for k, v in doc.get("prefix", {}).items() if k not in _PREDECLARED}
    for prefix, uri in prefixes.items():
        lines.append(f"  prefix {prefix} <{uri}>")
    if prefixes:
        lines.append("")

    # Entities
    for eid, attrs in doc.get("entity", {}).items():
        eid = _qname(eid)
        rendered = _render_attrs(attrs or {})
        lines.append(f"  entity({eid}, {rendered})" if rendered else f"  entity({eid})")

    # Activities: activity(id, startTime, endTime, [attrs])
    for aid, attrs in doc.get("activity", {}).items():
        aid, attrs = _qname(aid), attrs or {}
        start = _time_or_dash(attrs.get("prov:startTime"))
        end = _time_or_dash(attrs.get("prov:endTime"))
        rendered = _render_attrs(attrs)
        if start == "-" and end == "-" and not rendered:
            lines.append(f"  activity({aid})")
        else:
            tail = f", {rendered}" if rendered else ""
            lines.append(f"  activity({aid}, {start}, {end}{tail})")

    # Relations (identifier before ';' is optional but we keep it for traceability)
    for rid, rel in doc.get("wasGeneratedBy", {}).items():
        entity, activity = _qname(rel["prov:entity"]), _qname(rel["prov:activity"])
        lines.append(f"  wasGeneratedBy({_qname(rid)}; {entity}, {activity}, -)")
    for rid, rel in doc.get("used", {}).items():
        activity, entity = _qname(rel["prov:activity"]), _qname(rel["prov:entity"])
        lines.append(f"  used({_qname(rid)}; {activity}, {entity}, -)")
    for rid, rel in doc.get("wasDerivedFrom", {}).items():
        generated = _qname(rel["prov:generatedEntity"])
        used = _qname(rel["prov:usedEntity"])
        lines.append(f"  wasDerivedFrom({_qname(rid)}; {generated}, {used})")

    lines.append("endDocument")
    return "\n".join(lines) + "\n"
