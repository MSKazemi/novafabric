---
section: Security
---

- **A mocked server replay reads only what its program needs.** The replayed command no longer sees the server host's file system: only the server's own Python installation, system programs and libraries, and the job's two directories. The capsule store and the server's state, configuration and key files are not visible. A server whose store, state or working directory lies inside one of those installation directories now refuses the replay (`check: readable-path`), and a recorded command that needs programs, libraries or data from elsewhere must be replayed with `nova replay`. Its standard input is empty. `nova replay --hermetic` is unchanged and can read what your user can.
