---
section: Changed
---

- **The Python OTLP import is bounded like the HTTP route (experimental).** `ingest_otlp_protobuf` and
  `ingest_otlp_protobuf_by_trace` refuse more than 16 MiB before decoding it; pass `max_bytes=` to accept
  a larger export. To read an export file under the same bound, use `read_otlp_export`. See the
  [user guide](docs/user-guide.md).
