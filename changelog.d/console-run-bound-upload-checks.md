---
section: Added
---

- **Four checks of a file you hold against one run can be run on the server (experimental).** With
  `nova serve --experimental --console-read`, an uploaded document and a `run_id` are checked by the same code as
  `nova assure-baseline verify`, `eval suite-chain verify`, `safety-case verify` and `evidence runai verify` (the
  run id is optional for the last). The routes are `POST /api/console/read/<name>`; the run is found by the
  server's run resolver, read within size and time limits and not changed. See
  [the API reference](docs/api-reference.md#checks-on-uploaded-files-experimental). The dashboard has no form for
  them yet. The safety case check answers **413** for a case with an id over 256 characters or a path over
  1024 characters.
- **`nova safety-case verify` and `nova evidence runai verify` take `--json`.**
- **`nova safety-case verify` hashes each artifact once**, also when several nodes of a case name it.
- **`nova safety-case verify` no longer accepts a replay claim on a file that is no attestation.** A claim stored
  SUPPORTED whose attestation file cannot be read as one is reported as stale (exit `7`), and so is a replay claim
  of a capsule whose `capsule.yaml` is absent or blank.
- **`nova safety-case verify` says how many artifacts it did not check.** Evidence that is not in the capsule was
  never re-hashed; the verdict now counts it instead of saying the artifacts verified. A failure message quotes at
  most the first 256 characters of an id or a path.
