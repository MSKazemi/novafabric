"""Avro serialization for Evidence Fabric events using fastavro.

Provides schema-based serialization and deserialization of evidence events.
The schema is loaded from ``schemas/evidence_event.avsc`` at the same package
level.

cap-001 / cap-002 / ADR-0066 (Evidence Fabric v1.0)
"""

from __future__ import annotations

import json
import logging
from io import BytesIO
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Schema file location relative to this module.
_SCHEMA_PATH = Path(__file__).parent / "schemas" / "evidence_event.avsc"

try:
    from fastavro import parse_schema, reader, writer
    from fastavro.read import SchemaResolutionError

    _FASTAVRO_AVAILABLE = True
except ImportError:  # pragma: no cover
    _FASTAVRO_AVAILABLE = False


def _require_fastavro() -> None:
    if not _FASTAVRO_AVAILABLE:
        raise ImportError(
            "fastavro is required for Avro serialization. "
            "Install it with: pip install novafabric[avro]"
        )


class AvroSerializer:
    """Avro serializer/deserializer for EvidenceEvent records.

    Uses ``fastavro`` for schema-based binary encoding.  The schema is read
    from ``schemas/evidence_event.avsc`` (same package directory).

    Decoding resolves the writer schema embedded in the data against the
    EvidenceEvent schema: fields a newer writer added are dropped, and data
    that does not resolve to an EvidenceEvent (another record, a missing field
    without a default, an unknown ``event_type``) raises ``ValueError``.

    Raises:
        ImportError: if ``fastavro`` is not installed (gate on first use).
    """

    def __init__(self) -> None:
        _require_fastavro()
        schema_text = _SCHEMA_PATH.read_text()
        self._schema_json: dict[str, Any] = json.loads(schema_text)
        self._schema = parse_schema(self._schema_json)

    def _read_records(self, data: bytes) -> list[Any]:
        """Decode an Avro container, resolved against the EvidenceEvent schema.

        Without a reader schema fastavro decodes with whatever writer schema the
        container embeds, so a container of any other record came back as if it
        were an EvidenceEvent.
        """
        try:
            return list(reader(BytesIO(data), reader_schema=self._schema_json))
        except SchemaResolutionError as exc:
            raise ValueError(f"Avro data is not an EvidenceEvent record: {exc}") from exc

    # ------------------------------------------------------------------
    # Single-record API
    # ------------------------------------------------------------------

    def serialize(self, event: dict[str, Any]) -> bytes:
        """Serialize a single event dict to Avro binary.

        Args:
            event: Dict with keys matching the EvidenceEvent schema fields.

        Returns:
            Avro-encoded bytes: an Avro object container file (header with the
            schema, then one data block) holding exactly one record.  This is
            not Avro "single-object encoding".
        """
        buf = BytesIO()
        writer(buf, self._schema, [event])
        return buf.getvalue()

    def deserialize(self, data: bytes) -> dict[str, Any]:
        """Deserialize Avro binary to a single event dict.

        Args:
            data: Avro-encoded bytes produced by :meth:`serialize`.

        Returns:
            The decoded event dict.

        Raises:
            ValueError: if the data does not resolve to the EvidenceEvent
                schema, or decodes to zero or multiple records.
        """
        records = self._read_records(data)
        if len(records) != 1:
            raise ValueError(
                f"Expected exactly 1 Avro record, got {len(records)}"
            )
        record = records[0]
        if not isinstance(record, dict):
            raise ValueError(f"Expected Avro record mapping, got {type(record).__name__}")
        return dict(record)

    # ------------------------------------------------------------------
    # Batch API
    # ------------------------------------------------------------------

    def serialize_batch(self, events: list[dict[str, Any]]) -> bytes:
        """Serialize a list of event dicts to a single Avro binary blob.

        Args:
            events: List of event dicts, each matching the EvidenceEvent schema.

        Returns:
            Avro-encoded bytes for all records (Avro container format).
        """
        buf = BytesIO()
        writer(buf, self._schema, events)
        return buf.getvalue()

    def deserialize_batch(self, data: bytes) -> list[dict[str, Any]]:
        """Deserialize Avro binary blob to a list of event dicts.

        Args:
            data: Avro-encoded bytes produced by :meth:`serialize_batch`.

        Returns:
            List of decoded event dicts, in the same order they were written.

        Raises:
            ValueError: if the data does not resolve to the EvidenceEvent schema.
        """
        out: list[dict[str, Any]] = []
        for record in self._read_records(data):
            if not isinstance(record, dict):
                raise ValueError(
                    f"Expected Avro record mapping, got {type(record).__name__}"
                )
            out.append(dict(record))
        return out
