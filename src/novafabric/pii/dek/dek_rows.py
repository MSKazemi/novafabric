"""Rows of the DEK store that cannot be read: list them, repair one, remove one (ADR-0417).

Status: experimental, like the crypto-shred itself.

A row of ``data_subject_deks`` is the only copy of a subject's key, so:

- nothing is changed unless the caller applies the plan;
- the row is copied to ``<home>/dek-row-backups/`` before it is changed;
- a removal is refused under a legal hold, a WORM lock or the retention window, looking at
  every capsule store of the home, and when nothing shows whose key it is or that it was
  erased, unless the operator says so;
- a record that is not there, cannot be read or begins after the key was made never reads as
  "not erased";
- a key that can be read is erased only by a record that names it: a record of its subject
  alone may be of another key, another home's included;
- a key that an erasure destroyed is never made readable again;
- the audit log gets one entry, and no change is committed without it.

A row is named by a digest of its key, tenant and creation time, never of its subject: the
digest goes into the audit log, which cannot be edited after an erasure. SQLite's ``rowid``
is no name for it, because ``VACUUM`` can change it.

No key is ever returned, printed or logged.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import ExitStack, closing, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

from pydantic import BaseModel

from novafabric._paths import capsule_dir_for_home, project_runs_dir
from novafabric._safe_path import ensure_private_file
from novafabric._sqlite_util import refuse_database_in_sealed_capsule
from novafabric.pii._private_sqlite import prepare_private_database
from novafabric.pii.dek import window
from novafabric.pii.dek.store import (
    ErasureDeferredReceipt,
    ErasureHeldReceipt,
    ErasureReceipt,
    KeyCopiesRemainError,
    _last_use,
    active_erasure_holds,
    dek_fingerprint,
    drop_old_key_copies,
)
from novafabric.pii.erasure_audit import named_fingerprints, subject_audit_ref

logger = logging.getLogger(__name__)

#: ``<home>/<this>``: the rows as they were before a repair or removal. They hold keys.
ROW_BACKUP_DIR = "dek-row-backups"

#: How long a change waits for another program that uses the key store.
BUSY_TIMEOUT_S: float = 30.0

_COLUMNS = ("subject_id", "tenant_id", "dek_hex", "created_at")
_ROW_ID_DOMAIN = b"novafabric/dek-row/v1\x00"
_KEY_RE = re.compile(r"[0-9a-fA-F]{64}")
#: Half a key. A name or time that holds this much hex is not printed.
_KEY_LIKE_RE = re.compile(r"[0-9a-fA-F]{32}")
_WITHHELD = "[withheld: it looks like it holds a key]"

ErasureState = Literal["yes", "no", "unknown"]


class DekRowError(Exception):
    """A row cannot be found, or the key store cannot be read or changed."""


@dataclass(frozen=True)
class Refusal:
    """One reason not to change a row."""

    code: str
    message: str
    #: A legal hold or a WORM lock: the command exits 3, as ``nova pii erase`` does.
    held: bool = False


@dataclass(frozen=True)
class _Value:
    """One column of a row as SQLite stores it: its type, and its bytes."""

    kind: str
    raw: bytes | None

    @property
    def text(self) -> str | None:
        """The text of a UTF-8 text column, else None."""
        if self.kind != "text" or self.raw is None:
            return None
        try:
            return self.raw.decode("utf-8")
        except UnicodeDecodeError:
            return None


def _text_value(text: str) -> _Value:
    return _Value("text", text.encode("utf-8"))


@dataclass(frozen=True)
class _Row:
    rowid: int
    values: dict[str, _Value]

    def usable(self, column: str) -> str | None:
        """The text of *column* when the key store can use it, else None."""
        text = self.values[column].text
        if text is None:
            return None
        if column == "subject_id":
            return text or None
        if column == "dek_hex":
            return text if _KEY_RE.fullmatch(text) else None
        if column == "created_at":
            with suppress(ValueError):
                if datetime.fromisoformat(text).tzinfo is not None:
                    return text
            return None
        return text

    @property
    def damaged(self) -> list[str]:
        return [column for column in _COLUMNS if self.usable(column) is None]

    @property
    def row_id(self) -> str:
        digest = hashlib.sha256(_ROW_ID_DOMAIN)
        for column in ("dek_hex", "created_at", "tenant_id"):
            raw = self.values[column].raw or b""
            digest.update(len(raw).to_bytes(8, "big") + raw)
        return digest.hexdigest()[:16]

    @property
    def created_at(self) -> datetime | None:
        text = self.usable("created_at")
        return None if text is None else datetime.fromisoformat(text)

    def shown(self, column: str) -> str | None:
        """*column* as it may be printed: never anything that can be key material."""
        value = self.values[column]
        if value.raw is None:
            return None
        text = value.raw.decode("utf-8", "replace")
        key = self.values["dek_hex"].raw
        if _KEY_LIKE_RE.search(text) or (key and len(key) >= 8 and key in value.raw):
            return _WITHHELD
        return "".join(c if c.isprintable() else "\N{REPLACEMENT CHARACTER}" for c in text)


class DekRowReport(BaseModel):
    """A key-free view of one row that cannot be read."""

    row_id: str
    damaged: list[str]
    owner_shown: bool
    #: The stored name, only when asked for.
    subject: str | None = None
    created_at: str | None = None
    #: Whether an erasure of this key, or of this subject since it was made, is on record.
    erasure_on_record: ErasureState

    model_config = {"frozen": True}


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def _read_only(db_path: Path) -> sqlite3.Connection:
    """*db_path* opened so that nothing is written; a link or a special file is refused."""
    try:
        if not stat.S_ISREG(db_path.lstat().st_mode):
            raise DekRowError(f"{db_path} is not a regular file")
    except FileNotFoundError as exc:
        raise DekRowError(f"there is no key store at {db_path}") from exc
    uri = f"file:{quote(str(db_path.absolute()))}?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=BUSY_TIMEOUT_S)


def _rows(conn: sqlite3.Connection) -> Iterator[_Row]:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'data_subject_deks'").fetchone():
        return
    pairs = ", ".join(f"typeof({c}), CAST({c} AS BLOB)" for c in _COLUMNS)
    for rowid, *cells in conn.execute(
        f"SELECT rowid, {pairs} FROM data_subject_deks ORDER BY rowid"  # noqa: S608 - constants
    ).fetchall():
        yield _Row(
            rowid,
            {c: _Value(cells[2 * i], cells[2 * i + 1]) for i, c in enumerate(_COLUMNS)},
        )


def _all_rows(db_path: Path) -> list[_Row]:
    try:
        with closing(_read_only(db_path)) as conn:
            return list(_rows(conn))
    except sqlite3.Error as exc:
        raise DekRowError(f"{db_path} cannot be read ({type(exc).__name__})") from exc


def _one(rows: list[_Row], row_id: str) -> _Row:
    found = [row for row in rows if row.damaged and row.row_id == row_id]
    if not found:
        raise DekRowError(
            f"no row that cannot be read has the id {row_id!r}; see nova pii dek-rows list"
        )
    if len(found) > 1:
        raise DekRowError(
            f"{len(found)} rows have the id {row_id!r} and cannot be told apart, so none of them "
            "is changed"
        )
    return found[0]


class _Erasures:
    """The erasures on record for a home, by key fingerprint and by subject.

    Read from the audit log (``nova pii erase``, the REST routes, the erasure queue, a
    restore), from the receipts under ``evidence/erasure/`` and from the notes in ``dek.db``:
    a retention crypto-shred names its key only in the last two.
    """

    def __init__(self, home: Path) -> None:
        #: False when something that may record an erasure cannot be read.
        self.complete = True
        #: When the audit log begins; None without one. It tells nothing of what came before.
        self.log_start: datetime | None = None
        self.fingerprints: set[str] = set()
        #: When each subject was last erased, by HMAC (the audit log) and by id (receipts).
        self.by_ref: dict[str, datetime] = {}
        self.by_id: dict[str, datetime] = {}
        receipts = home / "evidence" / "erasure"
        self._read_log(receipts)
        self._read_receipts(receipts)
        self._read_notes(home / "dek.db")

    def _read_log(self, receipts: Path) -> None:
        from novafabric.audit import (  # noqa: PLC0415
            AuditEventType,
            AuditLog,
            resolve_audit_log_path,
        )

        damaged_lines: list[int] = []
        try:
            path = resolve_audit_log_path()
            exists = os.path.exists(path)  # asked first: AuditLog makes the folder of the log
            entries = AuditLog(path).query(bad_lines=damaged_lines) if exists else []
            if entries:
                self.log_start = entries[0].timestamp
            for entry in entries:
                details = entry.details
                if entry.event_type == AuditEventType.ERASURE_REQUEST:
                    if details.get("state") != "COMPLETED":
                        continue
                    if isinstance(ref := details.get("subject_ref"), str):
                        _latest(self.by_ref, ref, entry.timestamp)
                elif entry.event_type == AuditEventType.RESTORE_KEY_REPLAY:
                    if details.get("outcome") != "destroyed":
                        continue
                elif entry.event_type == AuditEventType.RETENTION_ACTION:
                    if (details.get("action"), details.get("outcome")) != (
                        "crypto-shred", "applied"
                    ):
                        continue
                    self._read_shred(details.get("erasure_receipt_ref"), receipts)
                else:
                    continue
                self.fingerprints.update(named_fingerprints(details))
        except Exception as exc:  # noqa: BLE001 - unknown is not "never erased"
            logger.warning("the audit log cannot be read: %s", type(exc).__name__)
            self.complete = False
        if damaged_lines:  # one of them may be the erasure
            self.complete = False

    def _read_receipts(self, folder: Path) -> None:
        """Every receipt of *folder*; one that cannot be read may be the erasure."""
        from novafabric.retention.holds import unresolved_link_on_path  # noqa: PLC0415

        try:
            names = os.listdir(folder)
        except FileNotFoundError:
            if unresolved_link_on_path(folder) is not None:
                self.complete = False
            return
        except OSError:
            self.complete = False
            return
        for name in sorted(names):
            if name.endswith(".receipt.json") and not self._read_receipt(folder / name):
                self.complete = False

    def _read_receipt(self, path: Path) -> bool:
        """Add what the receipt in *path* records; False when it cannot be told."""
        try:
            if not stat.S_ISREG(path.stat().st_mode):  # a pipe would never end
                return False
            text = path.read_bytes()
        except OSError:
            return False
        if self._add_receipt(text):
            return True
        for nothing_destroyed in (ErasureDeferredReceipt, ErasureHeldReceipt):
            with suppress(ValueError):
                nothing_destroyed.model_validate_json(text)
                return True
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            return False
        if not isinstance(data, dict) or data.get("kind") != "already_erased":
            return False
        # A repeated request: it names the key that was destroyed the first time.
        self.fingerprints.update(named_fingerprints(data))
        return True

    def _read_shred(self, ref: object, receipts: Path) -> None:
        """The receipt of a logged crypto-shred, where it was written or in this home."""
        if isinstance(ref, str):
            for path in (Path(ref), receipts / Path(ref).name):
                with suppress(OSError):
                    if self._add_receipt(path.read_bytes()):
                        return
        self.complete = False

    def _add_receipt(self, text: bytes) -> bool:
        try:
            receipt = ErasureReceipt.model_validate_json(text)
        except ValueError:  # a held or deferred receipt destroyed nothing
            return False
        self.fingerprints.update(named_fingerprints(receipt.model_dump()))
        _latest(self.by_id, receipt.subject_id, receipt.erased_at)
        return True

    def _read_notes(self, db_path: Path) -> None:
        """The receipts of erasures that are committed with the key and not yet on record."""
        table = "SELECT 1 FROM sqlite_master WHERE name = 'unrecorded_erasures'"
        try:
            with closing(_read_only(db_path)) as conn:
                if conn.execute(table).fetchone():
                    for (text,) in conn.execute(
                        "SELECT CAST(receipt_json AS BLOB) FROM unrecorded_erasures"
                    ).fetchall():
                        if not self._add_receipt(text or b""):
                            self.complete = False
        except (DekRowError, sqlite3.Error):
            self.complete = False

    def _last(self, subject: str) -> datetime | None:
        """When *subject* was last erased, by any record of it."""
        ref = subject_audit_ref(subject)
        times = [self.by_id.get(subject), None if ref is None else self.by_ref.get(ref)]
        return max((when for when in times if when is not None), default=None)

    def subject_erased_since(self, row: _Row) -> bool:
        """Whether the subject of *row* is on record as erased after its key was made."""
        subject, created = row.usable("subject_id"), row.created_at
        if subject is None or created is None:
            return False
        last = self._last(subject)
        # A key made after the erasure is that of a later capture.
        return last is not None and created <= last

    def state(self, row: _Row) -> ErasureState:
        """Whether an erasure of the key of *row* is on record."""
        key = row.values["dek_hex"].text
        if key is not None and key.isascii() and dek_fingerprint(key) in self.fingerprints:
            return "yes"
        subject = row.usable("subject_id")
        if subject is None:
            return "unknown"
        if self._last(subject) is not None and row.created_at is None:
            return "unknown"
        if self.subject_erased_since(row):
            # A key that can be read was compared above. The record of its subject can be of
            # another key: of another home that shares this audit log and pepper.
            return "yes" if row.usable("dek_hex") is None else "unknown"
        # "Not erased" needs a log that was there when the key was made: an erasure comes after
        # that, and a log that begins later (a lost one, started anew by any command, this one
        # included) may never have had it.
        created = row.created_at
        covered = created is not None and self.log_start is not None and self.log_start <= created
        # Without the pepper the entries of the log cannot be matched to a subject.
        known = subject_audit_ref(subject) is not None
        return "no" if self.complete and covered and known else "unknown"


def _latest(times: dict[str, datetime], name: str, when: datetime) -> None:
    times[name] = max(when, times.get(name, when))


def list_unreadable_rows(db_path: Path, *, show_subjects: bool = False) -> list[DekRowReport]:
    """Every row of *db_path* that cannot be read; none when there is no store. Writes nothing.

    Raises:
        DekRowError: the store is there and cannot be read.
    """
    if not os.path.lexists(db_path):
        return []
    damaged = [row for row in _all_rows(db_path) if row.damaged]
    if not damaged:
        return []
    erasures = _Erasures(db_path.parent)
    return [
        DekRowReport(
            row_id=row.row_id,
            damaged=row.damaged,
            owner_shown=row.usable("subject_id") is not None,
            subject=row.shown("subject_id") if show_subjects else None,
            created_at=row.usable("created_at") and row.shown("created_at"),
            erasure_on_record=erasures.state(row),
        )
        for row in damaged
    ]


# ---------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------


def _stores(home: Path, capsule_dir: Path) -> list[Path]:
    """Every capsule store that can hold a capsule of the deployment at *home*.

    The home's own trees, the configured store, *capsule_dir* and the project store of the
    working directory, where the SDK writes by default. The holds and locks beside each of
    them count: naming one store must not hide another.
    """
    from novafabric.backup.coverage import capsule_stores  # noqa: PLC0415

    return list(dict.fromkeys([*capsule_stores(home, capsule_dir), project_runs_dir()]))


def _hold_refusals(
    rows: list[_Row], row: _Row, home: Path, capsule_dir: Path
) -> list[Refusal]:
    """The legal holds that keep the key of *row*, a binding's included."""
    from novafabric.retention.binding_holds import (  # noqa: PLC0415
        all_binding_holds,
        holds_on_subject,
    )
    from novafabric.retention.holds import HoldLocations  # noqa: PLC0415

    stores = _stores(home, capsule_dir)
    locations = HoldLocations(*stores)
    subject = row.usable("subject_id")
    ids = [hold.hold_id for hold in active_erasure_holds(locations)]
    if subject is None:  # it may be the key of any held capsule
        ids += list(all_binding_holds(extra_roots=locations))
    else:
        # The store that was named and the configured one must be there, else any binding
        # holds; the others are looked at when they are.
        required = [capsule_dir]
        if os.environ.get("NOVAFABRIC_CAPSULE_DIR", "").strip():
            required.append(capsule_dir_for_home(home))
        ids += list(
            holds_on_subject(
                subject,
                extra_roots=locations,
                known_subjects=[n for r in rows if (n := r.usable("subject_id")) is not None],
                stores=required,
                other_stores=stores,
            )
        )
    if not ids:
        return []
    return [
        Refusal(
            "legal_hold",
            f"an active legal hold keeps the key: {', '.join(sorted(set(ids))[:5])}",
            held=True,
        )
    ]


