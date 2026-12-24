---
section: Fixed
---

- **A Langfuse token count too large for a number no longer makes a capsule record invalid JSON.**
  The OTLP import read a count such as `1e400` in a Langfuse observation as infinity and wrote the
  bare word `Infinity` to `model-calls.jsonl`, which strict JSON readers refuse. It now keeps the
  text the sender wrote and does not present it as a token count.
