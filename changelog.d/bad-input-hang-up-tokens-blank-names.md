---
section: Fixed
---
- `api-proxy` and `mcp-proxy` log one line, not a traceback, when a client closes its connection
  early. `lineage consume --nats-url nats://localhost:4222` connects without `NOVA_NATS_URL`, and an
  explicit `--nats-url` is no longer replaced by that variable when it equals the default. A server
  or dashboard token from the environment, or read for `serve --new-link --scope`, that no HTTP
  header can carry is refused; a stored dashboard token that is not UTF-8 is named. A role, API key
  or workspace membership requested over HTTP for a blank name is answered 422.
- `nova server start` refuses, naming the file, when the stored server token cannot be used. It
  used to start with a token that was on no disk, a different one in each worker process.