def _worm_refusals(
    rows: list[_Row], row: _Row, home: Path, capsule_dir: Path
) -> list[Refusal]:
    """The WORM locks that keep the key of *row*: on a capsule that needs it, or may."""
    from novafabric.retention.binding_holds import subject_matcher  # noqa: PLC0415
    from novafabric.retention.holds import HoldLocations  # noqa: PLC0415
    from novafabric.retention.sweep import scan_capsules  # noqa: PLC0415
    from novafabric.retention.worm_state import (  # noqa: PLC0415
        WormStateUnavailableError,
        read_worm_locks,
        worm_db_paths,
        worm_hold,
    )

    def refused(why: str) -> list[Refusal]:
        return [Refusal("worm_hold", f"a WORM lock keeps the key: {why}", held=True)]

    now = datetime.now(timezone.utc)
    stores = _stores(home, capsule_dir)
    try:
        locks = read_worm_locks(worm_db_paths(extra_roots=HoldLocations(*stores)))
    except WormStateUnavailableError as exc:
        return refused(str(exc))
    active = {run: until for run, until in locks.items() if until > now}
    if not active:
        return []
    subject = row.usable("subject_id")
    if subject is None:
        return refused("a lock is active and the row does not show whose key it holds")
    known = [name for other in rows if (name := other.usable("subject_id")) is not None]
    may_carry = subject_matcher(subject, known_subjects=known)
    seen: set[str] = set()
    for store in stores:
        if not os.path.isdir(store):
            continue
        found = scan_capsules(store)
        if found.unreadable:
            return refused(f"a lock is active and a capsule under {store} cannot be read")
        for item in found.items:
            seen.add(item.item_id)
            if may_carry(item) and worm_hold(active, item.item_id, item.path, now=now):
                return refused(f"capsule {item.item_id} is locked and may need it")
    if missing := sorted(active.keys() - seen):
        return refused(
            f"{len(missing)} locked capsule(s) are not in a store that can be looked at, "
            f"{missing[0]} first"
        )
    return []


