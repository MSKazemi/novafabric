# RFC-0004 — Opt-in remote Streamable HTTP transport for the MCP evidence server

**Status:** Draft
**Blocked on:** tenant-partitioned capsule storage; nothing here is implemented before it exists.
**Authors:** @MSKazemi
**Reviewers:** @MSKazemi (maintainer)
**Sponsor:** @MSKazemi (project lead)
**Comment window:** not started
**Related:** issue [#246](https://github.com/MSKazemi/novafabric/issues/246) (this RFC), issue
[#244](https://github.com/MSKazemi/novafabric/issues/244) (stdio evidence server), issue
[#245](https://github.com/MSKazemi/novafabric/issues/245) (stdio conformance gate), ADR-0178,
ADR-0179, ADR-0184, ADR-0193, ADR-0241, ADR-0294

## Summary

Let a remote MCP client reach the read-only evidence server over Streamable HTTP, by mounting one
endpoint, `POST /mcp`, inside `nova serve`. It is off by default, needs an ADR-0193 API key that
resolves to exactly one tenant, and serves that tenant only its own partition of the capsule store.
It authenticates through the same code `nova serve` already uses, with no second token store. The
stdio server (`nova mcp serve`) stays the default and is unchanged. **Nothing in this RFC is
implemented.** Every part of the design below is **future design**. It cannot become **planned**
until the capsule store is partitioned by tenant, which issue #246 already lists as a dependency.

## Motivation

- Issue #246 asks for a way for remote teams to inspect evidence through MCP "without converting
  NovaFabric into an unprotected public execution endpoint", and asks for this RFC and a threat
  model before any transport code.
- The stdio evidence server (works today, **experimental**, see
  [the stdio guide](../integrations/mcp-evidence-server.md)) only reaches capsules on the machine
  that runs the MCP client. A team whose capsules live on a shared server has no supported MCP path
  to them.
- `nova serve` already has the pieces a network surface needs: API keys with hash-only storage,
  expiry, rotation and revocation (ADR-0193), refusal of de-provisioned owners (ADR-0139), an
  in-process rate limiter (ADR-0179), first-party TLS (ADR-0241), and a refusal to expose
  anonymous access on a non-loopback bind (ADR-0184). A separate listener would have to rebuild
  each of them, and would drift from them.
- The SEP-1649 Server Card that `nova serve` publishes can already name a `streamable-http`
  endpoint when the operator passes a base URL, but `nova serve` has no `/mcp` route today. This
  RFC decides what such a route may do before one exists.

## Detailed design

All of this section is **future design**.

### R1. Off by default; stdio stays the default

- A new `server.mcp_http` configuration block, `enabled: false` by default, with the usual
  `NOVAFABRIC_SERVER_MCP_HTTP_*` environment overrides. No new CLI command and no new `nova serve`
  flag.
- When it is off, `/mcp` does not exist (404), exactly as today.
- `nova mcp serve` (stdio) is not changed, keeps no network listener, and stays the documented
  first choice for a single machine.

### R2. Loopback first; TLS before any other bind

- The endpoint listens wherever `nova serve` listens. `nova serve` binds `127.0.0.1` by default.
- If `server.mcp_http.enabled` is true and the bind host is not loopback, the server refuses to
  start unless either `server.tls.enabled` is true, or the operator sets
  `server.mcp_http.tls_terminated_by_proxy: true` **and** a non-empty `allowed_hosts` list.
- `server.mcp_http.enabled` together with `insecure_no_auth` refuses to start, on any bind. There is
  no anonymous MCP access, not even on loopback.

### R3. One key, one tenant, one partition

- A request to `/mcp` must authenticate with an ADR-0193 API key (`nvfk_…`) that resolves to
  exactly one tenant of the tenant-partitioned capsule store. How a key resolves to a tenant is
  defined by that storage work, not here. This RFC requires only that the resolution survives an
  ADR-0193 key rotation, and that it is enforced on `/mcp` whatever
  `server.api_keys.enforce_workspace_binding` says.
- A key that resolves to no tenant, or to more than one, is refused with `403`. There is no default
  or catch-all tenant.
- The tools read only the caller's tenant partition. `/mcp` never reads a capsule directory that is
  not partitioned by tenant, including the one the REST API serves today (see
  `check_multi_org_shared_store` in `src/novafabric/server/config.py`).
- The server refuses to start with `/mcp` enabled while the capsule store is not partitioned by
  tenant.
- This design does not make an ADR-0178 workspace a security boundary, and does not amend
  ADR-0178.

### R4. One authentication path: the one `nova serve` already has

- `/mcp` calls the same request authentication that the REST API uses (`verify_token` in
  `src/novafabric/server/auth.py`). It adds no token store, no token format and no verifier of its
  own.
- On `/mcp` only the API-key credential class is accepted. The local admin token, offline
  service-account tokens and OIDC tokens are refused with `401`. To tell them apart,
  `AuthContext` gains one optional, additive field naming the credential class.
- The key must hold the `reader` or `auditor` role. A key that holds `admin`, with or without other
  roles, is refused with `403`.
- A key with no expiry date is refused with `403`.
- Revocation, expiry, rotation overlap and owner de-provisioning are checked on every request,
  because the existing key verification already does so. A revoked key is refused from its next
  request on.
- The server never forwards a client's `Authorization` header, and no tool makes an outbound
  request.

### R5. Transport profile

- One path, `/mcp`. `POST` only. `GET` and `DELETE` get `405` with `Allow: POST`, which the MCP
  transport specification permits for a server with no event stream and no client-initiated session
  end. Every method is authenticated first, so nothing about the endpoint is answered anonymously
  except the refusal itself.
- Each request carries one JSON-RPC message, `Content-Type: application/json`, and one
  `Content-Length`. A request with `Transfer-Encoding`, two `Content-Length` headers, or a body
  shorter than declared is refused. JSON-RPC batches are refused, as on stdio.
- Each response is one `application/json` body (`202` with no body for an accepted notification).
  No server-sent event stream, no event IDs, no resumption.
- **Stateless:** the server issues no `Mcp-Session-Id` and keeps no per-client session. A header
  sent by a client is ignored and never echoed. Each `POST` is authenticated and authorised on its
  own.
- Protocol revisions: the handshake revisions the stdio server speaks (2025-11-25, 2025-06-18,
  2025-03-26). After `initialize`, the `MCP-Protocol-Version` request header selects the revision.
  When it is absent the server assumes 2025-03-26, and an unsupported value gets `400`, both as the
  MCP transport specification says. The handshake-free 2026-07-28 revision is refused over HTTP
  until its HTTP binding has conformance tests of its own (future design).
- `notifications/cancelled` cannot reach a request running on another connection. A running tool
  is not interrupted, as on stdio; its slot is freed at its end or at the call time limit.

### R6. Bounds

| Bound | Default | Hard ceiling | When exceeded |
|---|---|---|---|
| Request body | 64 KiB | 1 MiB (the stdio message limit) | `413` before the body is read |
| Tool result | 512 KiB (the stdio limit) | same | tool error `response_too_large`, never truncated |
| Tool call time | 60 s (the stdio default) | 3600 s | tool error `timeout`; late result discarded |
| Whole request | call time + 2 × read timeout | — | connection closed |
| Tool calls per tenant | 1 at a time | — | waits up to `queue_wait_seconds`, then `503 busy` with `Retry-After` |
| Requests in flight on `/mcp` | 8 | — | `503 busy` with `Retry-After` |
| Request rate per key | 5/s, burst 20 | — | `429` with `Retry-After` |
| `verify_capsule` calls per key | 1 per 10 s, burst 3 | — | `429` with `Retry-After` |
| Failed authentications per client address | 5/s, burst 20 | — | `429` with `Retry-After` |

`verify_capsule` reads and hashes every evidence file of a capsule, so it has its own, lower limit
on top of the per-key rate; it needs no role beyond the one every tool needs. The rate limits on
`/mcp` apply whenever `/mcp` is enabled, even when `server.rate_limits.enabled` is false, and reuse
the ADR-0179 token buckets. One tenant's slow call can delay only that tenant.

### R7. Host and Origin

- `Host` must be in `server.mcp_http.allowed_hosts`. When that list is empty, which is allowed on a
  loopback bind only, the accepted values are the loopback names at the bound port.
- `Origin` is validated on every request that sends it: it is refused unless the value is in
  `server.mcp_http.allowed_origins`, which is empty by default. A request with no `Origin` (the
  normal case for an MCP client that is not a browser) is accepted.
- `/mcp` sends no CORS headers and answers no preflight.

### R8. What a remote client can read

- The remote tool set is an explicit allowlist, separate from the stdio server's:
  `list_capsules`, `get_capsule_summary`, `diff_capsules`, `get_capsule_lineage`,
  `verify_capsule`. A tool added to the stdio server is **not** served over HTTP until a change to
  this allowlist names it, and a name that is not on the list is refused (fail closed).
- No remote tool takes a filesystem path, glob, URL or command. A client names a capsule by a single
  name, and the tools read only capsules in the caller's tenant partition, with the stdio server's
  existing path rules (no `..`, no absolute path, no symbolic link).
- No remote tool reads server configuration, keys, tokens, the registry database, the audit log,
  environment variables, or any file outside a capsule. No remote tool writes, runs a subprocess or
  opens a network connection.
- Results keep every stdio privacy rule: allowlisted manifest fields only, secret redaction, scope
  paths replaced by `<scope N>`, no prompt, response, tool-argument or tool-result content.

### R9. Audit

- Every refusal and every tool call on `/mcp` is written to the house audit log (the hash-chained
  log ADR-0193 already writes key events to). Other allowed requests (`initialize`, `ping`,
  `tools/list`, notifications) get a structured log line with the same fields.
- Fields: time, key id (the public part of the key), owner, tenant, JSON-RPC method (or `other`),
  tool name (or `other`), decision, refusal reason, HTTP status, duration.
- Never in a record: the key secret, the `Authorization` header, tool arguments, capsule names,
  results, or the text of an error.
- If an audit record cannot be written, the request is refused with `500` and no tool result is
  sent (fail closed).
- No access log line for `/mcp` carries a header or a request body.

### R10. Server Card

When `/mcp` is enabled and the operator gives a base URL, the SEP-1649 card lists the evidence
endpoint as `streamable-http` with `auth.type: bearer`. When `/mcp` is off, the card does not list
it, which keeps the card's current rule: never advertise an endpoint that does not exist.

### R11. Out of scope

Each of these is **future design**, and each needs its own decision before code:

- OAuth 2.1 access tokens on `/mcp` as the MCP authorization specification describes them: the
  token's audience bound to the MCP endpoint (RFC 8707 resource indicators) and protected-resource
  metadata (RFC 9728), so that a token issued for another API is never accepted here.
- Server-sent event responses, a `GET` stream, and resumable streams.
- The 2026-07-28 revision over HTTP.
- Mutual TLS client authentication on `/mcp` (ADR-0241 lists mTLS as a later slice).

## Drawbacks

- `nova serve` gains a second network-facing protocol surface, and every `/mcp` bug is a server
  bug.
- Nothing ships until the capsule store is partitioned by tenant, so remote teams keep only the
  stdio-over-SSH option below in the meantime.
- An API key is a static bearer secret. One copied out of a client configuration gives read access
  to that tenant's evidence until it is revoked or expires; the expiry requirement bounds how long.
- The MCP authorization specification makes authorization optional but says an HTTP transport
  that supports it should follow its OAuth flow. A static API key does not, so a client that can
  only discover credentials through that flow cannot connect until R11's OAuth work exists.
- Writing every refusal to the hash-chained audit log means a flood of refused requests is also a
  flood of audit writes. It is bounded only by the in-flight limit and the speed of the audit log.
- With no event stream, a long `verify_capsule` holds a connection open until it ends or times out,
  and a client that requires an event stream or a session cannot use the endpoint.
- One tool call at a time per tenant means one large verification makes that tenant's other calls
  wait.

## Alternatives considered

- **A separate HTTP listener started by the stdio command, with its own token list.** Closest to the stdio
  code, and an unmerged prototype took this shape. Rejected: a second authentication path with its
  own revocation, rotation and de-provisioning, outside every control `nova serve` already has.
- **Operator-declared capsule directories per ADR-0178 workspace, selected by the key's workspace
  binding.** Would ship before tenant-partitioned storage. Rejected: it would make a workspace a
  security boundary, which ADR-0178 says it is not, and would add a second place to configure
  storage.
- **Mount `/mcp` and read the REST API's capsule directory.** Rejected: that directory is not
  partitioned by organization, so a tenant could read another tenant's evidence.
- **A new `tenant` column on API keys.** Left to the storage work in R3; not decided here.
- **Map key ids to tenants in configuration.** Rejected: rotation issues a new key id, so the map
  would break on every rotation.
- **OAuth first.** Rejected for the first slice: it needs protected-resource metadata and audience
  handling that `nova serve` does not have for MCP yet. Listed in R11.
- **No remote transport; use stdio over SSH.** An MCP client that launches a command can already run
  `ssh <host> nova mcp serve --scope <dir>`. It needs a shell account per user and gives no
  per-tenant audit. It stays a valid choice for small teams; this project does not test it.

## Prior art

- MCP specification 2025-06-18, [Transports](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports):
  "Streamable HTTP" and its "Security Warning" (validate `Origin`, bind to localhost when running
  locally, authenticate all connections); "Listening for Messages from the Server" (`405` when no
  event stream is offered); "Session Management" (session IDs are optional); "Resumability and
  Redelivery"; "Protocol Version Header" (assume 2025-03-26 when absent, `400` when unsupported).
- MCP specification 2025-06-18, [Authorization](https://modelcontextprotocol.io/specification/2025-06-18/basic/authorization):
  "Protocol Requirements" (authorization is optional), "Resource Parameter Implementation" and
  "Token Handling" (audience-bound tokens; never accept or pass through other tokens).
- MCP [Security Best Practices](https://modelcontextprotocol.io/specification/2025-06-18/basic/security_best_practices):
  "Confused Deputy Problem", "Token Passthrough", "Session Hijacking".
- [RFC 8707](https://www.rfc-editor.org/rfc/rfc8707.html) Resource Indicators for OAuth 2.0,
  section 2 "Resource Parameter"; [RFC 9728](https://www.rfc-editor.org/rfc/rfc9728.html) OAuth 2.0
  Protected Resource Metadata, section 5.1 "WWW-Authenticate Response". Both inform R11 only.
- [RFC 9112](https://www.rfc-editor.org/rfc/rfc9112.html) HTTP/1.1, section 6.3 "Message Body
  Length" and section 11.2 "Request Smuggling": a request with both `Transfer-Encoding` and
  `Content-Length` ought to be handled as an error, which R5 does by refusing `Transfer-Encoding`.
- In this repository: the HTTP mode of `nova mcp-proxy` proxies `POST` only and answers a `GET`
  stream request with `501`; the stdio evidence server's limits, privacy rules and conformance gate
  (#245) are reused unchanged.

## Unresolved questions

None open in this RFC. The one dependency is outside it: how an API key resolves to a tenant of the
tenant-partitioned capsule store (R3) is decided by that storage work.

## Adoption / migration plan

Nothing changes for an existing user. Nothing starts before the capsule store is partitioned by
tenant. Then each step is one pull request and needs the previous one.

1. **Threat model and tests first.** Write the negative tests listed in the threat model as
   expected failures, before any route exists.
2. **Configuration only.** Add `server.mcp_http` with its startup refusals (R1, R2, R3) and their
   tests. `/mcp` still does not exist.
3. **The route.** API keys only, `POST` with JSON responses, bounds, Host and Origin checks, audit
   (R4 to R9). Prove, against a local ephemeral server: cross-tenant refusal, revocation on the next
   request, expiry, refusal of admin keys and of keys with no expiry, refusal of every other
   credential class, every bound, and a run of a real MCP client (the pinned MCP Inspector CLI the
   stdio gate already uses).
4. **Card and documentation.** R10, a user guide, and a reverse-proxy section: terminate TLS,
   forward `Host` or list the public name in `allowed_hosts`, cap the body at or below
   `max_request_bytes`, reject requests that carry both `Transfer-Encoding` and `Content-Length`,
   never log `Authorization`, add no CORS headers, disable response caching.
5. **Rollback** at any step: set `server.mcp_http.enabled: false`. Nothing is stored that a
   rollback would need to remove.

## Security and threat-model impact

This adds an authenticated, read-only network surface to `nova serve`. It changes the threat model
in these places, each covered by a requirement above:

- **Exposure:** off by default, loopback by default, TLS required before any other bind, never
  anonymous (R1, R2).
- **Tenant isolation:** one key, one tenant, the tenant's own partition only, and never an
  unpartitioned capsule directory (R3).
- **Credentials:** one authentication path, API keys only, no admin keys, no keys without expiry,
  revocation on the next request, no token forwarding (R4).
- **Browser-originated requests and DNS rebinding:** `Host` allowlist, `Origin` refused unless
  listed, no CORS (R7).
- **Session takeover and stream replay:** no sessions and no event streams exist to take over or
  replay (R5).
- **Malformed or ambiguous requests:** one message, one `Content-Length`, no `Transfer-Encoding`,
  no batches (R5).
- **Denial of service:** bounded size, time, concurrency and rate, per tenant and per key, with a
  separate limit for the most expensive tool (R6).
- **Data exposure and accountability:** allowlisted tools, no path arguments, stdio privacy rules,
  every refusal and tool call in the audit log without secrets or arguments (R8, R9).

A captured request replayed later reads the same evidence again; the tools change nothing, and TLS
is what prevents the capture. A stolen key remains the main residual risk, bounded by the required
expiry, revocation and the per-key rate limits.

## Decision log

| Date | Author | Note |
|---|---|---|
| 2026-12-11 | @MSKazemi | Initial draft, AI-assisted |
| 2026-12-11 | @MSKazemi | Owner decisions: no ADR-0178 amendment, so the RFC is blocked on tenant-partitioned capsule storage and the workspace-to-directory mapping moves to Alternatives; admin keys and keys with no expiry are refused; `verify_capsule` gets its own lower rate limit, no extra role; every refusal and tool call is audited; the project lead is the sponsor. Citations checked against the published pages. |
