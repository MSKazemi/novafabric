---
section: Fixed
---

- **The Capture tab says what `nova capture` records.** It no longer claims every model and tool
  call, full OpenTelemetry GenAI coverage, GPU details or a digest of stdout and stderr (both
  streams are stored), or that the parent/child tree is still planned. Its starter Dockerfile uses
  Python 3.12, which NovaFabric requires.
