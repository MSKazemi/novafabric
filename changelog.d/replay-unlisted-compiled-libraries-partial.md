---
section: Fixed
---

- **A mocked replay no longer reads `faithful` when compiled code in no list could have connected
  (experimental, Linux).** Replay knew only a closed list of native transports, so a request sent by
  any other compiled client left the process with `network_observation_coverage: complete`. Now an
  observed process that loads a compiled library that can open connections (`pyarrow`, `duckdb`,
  `psycopg`, `awscrt`, a library opened with `ctypes`) makes the coverage `partial`: the verdict is
  `not_compared`, its reason names the library, and `--require-faithful` exits 4. **This is also so
  when the library never connected**, because replay cannot tell. The result's fields are unchanged.
  On other systems only the listed transports are recognised. See
  [compiled libraries in no list](docs/architecture/replay-modes.md#unlisted-compiled-libraries).
