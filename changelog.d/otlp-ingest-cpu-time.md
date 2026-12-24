---
section: Changed
---

- **Storing an OTLP trace takes about a third less CPU time, and showing one run about 40 % less** (experimental).
  Measured by direct call: 136 to 90 ms to write a trace of 5 spans, and 27 to 16 ms for
  `GET /api/runs/{run_id}`. The files written are the same, byte for byte: YAML is written by libyaml
  where it gives the same text, the last secret scan does not run the rules again over bytes the same
  scanner already found clean, and a YAML text read before is not parsed again (up to 16 MB of parsed
  texts are kept in memory). Every file is still read, and every changed byte still scanned. The
  [sizing guide](docs/ops/sizing-guide.md) now says that one `nova serve` process uses about one core.