def _window_refusals(
    rows: list[_Row],
    row: _Row,
    home: Path,
    capsule_dir: Path,
    retention_months: int,
    stores_read: list[window.Looked],
) -> list[Refusal]:
    """The retention window of *row*, by the rule of an erasure (:mod:`.window`).

    *stores_read* keeps what was read of the stores: empty on the first call, which fills it.
    """
    if retention_months == 0:
        return []
    created = row.created_at
    if created is None:
        return [
            Refusal(
                "retention_unknown",
                "the time the key was made cannot be read, so the retention window cannot be "
                "checked; pass --retention-months 0 when no window applies",
            )
        ]
    required = [capsule_dir]
    if os.environ.get("NOVAFABRIC_CAPSULE_DIR", "").strip():
        required.append(capsule_dir_for_home(home))
    searched = list(dict.fromkeys([*required, *_stores(home, capsule_dir)]))
    key = row.usable("dek_hex")
    if not stores_read:
        stores_read.append(window.look(required, searched))
    with closing(_read_only(home / "dek.db")) as conn:
        used, damaged = _last_use(conn, [] if key is None else [key])
    deferral = window.judge(
        # A row that shows no subject may hold the key of any capsule that no other explains.
        row.usable("subject_id") or "",
        stores_read[0],
        months=retention_months,
        now=datetime.now(timezone.utc),
        key_made=created,
        last_used=used,
        last_use_unreadable=damaged,
        known_subjects=[n for r in rows if r != row and (n := r.usable("subject_id"))],
    )
    if deferral is None:
        return []
    why = deferral.reason.rstrip(".")  # the command ends the sentence
    if "--retention-months 0" not in why:
        why += ". Pass --retention-months 0 when no window applies"
    return [Refusal("retention_window", why)]


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

