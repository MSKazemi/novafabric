---
section: Fixed
---
- **Off Linux, compiled code in no list no longer passes as `faithful` (experimental).** Only on Linux
  can replay read what a loaded library imports. On other systems, macOS among them,
  `network_observation_coverage` is now `partial` when a replayed Python process loads a compiled module
  outside the standard library and a short list of known ones, or opens a library with `ctypes` or
  `cffi` by a path outside the system's library directories or from an installed package not on that
  list; `--require-faithful` then exits 4. A replay of a pure Python workload can still read `faithful`. On Linux the libraries are also looked at again before `os._exit`. See
  [compiled libraries in no list](docs/architecture/replay-modes.md#unlisted-compiled-libraries).
