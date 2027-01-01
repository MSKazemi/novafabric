"""The length of an exception message that a manifest keeps."""

from __future__ import annotations

from typing import Final

from novafabric.capture.secrets import cut_after_redaction

#: Characters of an exception message kept. An exception can quote a whole response body,
#: and readers refuse a manifest over ``MAX_CAPSULE_MANIFEST_BYTES``, so an unbounded
#: message can leave a capsule that no command opens.
MAX_ERROR_CHARS: Final[int] = 8_000


def bounded_error_text(text: str) -> str:
    """*text*, or its redacted start when it is too long for a manifest, marked as cut."""
    if len(text) <= MAX_ERROR_CHARS:
        return text
    return f"{cut_after_redaction(text, MAX_ERROR_CHARS)} [cut from {len(text)} characters]"