_CASTS = {
    "text": "CAST(? AS TEXT)",
    "integer": "CAST(CAST(? AS TEXT) AS INTEGER)",
    "real": "CAST(CAST(? AS TEXT) AS REAL)",
    "blob": "?",
    "null": "?",
}


def _write_backup(home: Path, row: _Row) -> Path:
    """Copy *row* as it is into a new database of its own, mode 0600, and flush it to disk.

    A database, so that ``--from-db`` reads it and every byte and type is kept.
    """
    directory = home / ROW_BACKUP_DIR
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink():
        raise DekRowError(f"{directory} is a link; no copy of a key is written through one")
    directory.chmod(0o700)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    path = directory / f"{stamp}-{row.row_id}.db"
    ensure_private_file(path)
    values = ", ".join(_CASTS[row.values[c].kind] for c in _COLUMNS)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA synchronous=FULL")
        with conn:
            # No types and no constraints: a damaged value is kept as it is.
            conn.execute(f"CREATE TABLE data_subject_deks ({', '.join(_COLUMNS)})")
            conn.execute(
                f"INSERT INTO data_subject_deks VALUES ({values})",  # noqa: S608 - constants
                [row.values[c].raw for c in _COLUMNS],
            )
    # The copy must be on disk before the row changes: its folder too, which may be new.
    for folder in (directory, home):
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    return path


