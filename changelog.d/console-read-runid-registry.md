---
section: Added
---

- **Fourteen more read operations for the console (experimental, with `nova serve --experimental --console-read`).**
  For one run by its id: `nova capture-ui show` and `verify`, `nova media list`, `nova provenance show`, `verify`
  and `watermark show`, `nova memory trace` and `nova aibom validate`. From the server's registry: `nova eval card
  show` and `verify`, `nova eval score config get` and `show`, `nova prompt list` and `nova insights`. They change
  nothing, take no path and are bounded in size; `eval card verify` never reads a key of the server. A `422` answer
  no longer repeats a PEM private key that was sent by mistake.
- **`--json` for `nova eval card verify`, `nova eval score config show` and `nova prompt list` (experimental).**
