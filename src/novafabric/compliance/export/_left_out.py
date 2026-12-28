"""What an export leaves out, and how it says so.

Hidden files and the masked manifest are for a caller who may not read the whole
capsule: ``nova serve`` uses them for the audit bundle and the RO-Crate below ``admin``,
and the CLI never does, the files being the local user's own. A file whose name cannot
be an archive member is left out for everyone.
"""

from __future__ import annotations

import re

#: Holds the signed copy of the whole manifest, so what is masked in
#: ``capsule.yaml`` can still be read from it.
SEAL_ENVELOPE = ".seal/manifest.dsse"

_DRIVE = re.compile(r"[A-Za-z]:[\\/]")


def unsafe_name_reason(rel: str) -> str | None:
    """Why capsule file *rel* cannot be an archive member, or None when it can."""
    try:
        rel.encode("utf-8")
    except UnicodeEncodeError:
        return "name is not UTF-8"
    if rel.startswith("\\") or _DRIVE.match(rel) or ".." in rel.replace("\\", "/").split("/"):
        return "name leads outside the archive where a backslash separates folders"
    return None


def printable_name(rel: str) -> str:
    """*rel* on one line that any UTF-8 document or terminal can take."""
    return "".join(
        c if c.isprintable() else c.encode("unicode_escape").decode("ascii") for c in rel
    )


def is_hidden(rel: str) -> bool:
    """True when capsule file *rel* is hidden by its name or a folder's.

    The seal's own ``.seal/`` folder is not: it is what a receiver verifies with.
    """
    parts = rel.split("/")
    if len(parts) > 1 and parts[0] == ".seal":
        parts = parts[1:]
    return any(part.startswith(".") for part in parts)


def left_out_lines(hidden: int, *, manifest_masked: bool, envelope: bool) -> list[str]:
    """What one capsule's export says it lacks; empty when it lacks nothing.

    A count, never the names of the hidden files. *envelope* is True when the seal's
    envelope was left out because it holds the masked text.
    """
    lines: list[str] = []
    if hidden:
        lines.append(
            f"{hidden} hidden file(s) left out. If the capsule's seal covers one, "
            "`nova verify` on this copy reports it missing."
        )
    if manifest_masked:
        lines.append(
            "capsule.yaml holds a fixed text in place of metadata.finalization_error."
        )
    if envelope:
        lines.append(
            f"{SEAL_ENVELOPE} left out, it holds that text: "
            "`nova verify` cannot verify the seal of this copy."
        )
    return lines
