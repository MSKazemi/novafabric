---
section: Changed
---

- **Building the Go collector now needs Go 1.27.0 or newer.** `nats-server` 2.15.4, which the
  collector's tests embed, requires it, so `go.mod` declares `go 1.27.0` and CI builds with 1.27.5.
  Upgrade the Go toolchain before building the collector from source.
- **Dependency updates:** `botocore` 1.45.7, `signxml` 5.5.2 and `langgraph-checkpoint` 4.4.2 in the
  Python lock, and `github/codeql-action` 4.39.7 in the Scorecard workflow.
