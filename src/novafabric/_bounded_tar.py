"""A ``tarfile`` reader's bounds on what is read before a member is yielded.

``tarfile`` reads the headers in front of a member (pax, GNU long name, sparse maps)
whole into memory, and only then yields the member. A budget that is checked per member
never sees them, and each member keeps its own copy for as long as the archive is open.
"""

from __future__ import annotations

import tarfile

#: Largest pax or GNU long-name header body accepted. An honest one holds a path
#: and a few numbers (the packer's are a few hundred bytes). A ~2 MB ``.tar.gz``
#: whose one pax header expands to 2 GiB made ``nova import`` allocate 2 GiB.
MAX_EXTENDED_HEADER_BYTES = 1024 * 1024

#: The same over one archive. An entry with a long name needs some 200 bytes, so this
#: is room for far more entries than an import accepts.
MAX_TOTAL_EXTENDED_HEADER_BYTES = 16 * 1024 * 1024

#: The same over the global headers of one archive, which every later member copies. The
#: packer writes at most one.
MAX_TOTAL_GLOBAL_HEADER_BYTES = 1024 * 1024

#: For an archive that may honestly hold any number of entries, the total grows with the
#: file. The headers of an entry hold its path and a time. A set of equal files whose paths
#: are 3,600 bytes long, near the limit of the system, has 54 of these bytes for each of
#: its own; a usual set has far fewer.
HEADER_BYTES_PER_ARCHIVE_BYTE = 128

#: Extended headers in a row, in front of one entry. An honest entry has four at most.
#: ``tarfile`` parses each one's successor recursively, so some hundred of them raise
#: ``RecursionError``.
MAX_HEADER_CHAIN = 16

_EXTENDED_HEADER_TYPES = frozenset(
    {
        tarfile.XHDTYPE,
        tarfile.XGLTYPE,
        tarfile.SOLARIS_XHDTYPE,
        tarfile.GNUTYPE_LONGNAME,
        tarfile.GNUTYPE_LONGLINK,
    }
)

_SPARSE_REFUSED = "refused; pack it again without sparse entries (GNU tar: without --sparse)"


class TarHeaderError(tarfile.TarError):
    """The headers in front of a member are over a bound, or of a kind that is not read."""


def bounded_tarinfo(*, archive_bytes: int = 0) -> type[tarfile.TarInfo]:
    """A ``TarInfo`` class for **one** archive: it counts that archive's headers.

    Give *archive_bytes*, the size of the file, only for a kind of archive whose number of
    entries has no limit: all extended headers together may then hold
    :data:`HEADER_BYTES_PER_ARCHIVE_BYTE` times as much, when that is more.

    It refuses an oversized header before reading it. Sparse entries are refused too: the
    packer writes none, and a sparse map has no declared length to check, so ``tarfile``
    reads as much of it as the archive holds.

    ``_proc_member`` is where ``tarfile`` (3.12 to 3.14) dispatches on the header type,
    before the header's body is read, and ``_proc_gnusparse_*`` read the pax sparse maps.
    They are private, so ``tests/import_blob`` pins that they exist.
    """
    read = {"all": 0, "global": 0, "chain": 0}
    most = max(MAX_TOTAL_EXTENDED_HEADER_BYTES, HEADER_BYTES_PER_ARCHIVE_BYTE * archive_bytes)

    class BoundedTarInfo(tarfile.TarInfo):
        def _proc_member(self, tf: tarfile.TarFile) -> tarfile.TarInfo:
            if self.type == tarfile.GNUTYPE_SPARSE:
                raise TarHeaderError(f"sparse tar entry {self.name!r:.200} {_SPARSE_REFUSED}")
            if self.type in _EXTENDED_HEADER_TYPES:
                self._count_header()
            else:
                read["chain"] = 0
            result: tarfile.TarInfo = super()._proc_member(tf)  # type: ignore[misc]
            return result

        def _count_header(self) -> None:
            read["chain"] += 1
            if read["chain"] > MAX_HEADER_CHAIN:
                raise TarHeaderError("too many extended tar headers in a row; refused")
            if not 0 <= self.size <= MAX_EXTENDED_HEADER_BYTES:
                raise TarHeaderError(
                    f"extended tar header of {self.size} bytes exceeds "
                    f"{MAX_EXTENDED_HEADER_BYTES}; refused"
                )
            read["all"] += self.size
            if read["all"] > most:
                raise TarHeaderError(
                    f"the extended tar headers together exceed {most} bytes; refused"
                )
            if self.type == tarfile.XGLTYPE:
                read["global"] += self.size
                if read["global"] > MAX_TOTAL_GLOBAL_HEADER_BYTES:
                    raise TarHeaderError(
                        "the global tar headers together exceed "
                        f"{MAX_TOTAL_GLOBAL_HEADER_BYTES} bytes; refused"
                    )

        def _refuse_sparse(self, *_args: object) -> None:
            raise TarHeaderError(f"sparse tar entry {_SPARSE_REFUSED}")

        _proc_gnusparse_00 = _refuse_sparse
        _proc_gnusparse_01 = _refuse_sparse
        _proc_gnusparse_10 = _refuse_sparse

    return BoundedTarInfo
