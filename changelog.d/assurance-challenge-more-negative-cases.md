---
section: Added
---

- **The [assurance challenge kit](tests/assurance_challenge/README.md) has six more negative cases:** reordered
  records, a corrupt and a foreign timestamp token, a log entry for another payload, another run's capsule and
  replaced lineage. Its independent verifier had accepted four of them and now rejects all six. This changes the
  kit, not `nova verify` or `nova assure`.
