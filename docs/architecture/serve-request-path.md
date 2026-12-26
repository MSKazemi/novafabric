# The `nova serve` request path

[Architecture, as built](README.md) › `nova serve` request path

> Verified against code on 2026-11-27; the request path, browser and ticket sections were updated on 2026-12-24, and the run-directory section on 2026-12-25.

`nova serve` is the local dashboard and its `/api/*` routes. This page follows
one HTTP request from the socket to the handler and names every place it can be
refused. Three decisions shape the path:

- **ADR-0228, authorization** (experimental): every route has a required scope
  in one table, and a route missing from the table is denied to everyone.
- **ADR-0229, tenancy posture** (experimental): `serve` refuses to start in
  multi-tenant mode while any store it reads cannot filter by tenant.
- **ADR-0231, audit enrichment** (experimental): each 403 from the scope check
  writes one audit record that says how well it knows the actor.

![nova serve: from request to handler](../assets/architecture/serve-request-path.svg)

```mermaid
flowchart TD
    subgraph boot["start-up (cli/serve.py)"]
        T{"NOVAFABRIC_SERVE_TENANCY=multi<br/>and an unsafe store?"} -->|yes| X["exit 2, names the stores"]
        T -->|no: single-tenant| OK["bind and serve"]
    end
    C["request"] --> QT["refuse_query_token<br/>removes ?token="]
    QT --> H{"Host is loopback<br/>or listed?"}
    H -->|no| H403["403 host_not_localhost"]
    H -->|yes| SC["browser session: cookie + page key,<br/>own page, no Authorization header:<br/>adds Authorization: Bearer"]
    SC --> G["OpenAPI guard (shared server),<br/>body size, bodies in flight"]
    G -->|"body too large or server busy"| GX["413 / 503"]
    G --> A["admission: method may carry a body<br/>and the route needs a credential:<br/>verify_token first (401)"]
    A --> R["enforce_scope<br/>resolve_scope(credential)"]
    R --> Q["effective_scope(method, route, params)<br/>ROUTE_SCOPES via required_scope"]
    Q -->|"public, or classified + unknown credential"| V["route's verify_token<br/>401 if missing/invalid"]
    Q --> S{"satisfies(held, required)?"}
    S -->|"no, or route unclassified"| D["403 + authz.denied audit record"]
    S -->|yes| V
    V --> E["handler"]
```

The diagram at the top shows the scope decision; the flowchart above also shows
what runs before it.

## Step by step

