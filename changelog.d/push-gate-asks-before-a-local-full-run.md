---
section: Changed
---

- **The push gate no longer starts a long run on the maintainer's machine unasked.** A push that needs the full
  suite and has no recorded full pass for its files now stops and says how to get one (the CI-parity
  run on the exact commit records it); setting `NOVA_GATE_LAPTOP_FULL=1` runs the suite locally instead.
  Recorded passes now say where they came from.
