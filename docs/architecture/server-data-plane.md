# Server data plane

[Architecture, as built](README.md) › Server data plane

> Verified against code on 2026-11-27; request guards, the capsule store and server replay were added on 2026-12-24,
> and the audit record step on 2026-12-25.

This page covers three paths through the multi-user REST API (`nova server`,
the `/v0` routes). All three are **experimental**, and the first two are **off
by default**.

| Path | Decision | Default |
|---|---|---|
| API-key workspace-binding enforcement | ADR-0294 D2 | off (`api_keys.enforce_workspace_binding`) |
| Per-org budgets, with global and workspace budgets | ADR-0294 D1, ADR-0208, ADR-0179 | inert unless `rate_limits.enabled` and a non-zero limit are configured |
| Keyset pagination of list routes | ADR-0206 | on for `GET /v0/capsules`, `GET /v0/lineage/nodes` and `GET /v0/assets`; legacy offset cursors still served |

![Server data plane: admission, budgets and keyset pages](../assets/architecture/server-data-plane.svg)

```mermaid
flowchart TD
    C["request"] --> AU["verify_token<br/>API key, offline token,<br/>OIDC or local token"]
    AU -->|invalid| U["401"]
    AU -->|API key| B{"enforce_key_binding<br/>(opt-in, bound keys only)"}
    B -->|"workspace missing, or request names another"| F["403 + api_key.binding_refused audit"]
    AU -->|other credential| BD["body limits<br/>(routes that read a body)"]
    B -->|ok| BD
    BD -->|"too large / server busy"| BX["413 / 503"]
    BD --> RR["require_role"]
    RR -->|"POST /v0/capsules"| Q["enforce_storage_quota<br/>global + workspace + org"]
    Q -->|hard limit| Z["429 quota_exceeded"]
    Q -->|"ok or soft"| W["CapsuleStore: filesystem or S3<br/>write capsule, meter usage"]
    RR -->|"GET /v0/capsules?cursor="| P["parse_cursor, query_runs(limit+1, after)"]
    P --> PG["page + next_cursor"]
    RR -->|"POST /v0/replays, mode mocked"| RP{"replays.allow_mocked<br/>and admin?"}
    RP -->|no| RX["403"]
    RP -->|yes| SB["recorded command runs<br/>in a bubblewrap sandbox"]
```

## Before a route runs

