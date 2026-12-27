"""What an export for a caller who may not read the whole capsule leaves out.

``nova serve`` uses it for the audit bundle and the RO-Crate below ``admin``. The CLI
never does: the files are the local user's own.
"""

from __future__ import annotations

#: Holds the signed copy of the whole manifest, so what is masked in
#: ``capsule.yaml`` can still be read from it.
SEAL_ENVELOPE = ".seal/manifest.dsse"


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
