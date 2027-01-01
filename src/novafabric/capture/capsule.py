from __future__ import annotations

import json
import logging
import os
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from novafabric._capsule_fs import open_capsule_file_for_write, replace_capsule_file
from novafabric._paths import absolute_path
from novafabric.capture import _run_lock
from novafabric.capture._jsonable import json_default, to_jsonable
from novafabric.capture._line_append import append_line
from novafabric.capture._locks import CaptureBusy, CaptureLock
from novafabric.capture._tool_scope import mark_nested
from novafabric.capture.log_level import validate_severity_fields
from novafabric.capture.run_settings import read_run_settings

if TYPE_CHECKING:
    from novafabric.capture._content_policy import RunContentPolicy
    from novafabric.capture.secrets import ResidualSecretError

_SEPARATORS = (",", ":")

_log = logging.getLogger(__name__)

#: Distinct omission reasons counted per writer; the reasons are fixed strings.
_MAX_OMISSION_REASONS = 16


def _dumps(record: dict) -> str:  # type: ignore[type-arg]
    """One JSONL line for *record*.

    A record of plain JSON values serialises byte-identically to before. A
    value the hooks took from the caller (an SDK pydantic object, a datetime)
    is converted by :func:`json_default` instead of raising ``TypeError``; a
    shape ``default`` cannot reach (a non-string dict key, a reference cycle)
    falls back to a full :func:`to_jsonable` copy.
    """
    try:
        return json.dumps(record, separators=_SEPARATORS, default=json_default)
    except (TypeError, ValueError, RecursionError):
        return json.dumps(to_jsonable(record), separators=_SEPARATORS)


#: Streams made at open; private (0600) while the capsule is unfinished.
_PRIVATE_STREAMS = ("model-calls.jsonl", "tool-calls.jsonl", "trace.jsonl", "assets.jsonl")