| Step | What happens | Code |
|---|---|---|
| Authentication | An API key is tried first. Then, when `offline_key_path` is configured, an offline Ed25519 service-account token; its revocations are read from the offline key's token file and from the server registry (`POST /v0/admin/offline-tokens/{token_id}/revoke`, `admin`). Then an OIDC token when OIDC is configured, else the local bearer token. | `server/auth.py:verify_token`, `server/offline_revocations.py` |
| No authentication | `--insecure-no-auth` makes every request anonymous admin. A guard then checks `Host` and `Origin`, so that a web page in a local browser cannot use the API. | `server/browser_guard.py` |
| Body bounds | For a route that reads a body, the credential is checked first. The body is then bounded per request (413; uploads have their own cap) and across all requests in hand (503 with `Retry-After`). | `server/admission.py`, `server/body_budget.py` |
| Read bounds | Routes that load capsule files whole answer 413 over the limits of a shared `nova serve`. | `server/read_limits.py` |
| Audit record | A route that changes something writes one record per completed call, by identifier. When its log cannot be written it answers 503 `audit_unavailable` before acting; calls that take access away and the SCIM routes go ahead. [Details](../api-reference.md#audit-records-of-nova-server-routes-experimental). | `server/route_audit.py` |
| Long-lived streams | An open stream re-checks its credential and role at an interval (`NOVA_SERVE_STREAM_RECHECK_SECONDS`, default 15, at most 30) and at once when a write in the same process changes who may do what. | `server/stream_recheck.py` |

## Where the capsule bytes are

Upload, list and get go through the `CapsuleStore` interface
(`server/capsule_store.py`). The default is one directory per run under the
server's capsule directory. `server.capsule_store.backend: s3` (experimental)
selects an S3-compatible bucket; evidence export and seal verification then read a
temporary copy that the store checked file by file and removes after the request
(`server/capsule_lease.py`).

Governed delete, score submission, replay, registration suggestions and usage
reports work on the capsule directory only, so the server refuses them with
another store (`server/deps.py:require_local_capsules`).

## Replay on the server

`POST /v0/replays` (`writer`) takes the modes `forensic`, `dry_run` and `mocked`.
The first two run nothing. `mocked` runs the command recorded in the capsule on
the server host, and a capsule is something a writer uploaded. It is therefore
refused unless `replays.allow_mocked`
(`NOVAFABRIC_SERVER_REPLAYS_ALLOW_MOCKED`) is set, and then needs `admin`. It runs
only in a bubblewrap sandbox, with a fixed list of environment variables, reading
only what the program needs; where it cannot be isolated, nothing runs. Job state
is kept in `$NOVAFABRIC_HOME/jobs.db` (or `NOVAFABRIC_JOBS_DB`), which every
worker shares (`server/routes/replays.py`, `jobs/store.py`). Server replay is
**experimental**.

## Admission: API-key workspace binding

An API key (ADR-0193) may carry a workspace binding (ADR-0178). Before
ADR-0294 the binding was attribution only: it decided which workspace a request
was *metered* to. With `api_keys.enforce_workspace_binding` on (env
`NOVAFABRIC_SERVER_API_KEYS_ENFORCE_WORKSPACE_BINDING`), `enforce_key_binding`
runs after the key is resolved and refuses with **403**:

| Code | When |
|---|---|
| `workspace_binding_invalid` | The bound workspace does not exist, its stored name is empty, or the workspace store cannot be read (fails closed); or a key, webhook or usage route is called and the slug names workspaces in more than one organization. |
| `workspace_binding_mismatch` | The request names a different workspace, in the `X-NovaFabric-Workspace` header, the `workspace` query parameter or a `/v0/workspaces/{ws_id}` path; or it asks for a credential not bound to the key's workspace (API-key create or rotate, service-account token); or it manages an API key or webhook outside the key's workspace. `details` carries `binding`, `requested` and `source`. |
| `workspace_binding_org_scope` | The route is not open to bound keys. It is refused, never filtered. |

Every route that takes an API key has an entry in
`server/key_binding.py:ROUTE_BINDING`, checked before the route runs. A bound key
may upload a capsule, read its own usage, manage the API keys and webhooks of its
workspace, read its own workspace, remove a membership from it and read
`/v0/version`. It is refused all stored data (capsules, assets, lineage,
evidence, seals, replays, suggestions), `/metrics` and organization-wide
administration. A route with no entry is refused, and a test fails until the
route gets one. The full table is in
[quotas and rate limits](../ops/quotas-and-rate-limits.md).

Unbound keys and non-key credentials are untouched. Each refusal is written to the
audit log as `api_key.binding_refused`, with references only and never the key,
at most once per (subject, reason, requested workspace, operation) per 60 seconds,
so a misconfigured client cannot flood the log.

**What this is not.** It is not data-level scoping or tenant isolation: capsules
and the other stored data record no workspace (ADR-0178), so a bound key is kept
away from them rather than shown its own part.

Code: `server/key_binding.py:enforce_key_binding`, called from `server/auth.py`.

## Upload: budgets

`POST /v0/capsules` and the score-submission route carry the
`enforce_storage_quota` dependency. It evaluates every installed checker
and the strictest outcome wins:

| Checker | Scope | Configured under |
|---|---|---|
| `QuotaChecker` | the whole deployment (ADR-0179) | `rate_limits.quota` |
| `WorkspaceQuotaChecker` | one workspace's metered counters (ADR-0208) | `rate_limits.quota.workspaces` |
| `OrgQuotaChecker` | the sum over every workspace in the org (ADR-0294) | `rate_limits.quota.orgs` |

- **Soft limit**: the write succeeds, and the response carries
  `X-NovaFabric-Quota-Warning` (org parts look like `org:<org>/<kind> <usage>/<limit>`).
- **Hard limit**: **429** `quota_exceeded`. There is no `Retry-After`, because
  quota does not decay on a clock. For an org breach, `details` includes `org`.
- `0` means unlimited and the checker does no work.
- An org slug in config that does not exist is refused at start-up.
- After a successful write, usage is metered and the cached workspace and org
  usage is invalidated. A metering error is logged and audited and never fails
  the upload.

Counters are keyed by workspace slug, and slugs are unique only within an org.
An org budget splits the counter of a shared slug by the ledger, so each org is
held to its own uploads; a workspace budget is still one per slug.

Code: `server/quotas.py:enforce_storage_quota`, `OrgQuotaChecker`;
`server/routes/capsules.py:_record_usage_capsule_created`; `server/usage.py`.
See [quotas and rate limits](../ops/quotas-and-rate-limits.md).

## Listing: keyset pagination

`GET /v0/capsules?limit=&cursor=` (reader role) pages with a **seek**, not an
offset.

1. **Decode.** `parse_cursor` is strict. No cursor is the first page. A v1 cursor
   is base64url JSON `{"v": 1, "k": [created_at, run_id]}`, opaque to clients.
   A malformed cursor is **400 `invalid_cursor`**, not a silent restart at page one.
2. **Seek.** `query_runs(limit + 1, after=key)` selects rows strictly after
   `(created_at, run_id)` under `ORDER BY created_at DESC, run_id DESC`, plus the
   NULL-`created_at` tail, which sorts last and is paged by `run_id` alone.
3. **Detect more.** Fetching `limit + 1` rows tells the route whether another page
   exists without a count. If so, `next_cursor` encodes the last row served.
4. **Total.** Only the first page returns `total`. Cursor pages omit it, because an
   exact total is the scan keyset pagination avoids.
5. **Check seals.** Each capsule on the page that has a `.seal` is verified off
   the event loop, and one that does not verify carries `seal_invalid: true`.
   Verifying reads the capsule's evidence files; a verdict may be reused while
   those files and the signing setup are unchanged.

A page costs O(page) instead of O(offset). `limit` is 1 to 500, default 50.

The legacy `{"offset": N}` cursor is still accepted for one deprecation cycle
(ADR-0188). It is served by the old materialised path with a `Deprecation: true`
header, or refused with `invalid_cursor` once `pagination.legacy_offset_cursors`
is off. `N` must be a JSON integer from 0 to 2^62. Any other offset (a string, a
fraction, `true`, `Infinity`, or a larger number) is a 400 `invalid_cursor`.

Code: `server/pagination.py:parse_cursor`, `encode_keyset_cursor`;
`registry/runs_cache.py:query_runs`; `server/routes/capsules.py:list_capsules`; `serve/seal_listing.py:SealListing`.
`GET /v0/lineage/nodes` (`server/routes/lineage.py`) and `GET /v0/assets`
(`server/routes/assets.py`, `registry/service.py:list_assets_keyset`) use keyset
cursors too (ADR-0206 P2), and `MetadataStore.query_runs` on both backends shares one seek
predicate (`metadata_store/_keyset.py`).

## Limits

- All of this is `nova server`. `nova serve` (the local dashboard) has its own
  [request path](serve-request-path.md).
- Binding enforcement and budgets meter and scope. They do not isolate tenants.
- Routes other than capsules, lineage nodes and assets still use the lenient
  offset cursor (ADR-0206 P2 is partial).

## Read next

- [Quotas and rate limits](../ops/quotas-and-rate-limits.md)
- [Server administration guide](../ops/server-admin-guide.md) (section 6a, pagination)
- [Deployment topologies](deployment-topologies.md)
