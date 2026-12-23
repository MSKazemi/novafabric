---
section: Security
---

- **Text that a capsule keeps only part of is redacted before it is cut.** A retrieved document
  (`record.wrap_retriever`, at `forensic` or `air_gapped`) and the run error message of a Google ADK
  or OpenAI Agents run were shortened first and scanned later, so a secret lying across the limit
  could be stored in part or almost whole. Capsules written by earlier releases are not changed:
  check them if those texts can hold credentials.
