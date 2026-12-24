---
section: Changed
---

- **Behaviour change: `nova replay` no longer sends a model request it has no recorded answer
  for.** A default (`mocked`) replay, also with `--require-faithful`, `--refuse-undeclared` or
  `--allow-request-changes`, and an `intervention` replay now refuse it before it leaves the
  process and fail with the divergence `unrecorded_model_call`; before, the request was sent,
  and one to a base URL replay did not know could end `status: success`, exit 0. This covers a
  `POST` through `httpx`, `aiohttp`, `urllib3` or `requests` to a path ending
  `/chat/completions`, `/completions`, `/responses`, `/embeddings`, `/messages`,
  `:generateContent`, `:streamGenerateContent`, `/api/chat`, `/api/generate`, `/v2/chat`, or a
  Bedrock runtime `/model/<modelId>/converse` or `invoke` route (streamed ones included), on any
  host (loopback and `HTTP_PROXY` included), or to a host of a recorded model call. A bare
  JSON-RPC 2.0 message on `/messages`, or to such a host on a path outside this list (an MCP SSE
  handshake), is not a model request and is left alone. **To send such calls as before, add
  `--permissive`** (now also accepted with `--mode intervention`): each one is printed and
  counted. With `--hermetic` on the Landlock backend nothing can be sent, so it is reported as
  blocked and counted in the new `replay_contract.model_calls_blocked`, not as live; the
  bubblewrap backend keeps it counted live. A `POST` to one of those paths that runs no model,
  including into a test transport, is refused too. A hooked library that could not be imported
  when replay started is now refused when the workload imports it (`unhooked_library`).

  **`nova diagnose` confirms less.** It reports an intervention as inconclusive when a model call
  was refused or sent live, or when there were more model calls than were recorded (which used to
  get an empty reply). An intervention on a call recorded as failed (an HTTP 400, say) that
  leaves replay nothing to serve now says so: `substitution_delivered_to_workload` is `false` with a
  `substitution_note`, the reason names it, and the count includes the recorded call instead of
  reading "capsule recorded 0". It is also inconclusive, never confirmed, when the re-run opened a live
  network connection (loopback included) or started a child process whose network activity was
  not observed; before, a tool that reached a live service could read as confirmed. Connections
  native code opens itself (`grpcio`, `uvloop`), Unix sockets and DNS lookups are still not
  detected.

  **A live call can still happen** through other paths on hosts with no recorded call (for example
  Ollama `/api/embed`, Bedrock `/async-invoke`, Cohere `/v1/chat`), `GET` requests, WebSockets,
  `urllib.request`, `http.client`, `pycurl`, `grpcio`, `aiohttp` redirects and client middleware
  that rewrites the URL, a hooked library re-imported or reloaded mid-run, non-Python programs,
  children without the replay environment and `python -S` / `-I`; in-process stand-ins are not seen
  either ([replay modes](docs/architecture/replay-modes.md#the-mocked-replay-contract-adr-0300-adr-0304)).
