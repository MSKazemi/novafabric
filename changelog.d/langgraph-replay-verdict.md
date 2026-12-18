---
section: Added
---

- **Tests and documentation for the fidelity verdict of a replayed LangGraph agent** (experimental).
  No behaviour change. A LangGraph agent captured with `nova capture` can read `faithful`; a capsule
  written by the LangGraph `wrap()` adapter is never `faithful` (`not_compared` when nothing differs).
  A served tool body does not run, and what capture cannot observe it doing (directory creation and
  removal, writes by native code such as `ctypes`, requests it sent) is not compared. Details:
  [replay modes](docs/architecture/replay-modes.md).