def _audit(event: str, row_id: str, details: dict[str, Any]) -> None:
    from novafabric.audit import (  # noqa: PLC0415
        AuditEventType,
        AuditLog,
        resolve_audit_log_path,
    )

    AuditLog(resolve_audit_log_path()).append(
        event_type=AuditEventType(event),
        actor="cli-user",
        resource_id=f"dek-row:{row_id}",
        details=details,
    )


def _details(row: _Row, erasure: ErasureState) -> dict[str, Any]:
    """What the audit entry says of *row*: never the key, and the subject only as its HMAC."""
    subject = row.usable("subject_id")
    details: dict[str, Any] = {
        "row_id": row.row_id,
        "damaged": row.damaged,
        "owner": "unknown" if subject is None else "shown",
        "subject_ref": None if subject is None else subject_audit_ref(subject),
        "erasure_on_record": erasure,
    }
    if (key := row.usable("dek_hex")) is not None:
        details["dek_fingerprint"] = dek_fingerprint(key)
    return details


@dataclass
class Outcome:
    """What a repair or a removal would do, or did."""

    row_id: str
    damaged: list[str]
    refusals: list[Refusal]
    applied: bool = False
    backup: Path | None = None
    repaired: list[str] | None = None
    #: Another program was reading the store: the text of a removed key can stay in its files.
    key_text_may_remain: bool = False


