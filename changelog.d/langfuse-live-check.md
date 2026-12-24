---
section: Added
---

- **A script to check the OTLP trace export on a real Langfuse v4 (experimental).**
  `integrations/langfuse/live/check.py` starts a pinned, self-hosted Langfuse 4.104.0 on a throwaway
  machine, exports synthetic runs, reads them back through Langfuse's public API and prints `PASS` or
  `FAIL` per check, including an export while Langfuse is down and a lost answer. 16
  checks passed on one Linux machine on 2026-12-24; a 17th, for exported scores, has not run yet
  ([how to run it](integrations/langfuse/README.md)).
