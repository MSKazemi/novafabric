---
section: Fixed
---
- **Off Linux a mocked replay no longer reads `faithful` (experimental).** Only on Linux can replay
  examine the loaded libraries for compiled code that could have connected. On other systems, macOS
  among them, `network_observation_coverage` is now always `partial` and `--require-faithful` exits 4.
  On Linux the libraries are also looked at again before `os._exit`. See
  [compiled libraries in no list](docs/architecture/replay-modes.md#unlisted-compiled-libraries).
