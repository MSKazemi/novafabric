"""What the orchestrating process may read for a confined replay.

The fidelity file checks (``_fidelity.py``) run outside the sandbox, over paths a
capsule records and paths the replayed processes report: neither may choose what
this process reads. A replay that is sandboxed, or runs in a directory made for
it, reads only inside that directory, through no symbolic link. A local replay
that is neither has no :class:`Reach` and reads as before.
"""

from __future__ import annotations

import os
from pathlib import Path

from novafabric._capsule_fs import (
    CapsuleEntryError,
    CapsuleSpecialFileError,
    capsule_root_pin_scope,
    open_capsule_file,
    pin_capsule_root,
)


class Reach:
    """The one directory a confined replay reads, held to its identity now --
    before the replayed command runs."""

    def __init__(self, directory: Path) -> None:
        self._root = os.path.abspath(directory)
        st = os.stat(self._root)
        self._identity = (st.st_dev, st.st_ino)

    def contains(self, path: Path) -> bool:
        """By name alone: nothing is looked up."""
        text = os.path.abspath(path)
        return text == self._root or text.startswith(self._root.rstrip(os.sep) + os.sep)

    def open(self, path: Path) -> int:
        """A read descriptor on the regular file *path*; the caller closes it.

        Raises:
            FileNotFoundError: nothing is there.
            CapsuleSpecialFileError: it is not a regular file.
            CapsuleEntryError: it is outside, behind a symbolic link or unreadable.
        """
        if not self.contains(path):
            raise CapsuleEntryError("outside the directory this replay may read")
        text = os.path.abspath(path)
        if text == self._root:
            raise CapsuleSpecialFileError("a directory")
        try:
            with capsule_root_pin_scope():
                root = Path(self._root)
                pin_capsule_root(root, self._identity)
                rel = os.path.relpath(text, self._root)
                with open_capsule_file(root, rel, operation="nova replay") as handle:
                    return os.dup(handle.fileno())
        except (FileNotFoundError, NotADirectoryError) as exc:
            raise FileNotFoundError("nothing is there") from exc
        except (OSError, ValueError) as exc:
            raise CapsuleEntryError("unreadable") from exc