def _open_to_change(db_path: Path) -> sqlite3.Connection:
    refuse_database_in_sealed_capsule(db_path)
    prepare_private_database(db_path)
    conn = sqlite3.connect(db_path, timeout=BUSY_TIMEOUT_S, isolation_level=None)
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA secure_delete=ON")
    return conn


def _commit_with_record(
    conn: sqlite3.Connection,
    home: Path,
    row: _Row,
    event: str,
    details: dict[str, Any],
    statements: list[tuple[str, list[object]]],
) -> Path:
    """Copy *row* aside, run *statements*, record them and commit; the caller holds the lock.

    Nothing is changed, and no copy is left, when the audit log takes no entry.
    """
    backup = _write_backup(home, row)
    details = {**details, "backup": backup.name}
    try:
        for statement, params in statements:
            conn.execute(statement, params)
    except BaseException:
        conn.execute("ROLLBACK")
        backup.unlink(missing_ok=True)
        raise
    try:
        _audit(event, row.row_id, {**details, "state": "COMPLETED"})
    except BaseException as exc:  # no record, no change
        conn.execute("ROLLBACK")
        backup.unlink(missing_ok=True)
        # The line can be written although its flush to disk failed: take it back.
        retracted = False
        with suppress(Exception):
            _audit(event, row.row_id, {**details, "state": "ABORTED"})
            retracted = True
        if not isinstance(exc, Exception):
            raise
        doubt = "" if retracted else f"; the log may still say COMPLETED for row {row.row_id}"
        raise DekRowError(
            f"the audit log takes no entry ({type(exc).__name__}), so nothing was changed{doubt}"
        ) from exc
    try:
        conn.execute("COMMIT")
    except sqlite3.Error as exc:
        # The log already says that it was done. The copy stays: what the file holds is not
        # certain here.
        with suppress(Exception):
            _audit(event, row.row_id, {**details, "state": "ABORTED"})
        raise DekRowError(
            f"the change could not be committed ({type(exc).__name__}). The row as it was is in "
            f"{backup}"
        ) from exc
    return backup