class CapsuleWriter:
    """Writes one capsule's files, and never follows a link while doing so.

    Under ``nova capture`` the workload writes into its own capsule, and with a
    container runner the capsule directory is bind-mounted into the container.
    So every write goes through :mod:`novafabric._capsule_fs`: an append opens
    the stream ``O_NOFOLLOW | O_NONBLOCK`` and refuses a link or a FIFO
    (``CapsuleEntryError``), and a whole-file write replaces the entry by an
    atomic rename, so a link, FIFO or hard link planted at the name is replaced,
    never written through. A writer added later inherits this by default.
    """

    def __init__(
        self,
        run_id: str,
        base_dir: Path,
        *,
        content_policy: RunContentPolicy | None = None,
        private: bool = True,
        masked: bool = False,
        no_maskers: bool = False,
    ) -> None:
        # Guard against an empty/blank run_id: ``base_dir / "" == base_dir`` would
        # write capsule files (model-calls.jsonl, tool-calls.jsonl, …) directly
        # into the capsule store root instead of an isolated ``<run_id>/`` subdir,
        # corrupting the store and breaking run-detail resolution.
        if not run_id or not run_id.strip() or "/" in run_id or run_id in {".", ".."}:
            raise ValueError(f"CapsuleWriter requires a valid run_id, got: {run_id!r}")
        self._run_id = run_id
        # Absolute from here on: hooks and recorders write after the program may have
        # changed directory.
        self._base_dir = absolute_path(base_dir)
        self._dir: Path | None = None
        self._root_identity: tuple[int, int] | None = None
        self._private_requested = private
        # Maskers apply: a capsule left unfinished is withheld, not only redacted.
        self._masked = masked
        # The caller resolved this run's maskers and there are none. ``masked=False``
        # alone does not say so: the SDK and the ingests never look.
        self._no_maskers = no_maskers and not masked
        self._private = False
        self._lock_fd: int | None = None
        self._lock = CaptureLock()
        # Set as an in-process capsule is finalised; a late callback writes nothing.
        self._appends_sealed = False
        self._sealed = False
        self._late_streams: set[str] = set()  # those a late record was reported for
        # Internal and experimental (capture/_content_policy.py): fixed for the life
        # of this writer. ``None`` is the legacy policy: records are written as the
        # hooks built them, and nothing below is imported or run.
        self._content_policy = (
            None if content_policy is None or content_policy.is_legacy else content_policy
        )
        self._omissions: dict[str, int] = {}
        self._omissions_lock = CaptureLock()
        # The capture variables this run keeps to (capture/run_settings.py).
        self.run_settings = read_run_settings()
        # The manifest gate's refusal of what was withheld from capsule.yaml
        # (capture/finalize.py): the capsule is then not sealed.
        self.manifest_refusal: ResidualSecretError | None = None
        # Set when capture-health.json was due and could not be written
        # (capture/finalize.py records it in capsule.yaml).
        self.health_unwritten: str | None = None

    @property
    def content_policy(self) -> RunContentPolicy:
        """This run's content policy (internal); the legacy policy unless one was given."""
        if self._content_policy is not None:
            return self._content_policy
        from novafabric.capture._content_policy import LEGACY_CONTENT_POLICY

        return LEGACY_CONTENT_POLICY

    def content_omission_counts(self) -> dict[str, int]:
        """Records whose content was omitted, by fixed reason (a copy).

        Internal accounting, logged at DEBUG; not part of ``capture-health.json``.
        """
        with self._omissions_lock:
            # Only a container is touched: a copy is taken even without the lock.
            return dict(self._omissions)

    def _project_model_call(self, record: dict) -> dict:  # type: ignore[type-arg]
        """*record* as this run's content policy allows it to be stored.

        Raises only ``ContentProjectionError`` (a fixed message), which the hook's
        fail-open guard counts as a dropped record.
        """
        from novafabric.capture._content_projection import apply_content_policy

        assert self._content_policy is not None
        projected, omitted = apply_content_policy(record, self._content_policy)
        self._count_omission(omitted, "model-call")
        return projected

    def _project_tool_call(self, record: dict) -> dict:  # type: ignore[type-arg]
        """The tool-record counterpart of :meth:`_project_model_call`."""
        from novafabric.capture._tool_content_projection import apply_tool_content_policy

        assert self._content_policy is not None
        projected, omitted = apply_tool_content_policy(record, self._content_policy)
        self._count_omission(omitted, "tool-call")
        return projected

    def _count_omission(self, omitted: str | None, kind: str) -> None:
        if omitted is None:
            return
        from novafabric.capture._content_projection import REASON_PROJECTION_FAILED

        with self._omissions_lock:
            first = omitted not in self._omissions
            if not first or len(self._omissions) < _MAX_OMISSION_REASONS:
                self._omissions[omitted] = self._omissions.get(omitted, 0) + 1
        # Internal accounting only: not written to capture-health.json.
        _log.debug(
            "capture: %s content and commitments omitted (%s)",
            kind,
            omitted,
            extra={"nova_event": "capture.content_omitted", "reason": omitted},
        )
        if first and omitted == REASON_PROJECTION_FAILED:
            # Once per run; the count above keeps the rest. No exception text.
            _log.warning(
                "capture: a %s record could not be projected; its content "
                "and commitments were omitted and the workload continues",
                kind,
                extra={"nova_event": "capture.content_projection_failed"},
            )

    def _seal_appends(self) -> None:
        """Take no more records; finalisation may still rewrite whole files."""
        with self._lock:
            self._appends_sealed = True

    def _note_late(self, stream: str) -> None:
        """Say, once per stream, that a record came too late for the finished capsule.

        The capsule cannot say it: its digests, and its seal if it has one, are made.
        """
        if stream in self._late_streams:
            return
        self._late_streams.add(stream)
        _log.warning(
            "capture: a record for %s arrived after run %s was finished; it is not in the "
            "capsule, and further ones are dropped without a message",
            stream,
            self._run_id,
            extra={"nova_event": "capture.record_dropped", "stream": stream, "reason": "late"},
        )

    def _seal_writes(self) -> None:
        """The capsule is finished: write nothing more through this writer."""
        with self._lock:
            self._appends_sealed = self._sealed = True

    def open(self) -> None:
        """Create the capsule directory and its streams.

        Raises:
            SealedCapsuleError: the directory is a sealed capsule, which takes no
                more records.
        """
        from novafabric.capsule._manifest_write import (  # noqa: PLC0415
            SealedCapsuleError,
            is_sealed,
            say_uncovered,
        )

        if is_sealed(self._base_dir / self._run_id):
            raise SealedCapsuleError(
                f"capsule {self._base_dir / self._run_id} is sealed; recording into it "
                "would break the seal. Nothing was written."
            )
        say_uncovered(self._base_dir)  # a new capsule under a sealed one adds to it
        self._dir = self._base_dir / self._run_id
        fresh = not self._dir.exists()
        self._dir.mkdir(parents=True, exist_ok=True)
        # Raw until finalize redacts it: only its owner may enter an unfinished capsule.
        # A directory that already existed (a runner made it, a container may use it as
        # another user) keeps its mode; so does a writer asked not to (``private=False``).
        self._private = bool(self._private_requested and fresh)
        if self._private:
            self._dir.chmod(0o700)  # mkdir's mode is filtered by the umask
        (self._dir / "inputs").mkdir(exist_ok=True)
        (self._dir / "outputs").mkdir(exist_ok=True)
        for stream in _PRIVATE_STREAMS:
            self._touch_stream(stream)
        # A lock beside the capsule for as long as this process, or a workload it hands
        # the descriptor to, is alive: ``nova doctor --recover`` leaves such a run alone.
        # ``private=False`` is also how a runner whose workload cannot hold it says so.
        self._lock_fd = _run_lock.take(
            self._base_dir, self._run_id, detached=not self._private_requested
        )
        if self._masked:
            _run_lock.mark_masked(self._base_dir, self._run_id)
        elif self._no_maskers and self._lock_fd is not None:
            _run_lock.record_no_maskers(self._lock_fd)
        st = os.lstat(self._dir)
        self._root_identity = (st.st_dev, st.st_ino)

    def _touch_stream(self, name: str) -> None:
        """Create the stream empty; at ``0o600`` while the capsule is private."""
        path = self.capsule_dir / name
        if not self._private:
            path.touch()
            return
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)  # the open() mode is filtered by the umask
        finally:
            os.close(fd)

    def record_identity(self, values: Mapping[str, str]) -> None:
        """Say in the run's lock which call this is (``_run_lock.IDENTITY_KEYS``). Never raises."""
        if self._lock_fd is not None:
            _run_lock.record_identity(self._lock_fd, values)

    @property
    def lock_fd(self) -> int | None:
        """The descriptor holding this run's lock; a runner may pass it to the workload."""
        return self._lock_fd

    def publish(self) -> None:
        """The capsule is finished and redacted: give it the modes it always had; drop the lock.

        Never raises: a failure leaves the capsule private, which is the safe side.
        """
        if self._private and self._dir is not None:
            umask = os.umask(0)
            os.umask(umask)
            try:
                for name in _PRIVATE_STREAMS:
                    target = self._dir / name
                    if target.is_file() and not target.is_symlink():
                        target.chmod(0o666 & ~umask)
                self._dir.chmod(0o777 & ~umask)
            except OSError:
                _log.warning("capture: could not widen the modes of a finished capsule")
            self._private = False
        self.release_lock()

    def release_lock(self, *, keep_file: bool = False) -> None:
        """Remove the run's lock file and let go of it. Idempotent.

        *keep_file* lets go of it and leaves the file, for a capsule that was not
        scanned: ``nova doctor --recover`` takes it then without ``--legacy``.
        """
        fd, self._lock_fd = self._lock_fd, None
        if self._masked and not keep_file:
            _run_lock.unmark_masked(self._base_dir, self._run_id)
        if fd is None:
            return
        if not keep_file:
            _run_lock.release(self._base_dir, self._run_id, fd)
            return
        try:
            os.close(fd)
        except OSError:
            _log.warning("capture: could not close the run lock of an unfinished capsule")

    def follow_renamed_store(self, named_base_dir: Path) -> Path:
        """The capsule directory, found again when the workload renamed its way there.

        A relative *named_base_dir* still reaches the store from this process after
        the working directory, or a parent of it, was renamed; the absolute path made
        from it does not. Only the directory :meth:`open` created is accepted.
        """
        if named_base_dir.is_absolute():
            return self.capsule_dir
        try:
            st = os.lstat(named_base_dir / self._run_id)
        except OSError:
            return self.capsule_dir
        if (st.st_dev, st.st_ino) == self._root_identity:
            self._base_dir = absolute_path(named_base_dir)
            self._dir = self._base_dir / self._run_id
        return self.capsule_dir

    @property
    def root_identity(self) -> tuple[int, int] | None:
        """``(st_dev, st_ino)`` of the capsule directory as :meth:`open` created it.

        Lets capture finalisation tell that the directory it is about to write
        into is still the one it created, not a link the workload put in its
        place.
        """
        return self._root_identity

    @property
    def capsule_dir(self) -> Path:
        if self._dir is None:
            raise RuntimeError("CapsuleWriter not opened; call open() first")
        return self._dir

    def _serialize(self, record: dict) -> str:  # type: ignore[type-arg]
        """The JSONL line stored for *record*; a subclass may rewrite it."""
        return _dumps(record)

    def _append(self, filename: str, record: dict) -> None:  # type: ignore[type-arg]
        line = self._serialize(record)
        with self._lock as held:
            if not held:
                raise CaptureBusy("the capsule was busy; the record was not written")
            late = self._appends_sealed
            if not late:
                self._write_line(filename, line)
        if late:
            self._note_late(filename)

    def _write_line(self, filename: str, line: str) -> None:
        """Append *line*; the caller holds the lock."""
        with open_capsule_file_for_write(
            self.capsule_dir, filename, mode="a", operation="the capsule writer"
        ) as f:
            # A failed write leaves no partial line (capture/_line_append.py).
            append_line(f, (line + "\n").encode("utf-8"))

    def append_model_call(self, record: dict) -> None:  # type: ignore[type-arg]
        # ADR-0127: reject an out-of-domain severity at write; absent fields
        # pass through untouched (absence is preserved, never back-filled).
        if self._appends_sealed:
            self._note_late("model-calls.jsonl")
            return  # before the media pass below, which writes files of its own
        validate_severity_fields(record)
        if self._content_policy is not None:
            # Before every step below: the media pass writes files of its own.
            record = self._project_model_call(record)
        # ADR-0306 D3: inside a record.tool boundary, mark the record as nested.
        mark_nested(record)
        # ADR-0125: rewrite inline base64 media in the messages to
        # content-addressed MediaPart references (bytes stored under outputs/
        # only when NOVAFABRIC_CAPTURE_MEDIA opts in). Records without inline
        # media are left byte-identical; never raises into the workload.
        try:
            from novafabric.capture.media import annotate_model_call_media

            annotate_model_call_media(record, self.capsule_dir, self.run_settings.media)
        except Exception:  # noqa: BLE001 — capture must never block the workload
            pass
        self._append("model-calls.jsonl", record)

    def append_tool_call(self, record: dict) -> None:  # type: ignore[type-arg]
        if self._content_policy is not None and self._appends_sealed:
            self._note_late("tool-calls.jsonl")
            return  # as for a model call: a finished capsule projects nothing
        validate_severity_fields(record)  # ADR-0127 write-time gate
        if self._content_policy is not None:
            record = self._project_tool_call(record)  # before every step below
        mark_nested(record)  # ADR-0306 D3: inside a record.tool boundary
        # ADR-0128: when the record declares arguments_schema_ref /
        # result_schema_ref, attach a record-only schema_validation verdict.
        # No-op when no schema is declared; never raises into the workload.
        try:
            from novafabric.capture.schema_validation import annotate_tool_call

            annotate_tool_call(record, self.capsule_dir)
        except Exception:  # noqa: BLE001 — capture must never block the workload
            pass
        self._append("tool-calls.jsonl", record)

    def append_jsonl(
        self, filename: str, record: dict, *, content: Collection[str] = ()  # type: ignore[type-arg]
    ) -> None:
        """Append *record* to a capsule-root JSONL stream of the caller's own.

        For a vendor stream an adapter points at from manifest ``extensions``
        (e.g. ``bedrock-traces.jsonl``); the standard streams have their own
        methods. Opened like every capsule write: no link, no special file.

        *content* names the fields that hold content: a run with a content policy
        stores them only as that policy allows.
        """
        if content and not self.content_policy.is_legacy:
            if self._appends_sealed:
                self._note_late(filename)
                return  # as for a model call: a finished capsule projects nothing
            from novafabric.capture._content_projection import apply_stream_content_policy

            record, omitted = apply_stream_content_policy(record, content, self.content_policy)
            self._count_omission(omitted, "adapter-stream")
        self._append(filename, record)

    def append_trace_span(self, record: dict) -> None:  # type: ignore[type-arg]
        self._append("trace.jsonl", record)

    def write_text(self, filename: str, content: str) -> None:
        """Replace capsule file *filename* (capsule-relative) with UTF-8 *content*."""
        self.write_bytes(filename, content.encode("utf-8"))

    def write_bytes(self, filename: str, content: bytes) -> None:
        """Replace capsule file *filename* (capsule-relative) with *content*.

        An atomic rename that never follows a link planted at *filename* or in
        a parent directory (see the class docstring).
        """
        with self._lock as held:
            if not held:
                raise CaptureBusy("the capsule was busy; the file was not written")
            if self._sealed:
                return
            replace_capsule_file(
                self.capsule_dir, filename, content, operation="the capsule writer"
            )

    def append_tool_permission_event(self, event_dict: dict) -> None:  # type: ignore[type-arg]
        """Append a ToolPermissionEvent to the DSSE signing scope.

        cap-004: ToolPermissionEvent entities are included in the DSSE signing
        scope so that post-hoc tampering of a permission decision is detectable.
        They are written to tool-permission-events.jsonl in the capsule directory.
        """
        self._append("tool-permission-events.jsonl", event_dict)
