---
section: Changed
---

- **Importing `grpc` or `uvloop` is no longer a coverage gap; using it is** (experimental).
  `google.api_core`, the A2A client and the OTLP gRPC exporter import `grpc` even when nothing
  is sent through it, and such a replay read `partial`, so `--require-faithful` exited `4`. The gap
  is now named when the process opens a `grpc` channel, or asks a `uvloop` loop for a connection, a
  name lookup or a child process. When that cannot be watched, loading is still the gap, as for the
  other native transports.
