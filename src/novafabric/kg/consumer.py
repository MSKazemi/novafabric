"""CapsuleEventConsumer — async event source for KGIngestionPipeline.

Supports two event sources:
  1. local-dir  — walks a capsule directory tree, opens each capsule
                  (zip or plain directory), yields events from
                  model-calls.jsonl and tool-calls.jsonl.
  2. nats       — pulls events from a NATS JetStream subject.
                  Gracefully degrades if nats-py is not installed.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import logging
import os
import zipfile
from pathlib import Path
from typing import IO, Any, AsyncIterator, Callable, Iterator

from novafabric._capsule_fs import (
    CapsuleEntryError,
    is_capsule_regular_file,
    open_capsule_file,
    read_capsule_text_or_none,
)
from novafabric._decode_error import without_document
from novafabric._dsn import redact_url_credentials
from novafabric._lines import MAX_JSONL_LINE_BYTES, iter_bounded_lines, split_lines
from novafabric._paths import evidence_dir
from novafabric._safe_path import in_store_tombstones
from novafabric._staging import EXPORT_STAGING
from novafabric.capture.record_roles import (
    as_counted,
    classify_model_calls,
    non_counting_model_call_ids,
    role_projection,
)
from novafabric.evidence.bundle_verify import MEMBER_READ_ERRORS, open_member
from novafabric.evidence_fabric._nats_names import connect_for_command
from novafabric.kg.capsule_ingest import (
    FALLBACK_EVENT_FILE,
    PREFERRED_EVENT_FILES,
    capsule_event_files,
)

logger = logging.getLogger(__name__)

#: How long JetStream waits before it redelivers a batch that was not stored.
NAK_DELAY_S = 30.0

#: Lines of one event file in a capsule ZIP that are read however small the ZIP is. Past
#: that, one line for every :data:`ZIP_BYTES_PER_LINE` bytes of the ZIP: the reader keeps
#: something for each record, and repeated lines compress to almost nothing. Real records
#: differ in their ids and times, so each takes more room than that.
MIN_ZIP_MEMBER_LINES = 100_000
ZIP_BYTES_PER_LINE = 8

#: Unpacked bytes of the event files of one capsule ZIP, counted together. The line limits
#: do not bound this: a line may be 16 MiB, and one over that is still unpacked to skip it.
MAX_ZIP_EVENT_BYTES = 1024 * 1024 * 1024


def _stored(flush: Callable[[], bool]) -> bool:
    """Run the caller's *flush*; an exception means the batch was not stored."""
    try:
        return flush()
    except Exception as exc:  # noqa: BLE001
        logger.error("CapsuleEventConsumer: storing a NATS batch failed: %s", exc)
        return False

# Files within a capsule that carry KG-relevant events


def _walk_no_follow(base: Path) -> list[Path]:
    """Every real directory and ``*.zip`` file under *base* (not *base* itself), sorted.

    ``os.walk(followlinks=False)`` never descends into a linked directory, and a
    link entry is never returned, so the walk cannot leave *base*. An evidence folder may
    lie in the store: the copies its running exports stage are not capsules of it.
    """
    out: list[Path] = []
    staging = os.path.realpath(evidence_dir() / EXPORT_STAGING)
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        here = Path(dirpath)
        dirnames[:] = [
            d
            for d in dirnames
            if not in_store_tombstones((here / d).relative_to(base))
            and not (d == EXPORT_STAGING and os.path.realpath(here / d) == staging)
        ]
        for name in dirnames:
            if not (here / name).is_symlink():
                out.append(here / name)
        for name in filenames:
            if name.endswith(".zip"):
                out.append(here / name)
    return sorted(out)


def _member_lines(fh: IO[bytes], too_long_in: str | None = None) -> Iterator[str]:
    """The non-blank lines of a zip member, without those over the record limit.

    Both reads of a member must leave out the same lines, or the ADR-0305 roles
    would not line up with them; *too_long_in* names the member in the warning of
    the read that warns.
    """
    for line_no, line in iter_bounded_lines(fh, MAX_JSONL_LINE_BYTES):
        if line is None:
            if too_long_in is not None:
                logger.warning(
                    "CapsuleEventConsumer: line %d of %s is longer than %d bytes; skipped",
                    line_no,
                    too_long_in,
                    MAX_JSONL_LINE_BYTES,
                )
            continue
        text = line.decode("utf-8", errors="replace").strip()
        if text:
            yield text


def _has_more_lines(zf: zipfile.ZipFile, member: str, most: int) -> bool:
    """Whether *member* holds more than *most* lines, blank ones included."""
    with open_member(zf, member) as fh:
        lines = iter_bounded_lines(fh, MAX_JSONL_LINE_BYTES)
        return next(itertools.islice(lines, most, None), None) is not None


def _role_input(line: str) -> Any:
    """What the ADR-0305 classifier reads of *line*, at a fixed size per record."""
    try:
        record = json.loads(line)
    except (ValueError, RecursionError):
        return ""
    return role_projection(record) if isinstance(record, dict) else ""