def remove_row(
    home: Path,
    row_id: str,
    *,
    capsule_dir: Path,
    retention_months: int,
    owner_unknown: bool = False,
    no_erasure_record: bool = False,
    apply: bool = False,
) -> Outcome:
    """Remove the row *row_id* from ``<home>/dek.db``, or say why not.

    Removing it destroys the key in it: only the copy under :data:`ROW_BACKUP_DIR` and backup
    sets hold it afterwards.

    Raises:
        DekRowError: there is no such row, or the store or the audit log cannot be written.
    """
    from novafabric.retention.holds import (  # noqa: PLC0415 - imports pii.dek
        HoldLocations,
        HoldLockError,
        deletion_guard,
    )

    db_path = home / "dek.db"
    stores_read: list[window.Looked] = []

    def check(rows: list[_Row]) -> tuple[_Row, ErasureState, list[Refusal]]:
        row = _one(rows, row_id)
        erasures = _Erasures(home)
        erasure = erasures.state(row)
        owner = row.usable("subject_id")
        refusals: list[Refusal] = []
        if owner is None and erasure != "yes" and not owner_unknown:
            refusals.append(
                Refusal(
                    "owner_not_shown",
                    "nothing shows whose key this is; pass --owner-unknown to remove it anyway",
                )
            )
        if erasure != "yes" and not no_erasure_record:
            if owner is None or erasure == "no":
                why = "no erasure of this key is on record, so it may be the key of a live subject"
            elif erasures.subject_erased_since(row):
                why = (
                    "an erasure of this subject is on record, but none that names this key, so "
                    "it may be the key of a live subject"
                )
            else:
                why = (
                    "whether this subject was erased cannot be told (is NOVA_PII_PEPPER set, "
                    "and does the audit log reach back to when the key was made?)"
                )
            refusals.append(
                Refusal(
                    "no_erasure_record",
                    f"{why}; its encrypted text could never be read again. Pass "
                    "--no-erasure-record to remove it anyway",
                )
            )
        refusals += _window_refusals(
            rows, row, home, capsule_dir, retention_months, stores_read
        )
        refusals += _hold_refusals(rows, row, home, capsule_dir)
        refusals += _worm_refusals(rows, row, home, capsule_dir)
        return row, erasure, refusals

    row, erasure, refusals = check(_all_rows(db_path))
    if refusals or not apply:
        return Outcome(row_id, row.damaged, refusals)

    try:
        # *kept_out* holds the hold-placement lock until the key is gone.
        with closing(_open_to_change(db_path)) as conn, ExitStack() as kept_out:
            # Before the lock: VACUUM takes no transaction. What it cannot clear is kept.
            drop_old_key_copies(conn)
            if stores_read:  # what arrived since, before the lock that a capture waits for
                stores_read[0] = window.look_again(stores_read[0])
            # A hold placed from here on waits; taken before the write lock.
            stores = _stores(home, capsule_dir)
            kept_out.enter_context(deletion_guard(HoldLocations(*stores), store=capsule_dir))
            conn.execute("BEGIN IMMEDIATE")
            try:
                # Read again under the lock: a hold placed meanwhile still wins.
                row, erasure, refusals = check(list(_rows(conn)))
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            if refusals:
                conn.execute("ROLLBACK")
                return Outcome(row_id, row.damaged, refusals)
            details = {
                **_details(row, erasure),
                "retention_months": retention_months,
                "owner_unknown": owner_unknown,
                "no_erasure_record": no_erasure_record,
            }
            backup = _commit_with_record(
                conn,
                home,
                row,
                "dek_row.remove",
                details,
                [
                    (
                        "UPDATE data_subject_deks SET dek_hex = ? WHERE rowid = ?",
                        [os.urandom(32).hex(), row.rowid],
                    ),
                    ("DELETE FROM data_subject_deks WHERE rowid = ?", [row.rowid]),
                ],
            )
            try:
                busy = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
            except sqlite3.Error:
                busy = 1
    except KeyCopiesRemainError as exc:
        raise DekRowError(str(exc)) from exc
    except HoldLockError as exc:
        raise DekRowError(f"{exc}; nothing was changed") from exc
    except sqlite3.Error as exc:
        raise DekRowError(f"{db_path} cannot be changed ({type(exc).__name__})") from exc
    return Outcome(
        row_id, row.damaged, [], applied=True, backup=backup, key_text_may_remain=bool(busy)
    )


def _donor(other: Path, row: _Row, subject: str | None) -> _Row:
    """The row of *other* that holds the same key as *row*.

    With a readable key that is the row with that key. Else the row of the same subject made
    at the same time: a row with another time holds another key.
    """
    try:  # reading a database can make side files beside it
        refuse_database_in_sealed_capsule(other)
    except Exception as exc:
        raise DekRowError(str(exc)) from exc
    rows = _all_rows(other)
    if (key := row.usable("dek_hex")) is not None:
        found = [r for r in rows if r.usable("dek_hex") == key]
    else:
        created = row.usable("created_at")
        if subject is None or created is None:
            raise DekRowError(
                "the key is damaged, and so is the name or the time of the row, so no row of "
                "another store can be matched to it"
            )
        found = [
            r for r in rows
            if r.usable("subject_id") == subject and r.usable("created_at") == created
        ]
    if len(found) != 1:
        raise DekRowError(f"{other} has {len(found)} rows that match this row; one is needed")
    return found[0]