| # | What happens | Code | Status |
|---|---|---|---|
| 1 | At start-up, before the token is minted or a socket is bound (and again at the top of `create_app`, for an app built directly), `assert_multi_tenant_ready` reads `NOVAFABRIC_SERVE_TENANCY`. Anything but `multi` means single-tenant, the default. In `multi` mode, any store classed `unsafe` stops `nova serve` with exit code 2 and a message naming each store and why; `create_app` raises `MultiTenancyUnavailableError` with that message. | `cli/serve.py`, `serve/app.py:create_app`, `serve/tenancy.py:assert_multi_tenant_ready` | experimental |
| 2 | The `refuse_query_token` middleware removes `?token=` from every plain HTTP request before routing, so a token in a URL never authenticates. A request that fails for lack of a header credential gets 401. | `serve/app.py:refuse_query_token` | works today |
| 3 | The `host_header_guard` middleware rejects, with 403 `host_not_localhost`, a request whose `Host` header is not `localhost`, `127.0.0.1`, `[::1]` or a host listed with `--allowed-host`, and a request with more than one `Host` header. It runs before any dependency, so no scope check and no audit record happen. This is the DNS-rebinding defence. | `serve/app.py:host_header_guard`, `serve/allowed_hosts.py:is_allowed_host` | works today |
| 4 | A request with a dashboard session cookie, its page key, no `Authorization` header and no sign of another origin is given the session's token as `Authorization: Bearer` ([below](#browsers-and-credentials-in-a-url)). | `serve/browser_session.py:SessionCookieMiddleware` | experimental |
| 5 | Request guards: on a shared server (bound beyond loopback, OIDC configured, or a host name listed) `/api/openapi.json` needs a credential that may read. A body over `NOVA_SERVE_MAX_BODY_BYTES` (16 MiB) is a 413; the OTLP routes keep their own cap, and the console read routes take 64 KiB (the [checks on uploaded files](../api-reference.md#checks-on-uploaded-files-experimental) among them take their files as base64, up to each file's cap, plus 32 KiB). Bodies in hand together are bounded by `NOVA_SERVE_MAX_INFLIGHT_BODY_BYTES` (64 MiB on a shared server, off otherwise), with 503 past it. | `serve/anonymous.py:OpenAPIGuard`, `serve/body_limits.py`, `serve/inflight_bodies.py` | experimental |
| 6 | For a method that may carry a body, on a route that needs a credential, admission runs the route's `verify_token` before routing continues, so an unauthenticated caller gets 401 before the body is read. | `serve/admission.py:install_serve_admission` | experimental |
| 7 | `enforce_scope` is one dependency mounted on the whole app, so routers added later inherit it. It reads the credential from `Authorization: Bearer` and maps it: the server's `.serve-token` holds `admin`; a token issued by `POST /api/admin/tokens` holds the scope it was minted with; a token record with no `scope` field (issued before scopes existed) reads as `admin`; a record whose `scope` is not recognised holds **no** scope. | `serve/authz.py:build_authz_dependency`, `resolve_scope`, `record_scope` | experimental |
| 8 | `effective_scope` takes the scope `required_scope` looks up for `(method, route template)` in `ROUTE_SCOPES`. For a template listed in `DERIVED_ROUTE_BASES` (today `GET /api/reports/{report_id}/export`) it raises that scope to the named report's own route scope, and to `admin` when the report id is unknown or unclassified. A `public` route passes. On a **classified** route, a missing credential or one the server does not recognise also passes this step, so that the route's own `verify_token` answers **401**. An **unclassified** route is not deferred, because it may have no `verify_token` of its own. | `serve/authz.py:effective_scope`, `required_scope`, `ROUTE_SCOPES`, `DERIVED_ROUTE_BASES` | experimental |
| 9 | `satisfies(held, required)` decides. If it fails, the credential holds no scope, or the route has no entry in the table (whoever is asking, anonymous callers included), the answer is **403**, and one `authz.denied` record is appended to the dashboard audit log. | `serve/authz.py:satisfies`, `_audit_denial`, `serve/audit.py:append` | experimental |
| 10 | Otherwise the route's own `verify_token` dependency checks the credential again (401 if missing or invalid) and the handler runs. | `serve/app.py:verify_token` | works today |

On the way out, every answer carries the security headers, with a
Content-Security-Policy that lists the dashboard's inline scripts by hash
(`serve/response_headers.py`, `serve/csp.py`). `nova serve` closes a connection
whose response makes no progress for `NOVA_SERVE_SEND_TIMEOUT_S` seconds (60,
`0` is off; `serve/send_deadline.py`), and caps the built reports waiting for a
reader (`serve/unsent.py`). No cross-origin access is allowed unless
`NOVAFABRIC_SERVE_DEV_CORS` is on, for dashboard development
(`serve/dev_cors.py`).

WebSocket routes (`/api/tv5/ws`, `/topology/stream`) are skipped by
`enforce_scope` and check the upgrade themselves: the `Host` header and the
browser's `Origin` (close code 4403), then a credential that may `read`, sent as
`Authorization: Bearer` or as a single-use `?ticket=` (4401), and a limit on open
streams per credential (4429). Any other WebSocket path hits the
`/{ws_path:path}` catch-all, which closes it with code 1011
(`serve/app.py:_ws_catchall`).

## Browsers and credentials in a URL

A browser cannot set an `Authorization` header on a navigation or a WebSocket, so
these paths exist instead of a token in a URL. All are experimental.

| Path | How it works | Code |
|---|---|---|
| Dashboard link and session | The printed link carries a single-use ticket (10 minutes). `POST /api/session` exchanges it, or a Bearer token, for an HttpOnly, SameSite=Strict cookie and a page key. The cookie counts only together with the key, sent as `X-Nova-Session`, from a page of this server. A session ends after 30 minutes without a request, after 8 hours in any case, on restart, on sign-out (`DELETE /api/session`), or with `nova serve --end-sessions`. `POST` and `DELETE /api/session` are `public` routes that check what they are given themselves. Sign-in, sign-out and refusals go to the dashboard audit log, and refused sign-ins are limited per source address. [API reference](../api-reference.md#browser-sessions-the-dashboard-link-and-its-cookie) | `serve/browser_session.py`, `serve/link_files.py`, `serve/sign_in_limit.py` |
| Evidence Bundle download | `POST /api/evidence/{bundle_id}/download-ticket` (`read`) mints a ticket for one bundle, single use, about a minute. Revoking the minting token or ending the session voids it. | `serve/download_tickets.py` |
| Live streams | `POST /api/stream-ticket` (`read`) mints a single-use ticket for one stream (30 seconds). An open stream is re-checked and ends when its issued token is revoked or expires, or when the browser session that opened it is signed out (at once) or ended by `nova serve --end-sessions` (at the next re-check). A session that times out does not end it. [API reference](../api-reference.md#live-streams-tickets-and-token-re-checks) | `serve/stream_auth.py` |
| Topology viewer on another origin | `POST /api/topology/credential` (`admin`) mints a `read` token that lives 15 minutes. Signing out of the session that asked for it, or `nova serve --end-sessions`, revokes it earlier. | `serve/routers/topology_credential.py` |

## The scope rules

| Held | Satisfies |
|---|---|
| `admin` | every scope, including `audit` |
| `operate` | `operate`, `read` |
| `read` | `read` |
| `audit` | `audit`, `read`, and **nothing else** |
| any | a `public` route |

`public` is a property of a route, never of a credential: `parse_scope` cannot
produce it. A stored token record is read by `record_scope`:

| `scope` field in `tokens.jsonl` | Held scope |
|---|---|
| absent (written before ADR-0228) | `admin`, which it could already do (D4) |
| exactly `read`, `operate`, `admin` or `audit` | that scope |
| anything else: a typo (`admn`), other case (`Admin`), padding, `public`, `""`, `null`, a non-string | **none**: authenticated, but refused on every non-public route |

Matching is exact, it logs a warning, and it never raises, so a hand-edited
token file can neither take the server down nor grant admin by mistake.
`POST /api/admin/tokens` already refuses an unknown scope with 422 at issue time.

**Unclassified means denied.** A route missing from `ROUTE_SCOPES` gets 403 with
the server token, with any other credential, and with no credential at all
(ADR-0228 D3). A forgotten classification then breaks a feature loudly instead
of disclosing evidence quietly. A CI guard fails on the first unclassified
route.

## The audit record for a 403

`_audit_denial` writes to `$NOVAFABRIC_HOME/dashboard-audit.jsonl` (override:
`NOVAFABRIC_DASHBOARD_AUDIT_FILE`):

| Field | Value |
|---|---|
| `action` | `authz.denied` |
| `required_scope` / `held_scope` | top-level fields; `required_scope` is `unclassified` when the route has no entry, `held_scope` is `none` for a credential holding no scope or no credential |
| `resource` | `"<METHOD> <route template>"` |
| `actor_token_fp` | `local` for the `.serve-token`, the issued token's fingerprint, or `anonymous` |
| `identity_source` | `shared-token` for the one `.serve-token` and for an anonymous caller; `credential` for an issued token |
| actor ID | omitted for `shared-token`, the token fingerprint for `credential` |

The record never contains the presented secret. A 401 writes nothing, because a
401 is usually a stale browser tab. If writing the record fails, the failure is
logged and the 403 still stands: an audit failure never grants access.

Records written by a route itself (not by the scope check) carry the
`verify_token` fingerprint in `actor_token_fp`. For the server token that is
`serve/auth.py:token_fingerprint`: 12 hex characters of a domain-separated
SHA-256 of the token. It is stable for a given token and never a slice of it.
Before this fix, it was the first eight characters of the plaintext token. Audit
records written then still hold that prefix, so rotate the serve token if those
records have left the machine.

## Paths taken from a request

Some routes take a server-side filesystem path in the request body. Each one is
confined by `serve/paths.py:confine` to an allowlist of roots. The path is
resolved (`~` expanded, every symlink followed) before the check, and any `..`
segment is refused outright. A path outside the roots gets **403**. An empty
path, a NUL byte, or a path that cannot be resolved gets **400**. So does a path of
more than 4,096 characters or 128 segments, which is refused before it is resolved, and a
folder where the route writes a file (every write field but capsule-migrate `output`).

| Kind | Roots | Fields |
|---|---|---|
| write | `$NOVAFABRIC_HOME/exports`, `$NOVAFABRIC_HOME/evidence`, `$NOVAFABRIC_EVIDENCE_DIR` | evidence `output_path`, policy-sign `db_path`, capsule-migrate `output`, rebuild `target_db` |
| key read | the read roots, minus `secret_paths()` | evidence `key_path`, policy-sign `key_path`/`cert_path` |
| source read | the read roots, minus `secret_paths()` and key material | capsule-migrate `source`, `capsule_path` (lineage import, KG ingest/detect/attack-path/blast-radius, `/api/assure` query), KG ingest-all `capsule_base`, policy-test `bundle_path`, a non-built-in compliance `profile`, an `/api/ingest-capsule` `run_id` path |

The read roots are `$NOVAFABRIC_HOME`, the server's capsule dir and the write
roots. Because that home also holds the server's secrets, every read is checked
against a deny list (`serve/paths.py:secret_paths`): `tokens.jsonl`,
`.serve-token`, `.server-token`, `.env`, `dek.db` and its sidecars, the ratchet
dir, `config.yaml`, the dashboard audit log and the hash-chained audit log. A
path is refused (403, `PathDeniedError`) if it is one, lies inside one, or is a
directory that contains one. A source read also refuses `keys/`, the NovaSeal
keyring and any `*.pem`/`*.key` file (`confine_read`); a signing-key read may
name key material (`confine_key`).

Values joined onto a server directory as a single name (`node_id`,
`capsule_id`, `run_id` on routes that do not go through `_resolve_capsule`) go
through `_require_path_segment` (400 on `/`, `\`, `..`, NUL or an absolute
value).

Capsule files themselves are read through `novafabric._capsule_fs`: the file
route opens with `O_NOFOLLOW` on every path component (404 on a link), and
`_resolve_capsule` refuses (403) a capsule with a link at its top level.

A run that `_resolve_capsule` finds is held for the rest of the request (works
today; `serve/capsule_access.py:hold_capsule`, and the `hold_run_directories`
middleware). Later reads through `_capsule_fs` refuse another directory under
that name, and the answer is **409** when the directory was replaced, removed or
made a link before the handler returned. A change inside it is not a
replacement. A route that writes can answer 409 after it wrote. The RO-Crate and
evidence exports, ledger status, run lineage, AI-BOM generation and the routes
that take a run as `capsule_path` hold it too; the evidence cart export is not
held this way.

A relative path is taken relative to the first root of its kind:
`$NOVAFABRIC_HOME` for reads, `$NOVAFABRIC_HOME/exports` for writes. The write
roots leave out the rest of `$NOVAFABRIC_HOME` on purpose, because it holds
`.serve-token`, `tokens.jsonl`, the audit log and the registry. An operator adds
directories to both lists with `NOVAFABRIC_SERVE_PATH_ROOTS` (absolute paths,
separated by `os.pathsep`). Server-chosen defaults, such as the evidence bundle
path when `output_path` is omitted, are not request input and are not confined.
`NOVAFABRIC_SERVE_ALLOW_ANY_PATH` is no longer honoured, and `nova serve` warns
at start-up if it is set.

Limit: the path is resolved when the request arrives. Someone who can already
create a symlink inside a root can swap it before the route uses the path. No
route lets a request create a symlink.

## Single-actor promotion

`POST /api/assets/{name}/{version}/promote` and its by-id alias call
`registry.service.promote_asset_direct`. That is the same gate as
`nova promote direct` (ADR-0312 D1), so the HTTP routes refuse and allow exactly
what the CLI does. A protected stage (`production`) needs an explicit
`promote_direct` policy allow, and `force` does not bypass it. With no OPA, the
`NoopEngine` gives no explicit allow, and the route answers **403**. The policy
`subject.user` is `serve:<credential fingerprint>`. It is never the
caller-chosen `actor` field, which is recorded only as `promoted_by`.

## The tenancy posture

Each store behind the `serve` and `server` routes declares one of three classes in
`STORE_TENANCY`, and a test re-checks each claim against the store's real schema:

| Class | Stores |
|---|---|
| `aware` (can answer "only tenant X's rows") | `metadata_store`, `evidence_fabric`, `cost_store`, `object_capsule_store` |
| `agnostic` (holds nothing of any caller, or isolated by the deployment) | `tsa_nonce_store`, `collector_health`, `server_config` |
| `unsafe` (would mix tenants) | `capsule_dir`, `object_store_files`, `runs_cache`, `knowledge_graph`, `lineage_store`, `audit_log`, `events_log`, `dashboard_audit_log`, `issued_tokens`, `asset_registry`, `asset_labels`, `protected_labels`, `annotation_queues`, `score_configs`, `eval_cards`, `price_catalog`, `sessions`, `experiment_store`, `incident_store`, `hold_ledger`, `erasure_queue`, `redaction_subject_index`, `tool_permission_index`, `kg_review_queue`, `kg_alias_table`, `saved_views`, `dashboards`, `topology_store`, `score_store`, `evidence_bundle_dir`, `promotion_bundle_store`, `sigstore_bundle_store`, `api_key_store`, `promotion_policy_store`, `role_assignments`, `content_index`, `query_row_cache`, `backup_sets`, `ratchet_state`, `seal_log`, `kg_ingest_tracker`, `replay_results`, `worm_locks`, `retention_policy`, `otlp_resend_index`, `dek_store`, `topology_snapshots`, `export_dir`, `otlp_log_store`, `s3_capsule_store`, `workspace_store`, `scim_store`, `offline_token_audit`, `token_revocations`, `replay_jobs`, `webhook_store`, `usage_ledger`, `server_capsule_store`, `capsule_tombstones`, `ingest_spool`, `erasure_receipts`, `metadata_run_delete`, `cost_summary_read`, `kuzu_lineage`, `postgres_lineage`, `janusgraph_lineage`, `event_spool`, `bypass_notify_file`, `evidence_export_records`, `replay_events`, `device_codes`, `webhook_delivery_queue`, `signing_keys`, `content_digest_key` |

The last stores in the list include ones that only `nova server` routes use. That
server does not read `NOVAFABRIC_SERVE_TENANCY`; it is single-tenant. A test fails
when a SQL store behind the routes has no declaration, and when the code behind them
names a new file or folder under the NovaFabric home, or a new variable for a path,
that is listed neither with its store nor with why it is none. A folder under the
capsule directory, state held in memory, or a route that reads files or lists objects
has to be declared by whoever adds it. An `aware` store can still have a route that does not read or delete by the
tenant, and that route has an entry of its own: `GET /api/storage/manifest-chain`
and `GET /api/storage/stats` (`object_store_files`), `GET /api/runs/cost-summary`
(`cost_summary_read`), and a local run delete (`metadata_run_delete`). Not declared:
state that a caller reaches only with its own secret (browser sessions, single-use
tickets, SAML request ids), throttle and quota counters, and the settings files and
keys that an operator writes and the routes only read.

Because stores are unsafe, including the runs index behind `/api/runs`,
multi-tenant `serve` is refused at start-up rather than served with some panels
scoped and others not. `nova serve` and a direct call of
`serve/app.py:create_app` refuse with the same error. `GET /api/doctor` reports
the posture of every store under the `tenancy_posture` check. `nova server` is
not a multi-tenant alternative: it is single-tenant today too
([server admin guide §4](../ops/server-admin-guide.md#4-tenancy-and-isolation)),
so run a separate deployment for each tenant.

## Not implemented yet

- Per-request tenant selection. `serve/tenancy.py:select_tenant` exists and is
  unit-tested, but no route calls it. **planned**, once `runs_cache` gains a
  tenant column (ADR-0229 OQ-1).
- Roles written through `POST /api/admin/roles` are not read back as scopes in
  `serve`. That endpoint is `admin`-gated.

## Read next

- [Dashboard security model](../dashboard.md) (minting a narrower token)
- [OTLP ingest](otlp-ingest.md): two `operate` routes on this path
- [Deployment topologies](deployment-topologies.md)
