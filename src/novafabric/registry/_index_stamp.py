"""When the runs index may keep a row without reading its capsule's manifest again.

Reading 100,000 manifests is nearly all of the time ``nova serve`` takes to start, and
almost none of them changed since the last start. The row of a run therefore holds a
stamp of the ``capsule.yaml`` it was made from: the NovaFabric version that made the
row, and the file's size, modification time, change time and inode. When the file on
disk has the same stamp, the pass at the start keeps the row.

The stamp answers one question only: must the *list index* read this manifest again?
It is not evidence that a file is intact. Seals, ``nova verify``, legal holds, retention
and deletes read the capsule itself and never look here. ``nova ingest-capsule --all``
and the dashboard's reindex read every manifest whatever the stamp says.

A missing stamp, or any doubt, means: read the manifest. So there is no stamp for

- a file changed less than :data:`SETTLE_NS` before it was read: a second change could
  fall into the same tick of the file system's clock and leave every time as it was;
- a file that changed while it was read, a link, or anything but a regular file;
- a manifest over the size limit, whose row is a stand-in that a higher limit replaces.

What it cannot notice is a change of content that leaves the size, both times and the
inode as they were:

- where the system keeps no change time (Windows, FAT, some network shares), an edit of
  the same size after which the old modification time was put back;
- a clock set back, so that the edit gets the very times the file had before;
- a network mount that still answers with the attributes it cached (NFS: up to about a
  minute), or whose server clock is behind this machine's by more than the margin;
- a write below the file system: to the raw disk, or an image put back in place.

The list then shows the old values of that run until its manifest changes again or the
index is rebuilt with ``nova ingest-capsule --all``.
"""
from __future__ import annotations

import os
import stat
import time

from novafabric import __version__

#: How long a manifest must have been left alone. The coarsest clock in use counts in
#: steps of two seconds (FAT).
SETTLE_NS = 5_000_000_000


def current_stamp(manifest: str) -> str | None:
    """The stamp of the file as it is now, or ``None`` when it is no regular file."""
    st = _lstat(manifest)
    return None if st is None else _text(st)


class StampedRead:
    """Decides the stamp for a row from the file before and after it is read.

    Make it before the read; :meth:`stamp` after it.
    """

    def __init__(self, manifest: str) -> None:
        self._manifest = manifest
        self._before = _lstat(manifest)
        # Taken after the lstat: a change made from here on gets a later time than the
        # ones just read, if those are older than the margin.
        self._now_ns = time.time_ns()

    def stamp(self) -> str | None:
        before = self._before
        if before is None or max(before.st_mtime_ns, before.st_ctime_ns) > (
            self._now_ns - SETTLE_NS
        ):
            return None
        text = _text(before)
        return text if current_stamp(self._manifest) == text else None


def stamped_size(stamp: str) -> int:
    """The file size a stamp of :func:`current_stamp` holds."""
    return int(stamp.split(" ")[1])


def _lstat(manifest: str) -> os.stat_result | None:
    try:
        st = os.lstat(manifest)
    except (OSError, ValueError):
        return None
    return st if stat.S_ISREG(st.st_mode) else None


def _text(st: os.stat_result) -> str:
    # With the version: another release may make another row from the same manifest.
    return f"{__version__} {st.st_size} {st.st_mtime_ns} {st.st_ctime_ns} {st.st_ino}"
