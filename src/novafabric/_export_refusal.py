"""What the ``nova`` root command catches and prints for any export it may run.

Apart from :mod:`novafabric.compliance.export._seal_guard`, which raises and records
them, because the root command needs these names at the start of *every* command. The
guard imports the seal verifier, the ledger and their cryptography: ``nova capture``
paid for that before each run, and an unsealed run used none of it.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from novafabric._command_line import nova_command

#: What the running command left out or could not cover, for the CLI to say once.
_NOTES: ContextVar[list[str] | None] = ContextVar("nova_export_notes", default=None)


def add_export_note(text: str) -> None:
    notes = _NOTES.get()
    if notes is not None and text not in notes:
        notes.append(text)


def export_notes_wanted() -> bool:
    """Whether someone collects notes, for one that costs a read to make."""
    return _NOTES.get() is not None


@contextmanager
def collect_export_notes() -> Iterator[list[str]]:
    """The notes exports make while this block runs."""
    notes: list[str] = []
    token = _NOTES.set(notes)
    try:
        yield notes
    finally:
        _NOTES.reset(token)


class CapsuleSealInvalidError(ValueError):
    """A capsule carries a ``.seal`` that fails verification; refuse to export it."""

    def __init__(self, capsule_dir: Path, reason: str = "seal_failed", detail: str = "") -> None:
        from novafabric.trust.novaseal.removed_seal import CANNOT_TELL_SEALED  # noqa: PLC0415

        self.capsule_dir = capsule_dir
        self.detail = detail
        #: A :data:`~novafabric.trust.novaseal.capsule_verify.SEAL_REASONS` code.
        self.reason = reason
        if detail == CANNOT_TELL_SEALED:
            problem = detail.rstrip(".")
        elif reason == "seal_removed":
            problem = "the capsule's .seal was removed and no record explains it"
        elif reason == "seal_config_unusable":
            problem = f"its seal could not be checked, the NovaSeal configuration failed: {detail}"
        else:
            problem = "the capsule carries a .seal that failed seal verification"
        super().__init__(
            f"{capsule_dir}: {problem} "
            f"(reason: {reason}); refusing to export evidence from it — "
            f"run `{nova_command('nova verify', capsule_dir)}` to list the problem. "
            "The capsule's files "
            "stay readable in that directory."
        )