def repair_row(
    home: Path,
    row_id: str,
    *,
    subject: str | None = None,
    tenant: str | None = None,
    from_db: Path | None = None,
    erasure_unchecked: bool = False,
    apply: bool = False,
) -> Outcome:
    """Fill the damaged columns of the row *row_id*, from *subject*, *tenant* or *from_db*.

    A column that can be read is never changed, and the row is only written when all of it
    can be read afterwards.

    Raises:
        DekRowError: there is no such row, no donor row, or the store or the audit log cannot
            be written.
    """
    db_path = home / "dek.db"
    if subject is None and tenant is None and from_db is None:
        raise DekRowError("nothing to repair with: pass --subject, --tenant or --from-db")

    def plan(rows: list[_Row]) -> tuple[_Row, _Row, list[Refusal]]:
        row = _one(rows, row_id)
        new: dict[str, _Value] = {}
        for column, given in (("subject_id", subject), ("tenant_id", tenant)):
            if given is None:
                continue
            if column not in row.damaged:
                raise DekRowError(f"{column} of this row can be read; it is not changed")
            try:
                new[column] = _text_value(given)
            except UnicodeEncodeError as exc:
                raise DekRowError(f"the value given for {column} is not valid Unicode") from exc
        if from_db is not None:
            owner = row.usable("subject_id") or subject
            donor = _donor(from_db, row, owner)
            donor_owner = donor.usable("subject_id")
            if owner is not None and donor_owner != owner:
                raise DekRowError(f"the matching row of {from_db} is of another subject")
            for column in row.damaged:
                if donor.usable(column) is not None:
                    new.setdefault(column, donor.values[column])
        fixed = _Row(row.rowid, {**row.values, **new})
        refusals: list[Refusal] = []
        if left := fixed.damaged:
            refusals.append(
                Refusal(
                    "still_damaged",
                    f"{', '.join(left)} would still be unreadable, so nothing is written",
                )
            )
        owner = fixed.usable("subject_id")
        if owner is not None and any(
            other.rowid != row.rowid and other.usable("subject_id") == owner for other in rows
        ):
            refusals.append(
                Refusal(
                    "subject_has_other_key",
                    "the subject has another key already (it was captured again); one subject "
                    "has one row",
                )
            )
        erasures = _Erasures(home)
        erasure = erasures.state(fixed)
        if erasure == "yes":
            refusals.append(
                Refusal(
                    "erased_key",
                    "this key was erased, and it is not made readable again; remove the row",
                )
            )
        elif erasures.subject_erased_since(fixed):
            refusals.append(
                Refusal(
                    "subject_erased",
                    "an erasure of this subject since the key was made is on record, so the key "
                    "is not made readable again",
                )
            )
        elif erasure == "unknown" and not erasure_unchecked:
            refusals.append(
                Refusal(
                    "erasure_unknown",
                    "whether this subject was erased cannot be told (is NOVA_PII_PEPPER set, "
                    "and does the audit log reach back to when the key was made?); check "
                    "your own records, then pass --erasure-unchecked",
                )
            )
        return row, fixed, refusals

    def outcome(row: _Row, fixed: _Row, refusals: list[Refusal]) -> Outcome:
        repaired = [c for c in _COLUMNS if fixed.values[c] != row.values[c]]
        return Outcome(row_id, row.damaged, refusals, repaired=repaired)

    row, fixed, refusals = plan(_all_rows(db_path))
    if refusals or not apply:
        return outcome(row, fixed, refusals)

    try:
        with closing(_open_to_change(db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row, fixed, refusals = plan(list(_rows(conn)))
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            result = outcome(row, fixed, refusals)
            if refusals:
                conn.execute("ROLLBACK")
                return result
            changed = result.repaired or []
            assignments = ", ".join(f"{c} = {_CASTS[fixed.values[c].kind]}" for c in changed)
            details = {
                **_details(fixed, _Erasures(home).state(fixed)),
                "row_id": row_id,
                "damaged": row.damaged,
                "repaired": changed,
                "from_db": from_db is not None,
                "erasure_unchecked": erasure_unchecked,
            }
            result.backup = _commit_with_record(
                conn,
                home,
                row,
                "dek_row.repair",
                details,
                [
                    (
                        f"UPDATE data_subject_deks SET {assignments} WHERE rowid = ?",  # noqa: S608
                        [*(fixed.values[c].raw for c in changed), row.rowid],
                    )
                ],
            )
            result.applied = True
            return result
    except sqlite3.Error as exc:
        raise DekRowError(f"{db_path} cannot be changed ({type(exc).__name__})") from exc
