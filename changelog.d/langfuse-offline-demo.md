---
section: Added
---

- **Experimental: an offline Langfuse demo that runs from an installed package.**
  [`examples/langfuse-demo/`](examples/langfuse-demo/README.md) captures a run that works and one that
  fails, checks and seals both, exports them through an outage, a lost answer and a wrong key, refuses
  an altered capsule, and reads back a prompt link and a score file. It prints `PASS` or `FAIL` per check
  and needs no Langfuse, key or network. Its receiver is a stand-in, not Langfuse; the page says what
  that leaves open. `integrations/langfuse/live/demo_from_wheel.py` runs it from a built wheel.