class NatsIngestError(RuntimeError):
    """The NATS drain stopped on a broker failure, not at the end of the subject."""


class CapsuleEventConsumer:
    """Async iterator that yields event dicts from one or more capsule sources."""

    def __init__(self) -> None:
        #: NATS messages that held no event (not JSON, or JSON that is not an object).
        self.unusable_messages = 0

    # ------------------------------------------------------------------
    # Local-dir source
    # ------------------------------------------------------------------

    async def iter_from_directory(
        self, capsule_dir: Path
    ) -> AsyncIterator[dict[str, Any]]:
        """Walk *capsule_dir* recursively and yield events.

        Each capsule may be:
          - A plain directory containing ``model-calls.jsonl`` / ``tool-calls.jsonl``
          - A ``.zip`` file (novafabric capsule archive) containing those files

        Events from every recognised event file are yielded in file order.
        Malformed JSON lines are logged at DEBUG and skipped.
        """
        capsule_dir = Path(capsule_dir)
        if not capsule_dir.is_dir():
            logger.warning("iter_from_directory: %s is not a directory", capsule_dir)
            return

        # Walk for both plain capsule dirs and zip archives. No link is followed:
        # os.walk does not descend into a linked directory, a linked directory
        # or zip is not a candidate, and every file is opened through
        # novafabric._capsule_fs (O_NOFOLLOW, regular files only).
        for path in _walk_no_follow(capsule_dir):
            if path.suffix == ".zip":
                if is_capsule_regular_file(path.parent, path.name):
                    async for event in self._iter_from_zip(path):
                        yield event
                continue
            # Both model-calls.jsonl and tool-calls.jsonl; events.jsonl only when
            # neither exists (the same selection as kg.capsule_ingest).
            for fname in capsule_event_files(path):
                if is_capsule_regular_file(path, fname):
                    async for event in self._iter_from_jsonl(path / fname):
                        yield event

    async def _iter_from_jsonl(self, jsonl_path: Path) -> AsyncIterator[dict[str, Any]]:
        """Yield event dicts from a single .jsonl file (never through a link)."""
        try:
            text = read_capsule_text_or_none(
                jsonl_path.parent, jsonl_path.name, operation="knowledge-graph ingest"
            )
        except OSError as exc:
            logger.warning("CapsuleEventConsumer: cannot read %s: %s", jsonl_path, exc)
            return
        if text is None:
            return
        # ADR-0305: transport records (incl. pre-ADR-0305 duplicates) are not calls.
        transport = (
            non_counting_model_call_ids(jsonl_path)
            if jsonl_path.name == "model-calls.jsonl" else set()
        )
        for line in split_lines(text):
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
                if isinstance(event, dict):
                    call_id = event.get("model_call_id")
                    if not (isinstance(call_id, str) and call_id in transport):
                        if jsonl_path.name == "model-calls.jsonl" and isinstance(call_id, str):
                            event = as_counted(event)
                        yield event
            except (ValueError, RecursionError) as exc:
                logger.debug("CapsuleEventConsumer: skipping bad JSON in %s: %s", jsonl_path, exc)

    async def _iter_from_zip(self, zip_path: Path) -> AsyncIterator[dict[str, Any]]:
        """Yield event dicts from a capsule zip archive."""
        try:
            with (
                open_capsule_file(
                    zip_path.parent, zip_path.name, operation="knowledge-graph ingest"
                ) as raw,
                zipfile.ZipFile(raw, "r") as zf,
            ):
                names = zf.namelist()
                most_lines = max(
                    MIN_ZIP_MEMBER_LINES,
                    os.fstat(raw.fileno()).st_size // ZIP_BYTES_PER_LINE,
                )

                def _match(fname: str) -> list[str]:
                    # Accept the file at any path depth within the zip
                    return [n for n in names if n.endswith("/" + fname) or n == fname]

                wanted = [f for f in PREFERRED_EVENT_FILES if _match(f)] or [
                    FALLBACK_EVENT_FILE
                ]
                # From the ZIP's index, before any member is opened, so a refused capsule
                # is not partly read. It is a true bound: no more than the size the index
                # declares is read from a member.
                unpacked = sum(zf.getinfo(m[0]).file_size for f in wanted if (m := _match(f)))
                if unpacked > MAX_ZIP_EVENT_BYTES:
                    logger.warning(
                        "CapsuleEventConsumer: the event files of %s unpack to %d bytes, "
                        "over the limit of %d; nothing of it is read",
                        zip_path,
                        unpacked,
                        MAX_ZIP_EVENT_BYTES,
                    )
                    return
                for fname in wanted:
                    matches = _match(fname)
                    if matches:
                        # Before anything is kept or yielded: all of the file or none.
                        if _has_more_lines(zf, matches[0], most_lines):
                            logger.warning(
                                "CapsuleEventConsumer: %s/%s holds more than %d lines; "
                                "not read",
                                zip_path,
                                matches[0],
                                most_lines,
                            )
                            continue
                        # ADR-0305, as for a directory: transport records are not calls.
                        counts: list[bool] | None = None
                        if fname == "model-calls.jsonl":
                            with open_member(zf, matches[0]) as fh:
                                slim = [_role_input(text) for text in _member_lines(fh)]
                            counts = [r.counts for r in classify_model_calls(slim)]
                        with open_member(zf, matches[0]) as fh:
                            lines = _member_lines(fh, f"{zip_path}/{matches[0]}")
                            for index, line_str in enumerate(lines):
                                if counts is not None and not counts[index]:
                                    continue
                                try:
                                    event = json.loads(line_str)
                                    if isinstance(event, dict):
                                        yield event if counts is None else as_counted(event)
                                except (ValueError, RecursionError) as exc:
                                    logger.debug(
                                        "CapsuleEventConsumer: bad JSON in %s/%s: %s",
                                        zip_path,
                                        matches[0],
                                        exc,
                                    )
        except zipfile.BadZipFile as exc:
            logger.warning("CapsuleEventConsumer: bad zip %s: %s", zip_path, exc)
        except CapsuleEntryError as exc:
            logger.warning("CapsuleEventConsumer: zip not followed %s: %s", zip_path, exc)
        except MEMBER_READ_ERRORS as exc:
            logger.warning("CapsuleEventConsumer: cannot read zip %s: %s", zip_path, exc)

    # ------------------------------------------------------------------
    # NATS JetStream source
    # ------------------------------------------------------------------

    async def iter_from_nats(
        self,
        nats_url: str,
        subject: str,
        *,
        batch_size: int = 100,
        timeout: float = 5.0,
        flush: Callable[[], bool] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Pull events from a NATS JetStream subject.

        Gracefully degrades when nats-py is not installed: logs a warning and
        returns immediately without yielding any events.

        A fetch timeout means the subject is drained. Any other failure to
        connect, subscribe, fetch or acknowledge raises :class:`NatsIngestError`.

        A message whose payload is not UTF-8 JSON is terminated (``term()``), not
        nak'd: it can never parse, and a nak asks JetStream to redeliver it at
        once, so the drain loop would fetch the same message forever and never
        reach the empty fetch that ends it. JSON that is not an object is acked without
        being yielded. Both are logged and counted in :attr:`unusable_messages`.

        Args:
            nats_url:   NATS server URL (e.g. ``nats://localhost:4222``).
            subject:    JetStream subject to subscribe to.
            batch_size: Number of messages to fetch per pull request.
            timeout:    Fetch timeout in seconds.
            flush:      Called after the events of each fetched batch have been
                yielded; the batch is acked only when it returns True. When it
                returns False or raises, the batch is nak'd with a delay of
                :data:`NAK_DELAY_S` and the drain stops. Without *flush* each
                message is acked as soon as the caller asks for the next one,
                so a caller that buffers events loses them if its store fails.
        """
        try:
            import nats  # noqa: F401, PLC0415
        except ImportError:
            logger.warning(
                "CapsuleEventConsumer.iter_from_nats: nats-py not installed. "
                "Install with: pip install nats-py"
            )
            return

        nc = None
        try:
            nc = await connect_for_command(nats_url, setting="--nats-url")
            js = nc.jetstream()
            # Push subscribe to pull consumer
            sub = await js.pull_subscribe(subject, durable="nova-kg-consumer")
            while True:
                try:
                    msgs = await sub.fetch(batch=batch_size, timeout=timeout)
                except (TimeoutError, asyncio.TimeoutError):
                    # No messages available — end of stream for now
                    break
                unacked = []
                for msg in msgs:
                    try:
                        event = json.loads(msg.data.decode("utf-8"))
                        if not isinstance(event, dict):
                            self.unusable_messages += 1
                            logger.warning(
                                "CapsuleEventConsumer: skipping a NATS message that is a "
                                "JSON %s, not an event object",
                                type(event).__name__,
                            )
                        else:
                            yield event
                        if flush is None:
                            await msg.ack()
                        else:
                            unacked.append(msg)
                    except (ValueError, RecursionError) as exc:
                        # Not nak(): an undecodable payload never decodes, and a
                        # nak'd message is redelivered at once — a drain that
                        # never ends. term() drops it from the consumer for good.
                        self.unusable_messages += 1
                        logger.warning(
                            "CapsuleEventConsumer: dropping undecodable NATS message: %s",
                            type(exc).__name__,
                        )
                        await msg.term()
                if flush is None:
                    continue
                if not _stored(flush):
                    for msg in unacked:
                        await msg.nak(delay=NAK_DELAY_S)
                    break  # leave the rest of the stream unconsumed
                for msg in unacked:
                    await msg.ack()
        except Exception as exc:
            # Raised, not only logged: a refused connection or a broken fetch used to
            # end the drain like an empty subject, and the caller reported success.
            detail = f"{type(exc).__name__}: {redact_url_credentials(str(exc))}"
            logger.error("CapsuleEventConsumer.iter_from_nats: %s", detail)
            raise NatsIngestError(detail) from without_document(exc)
        finally:
            if nc is not None:
                try:
                    await nc.drain()
                except Exception:
                    pass
