---
section: Changed
---

- **Writing many capsules in one process is faster.** The installed-package list of an
  environment lock is now read once and reused until a `sys.path` directory changes, instead of
  once per capsule. On the OTLP split-trace benchmark (one capsule per trace, sealed, c7i.8xlarge,
  n=30, one run) a 32-trace request went from 11.3 s to 8.9 s (12.0 s to 9.9 s with a local
  timestamp authority). `nova capture`, which writes one capsule per process, is unchanged.
