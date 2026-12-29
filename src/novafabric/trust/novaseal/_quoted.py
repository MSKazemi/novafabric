# Copyright 2024 NovaFabric Contributors
# SPDX-License-Identifier: Apache-2.0
"""Quote a value of a capsule in an error only when it has its expected form.

``log-entry.json`` and the DSSE envelope are outside the signature, so anyone who
holds a capsule can write anything into them. A verification error is read by
people, API clients and model-driven clients, so a value that is not what the
field holds is not repeated to them.

A manifest key or a file name of a manifest has no such form: any words can be one. For
a caller that returns no capsule content, only NovaFabric's own names are repeated.
"""

from __future__ import annotations

import functools
import json
import re
import unicodedata
from importlib import resources
from typing import Final

from novafabric._capsule_incomplete import (
    CAPSULE_STREAM_FILES,
    RECOVERED_NAME,
    STRICT_STREAM_FILES,
)
from novafabric._capsule_manifest import MANIFEST_NAMES
from novafabric.trust.novaseal.first_divergence import EVENT_STREAM_FILES

NOT_WELL_FORMED: Final[str] = "(not well formed)"

#: A SHA-256 as the log records it, with or without its algorithm name.
SHA256_HEX: Final[re.Pattern[str]] = re.compile(r"(?:sha256:)?[0-9a-f]{64}")
#: A DSSE ``payloadType``: a media type, which cannot hold a path or an address.
MEDIA_TYPE: Final[re.Pattern[str]] = re.compile(r"(?:application|text)/[A-Za-z0-9.+_-]{1,100}")
#: A file name: one path segment, no space.
FILE_NAME: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


#: The punctuation a shown name may hold, beside letters, marks and digits of any script.
_NAME_PUNCTUATION: Final[frozenset[str]] = frozenset("._+-")
#: Letters and marks that show nothing or a blank: joiner, script fillers, inherent vowels
#: and variation selectors. Spaces, controls, bidi and format characters are no letter,
#: mark or digit, so they are refused without being listed.
_UNSEEN: Final[re.Pattern[str]] = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u3164\ufe00-\ufe0f\uffa0"
    "\U00013441\U00013442\U00016fe4\U000e0100-\U000e01ef]"
)
#: An id, the form ``get_capsule_summary`` asks of a ``run_id``: ASCII, no separator.
ID_FORM: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}")
WITHHELD_NAME: Final[str] = "<withheld name>"


def is_name_path(value: str) -> bool:
    """True when *value* is a path of names with no space and nothing unseen.

    Letters, combining marks and digits of any script and ``. _ + -``, in segments
    split by ``/``. Words joined by those, or a script written without spaces, can
    still spell a sentence.
    """
    if _UNSEEN.search(value):
        return False
    return all(
        segment
        and all(
            char in _NAME_PUNCTUATION or unicodedata.category(char)[0] in "LMN"
            for char in segment
        )
        for segment in value.removeprefix("/").removesuffix("/").split("/")
    )


def shown_name(value: object) -> str:
    """*value* when :func:`is_name_path` accepts it, else :data:`WITHHELD_NAME`."""
    if isinstance(value, str) and is_name_path(value):
        return value
    return WITHHELD_NAME


def shown_id(value: object) -> str:
    """*value* when it is id-shaped (:data:`ID_FORM`), else :data:`WITHHELD_NAME`."""
    if isinstance(value, str) and ID_FORM.fullmatch(value):
        return value
    return WITHHELD_NAME


UNNAMED_FIELD: Final[str] = "<unnamed field>"
UNNAMED_FILE: Final[str] = "<unnamed file>"

#: The files NovaFabric itself writes into a capsule under a fixed name.
_OWN_FILES: Final[frozenset[str]] = frozenset(
    {
        *MANIFEST_NAMES,
        *CAPSULE_STREAM_FILES,
        *STRICT_STREAM_FILES,
        *EVENT_STREAM_FILES,
        RECOVERED_NAME,
        "capture-health.json",
        "env.lock",
        "evaluator_events.jsonl",
        "file-effects.json",
        "gateway_receipts.jsonl",
        "guardrail_events.jsonl",
        "memory_operations.jsonl",
        "outputs/stderr.txt",
        "outputs/stdout.txt",
        "redaction-proof.json",
        "redaction_manifest.json",
        "replay.yaml",
        "reranker_events.jsonl",
        "state_transitions.jsonl",
        "tool-permission-events.jsonl",
        "vector_retrievals.jsonl",
    }
)


@functools.cache
def _manifest_fields() -> frozenset[str]:
    """The top-level keys of the run-capsule schema."""
    schema = resources.files("novafabric") / "schemas" / "run-capsule.schema.json"
    return frozenset(json.loads(schema.read_text(encoding="utf-8"))["properties"])


def own_field(key: str) -> str:
    """*key* when the run-capsule schema names it, else :data:`UNNAMED_FIELD`."""
    return key if key in _manifest_fields() else UNNAMED_FIELD


def own_file(path: str) -> str:
    """*path* when NovaFabric writes a file of that name, else :data:`UNNAMED_FILE`."""
    return path if path in _OWN_FILES else UNNAMED_FILE


class Reason(str):
    """A failure line that repeats text of a manifest; :attr:`plain` does not."""

    plain: str

    def __new__(cls, line: str, plain: str) -> Reason:
        reason = super().__new__(cls, line)
        reason.plain = plain
        return reason

    def __getnewargs__(self) -> tuple[str, str]:  # type: ignore[override]
        """A copy or a pickle is built from these; ``str`` alone gives only the line."""
        return str(self), self.plain


def plain_line(line: str) -> str:
    """*line* without the manifest text it repeats."""
    return line.plain if isinstance(line, Reason) else line


def quoted(value: object, form: re.Pattern[str] | None = None) -> str:
    """``repr(value)`` for null, a number, a boolean or text matching *form*;
    :data:`NOT_WELL_FORMED` for anything else."""
    if value is None or isinstance(value, int | float):
        return repr(value)
    if isinstance(value, str) and form is not None and form.fullmatch(value):
        return repr(value)
    return NOT_WELL_FORMED
