# Monitoring & Self-Observability

This guide covers monitoring NovaFabric's own HTTP apps — the `nova server`
REST API and the `nova serve` dashboard backend — with the self-observability
surface shipped in v0.61: Prometheus `/metrics`, split `/livez` / `/readyz`
probes, the structured `/v0/version` identity endpoint, and opt-in
self-tracing into the deployment's own OTLP ingest
([ADR-0182](../decisions.md); the companion
spec is in the maintainers' internal design notes and is not published).

**Status: experimental** (v0.61, shipped 2026-07-16). Endpoint paths are
stable in intent, but metric names and label sets may still change before the
v1.0 freeze.

> **The two apps, in one line:** `nova server` is the team/API surface (OIDC,
> RBAC, `/v0`, default port 7433); `nova serve` is the localhost dashboard
> (single shared token, default port 4321). Both expose the same
> observability surface, gated by their own auth model.
>
> **This is not telemetry.** Nothing here phones home. Metrics are scraped by
> *your* Prometheus; self-tracing spans go to *your own* OTLP ingest and the
> server refuses non-loopback trace endpoints unless you explicitly override
> (see [Self-tracing](#5-self-tracing-opt-in-default-off)).

---

## 1. Endpoint summary

| Endpoint | App | Auth | Purpose |
|---|---|---|---|
| `/livez` | both | none | Process liveness only — never checks dependencies |
| `/readyz` | both | none | Itemized dependency readiness; 503 when any check fails, 200 with `"status": "degraded"` when only storing is impaired |
| `/metrics` | both | server: `reader` role (exemptable); serve: dashboard token | Prometheus text exposition |
| `/v0/version` | server only | `reader` role | Structured build/deployment identity |
| `/health` (server), `/api/health` (serve) | both | none | Compatibility aliases. `/api/health` without a token says only `ok` and `version` |

`/metrics` requires `prometheus-client`, which ships in the `[server]` extra
(`pip install 'novafabric[server]'`). Without it the apps still run and
`/metrics` answers 503 with an install hint. `nova server` also logs a warning at
start; `nova serve` does not, because its extra does not include the package.

## 2. `/livez` vs `/readyz`

**`/livez`** answers `{"status": "ok"}` whenever the process can serve HTTP.
It deliberately checks nothing else — use it as a Kubernetes `livenessProbe`
so a slow database never gets your pod killed.

**`/readyz`** runs itemized dependency checks and names each one in the body:

```bash
curl -s http://127.0.0.1:7433/readyz
```

```json
{"status": "ok", "checks": {"db": "ok", "migrations": "ok", "disk_space": "ok", "storage_writable": "ok", "object_store": "skipped"}}
```

Per-check status vocabulary:

| Status | Meaning | Fails readiness? |
|---|---|---|
| `ok` | Check passed | no |
| `fail` | Check failed (or raised) | **yes — 503, `"status": "degraded"`** |
| `degraded` | Storing is impaired, stored capsules are still served (`disk_space`, `storage_writable`) | no — 200, but `"status": "degraded"` |
| `skipped` | Dependency not configured (e.g. no object store) | no |
| `unknown` | Not determinable cheaply — honest degradation, never a fake `ok` | no |
| `not_created` | A local store that does not exist yet; it is created on first write (the SQLite registry) | no |

The compiled-in checks today:

- **`db`** — a cheap read against the configured backend, 2 s timeout:
  `PRAGMA schema_version` on the SQLite file (reads its header, so a corrupt
  or non-database file fails) or `SELECT 1` on the Postgres DSN. The SQLite
  file is opened read-only and never created by the probe; a registry that
  does not exist yet reports `not_created`.
- **`migrations`** — compares the database's `alembic_version` stamp (SQLite
  or Postgres) against the head of the packaged **registry** migration track.
  `behind` or `ahead`/foreign ⇒ `fail`; an unstamped or unreadable database ⇒
  `unknown` (never a fake `ok`). Fix a `fail` with
  `nova db upgrade --track registry --backend <sqlite|postgres>`.
- **`disk_space`** — a volume the process writes to has less than 1 MiB, or no inode,
  left. `nova server` checks the capsule store, the audit log and the volume of
  `registry.db`, which holds the API keys with `--backend postgres` too;
  `nova serve` the registry, the audit log and, unless it can only read it, the capsule store.
  The check asks the filesystem and writes nothing, so it does not see a quota that the
  filesystem does not report as free space.
- **`storage_writable`** — one of the same places is on a read-only volume, or its
  permissions forbid writing.
- **`object_store`** — `skipped` on both apps: neither has an object-store
  configuration surface wired into the probe yet; the spec mandates checking
  it only when configured.

The `/readyz` body carries **only check names and statuses** — never DSNs,
hostnames, or error strings (normative privacy rule). Failure details go to
the server log. `disk_space` and `storage_writable` log the path once when they degrade
(`storage degraded: …`) and once when they recover, not at every probe.

**A full volume does not stop reads.** The probe stays 200, so Kubernetes keeps sending
requests to the pod (the chart runs one replica) and stored capsules can be read. No probe turns red:
alert on `nova_readyz_check_status{check=~"disk_space|storage_writable"} == 0`, which is
updated at each `/readyz` probe, or on `"status": "degraded"` in the body. An upload to
`nova server` is refused meanwhile with 507 `storage_full`, or 503 `storage_not_writable`
on a read-only volume, and leaves nothing behind.

The exception is a SQLite registry that SQLite cannot open: on a **read-only** volume, or when
the volume was already full before the server started. Then `db` fails and the answer is 503, because
API keys cannot be checked, or the server does not start. Stored capsules are not affected.

## 3. `/v0/version`

Role-gated (`reader`) structured identity of the running build:

```bash
curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:7433/v0/version
```

Fields (all values are detected, never fabricated — `"unknown"` is the honest
fallback):

| Field | Source |
|---|---|
| `version` | Installed `novafabric` package version |
| `git_sha` | `NOVA_BUILD_SHA` env var, else the commit stamped into a release wheel or image, else `git rev-parse HEAD` when the package runs from a git source checkout (not a release build), else `"unknown"` |
| `build_sha_source` | How far to trust `git_sha`: `"stamp"` (`NOVA_BUILD_SHA` or a release stamp), `"git"` (a source checkout; not a release build) or `"unknown"` (an installed wheel without a stamp). Additive |
| `schema_revision` | Alembic stamp of the metadata DB, else the registry's integer `schema_version`, else `"unknown"` (always `"unknown"` on the Postgres backend today) |
| `extras` | Optional extras whose declared dependencies are all installed (derived from package metadata) |
| `features` | Live feature flags: `self_tracing`, `metrics`, `oidc`, `scim` |

## 4. Metrics

### Inventory

All metrics carry the `nova_` prefix and an `app` label (`server` | `serve`).
The normative inventory is in the maintainers' internal design notes, which are
not part of this repository; what is registered today
is listed here in full, so this page — not that spec — is what a reader can
verify against a running server:

| Metric | Type | Labels | Notes |
|---|---|---|---|
| `nova_http_requests_total` | counter | `app`, `route`, `method`, `status` | every handled request |
| `nova_http_request_duration_seconds` | histogram | `app`, `route`, `method` | request latency |
| `nova_ingest_events_total` | counter | `app`, `encoding`, `outcome` | ingest write routes; `outcome` is `accepted` (2xx/3xx) or `rejected`. On the server app the classified routes are the capsule ZIP upload (`encoding=zip`) and the external score submission (`encoding=json`) |
| `nova_query_token_requests_total` | counter | `app`, `route` | `nova serve` only (`app="serve"`): plain HTTP requests refused because the `?token=` query parameter was their only credential (since v0.111.0), by route template (bounded). Refusals on the WebSockets are not counted; a request with an `Authorization: Bearer` header is never counted. See the [API reference](../api-reference.md#token-is-refused-on-plain-http-routes) |
| `nova_readyz_check_status` | gauge | `app`, `check` | 1 = passing (`ok`/`skipped`/`unknown`), 0 = failing or `degraded`; updated on each `/readyz` probe of the server app (`app="server"`) and of `nova serve` (`app="serve"`) |
| `nova_db_pool_in_use`, `nova_db_pool_size` | gauge | `app`, `pool` | **Sampled since v0.98.0 — but only when a pool exists.** Set `NOVAFABRIC_METADATA_DB_POOL=1` (ADR-0221, experimental, opt-in, Postgres only) and the metadata store's pool is read **at `/metrics` scrape time** (pull-based, no background sampler) into `pool="metadata"`. Without the opt-in — and always on SQLite, which has no pool — the store exposes no stats and the gauges stay unsampled rather than reporting a fabricated zero |

The spec also names a `nova_queue_depth` gauge; it is **planned** and not
registered yet.

### Privacy and cardinality rules (normative)

- The `route` label is always the registered **route template**
  (`/v0/runs/{id}`), never the raw request path; unmatched paths collapse to
  the single value `"unmatched"`.
- No tenant, workspace, or user identifiers ever appear in metric labels.
- Each app instance uses a dedicated Prometheus registry (never the global
  default), so embedding or repeated app construction cannot trip
  duplicate-timeseries errors.

### Access control

- **`nova server`:** `/metrics` requires the `reader` role by default
  (ADR-0182 D1). To scrape without credentials, set the operator exemption —
  `observability.metrics_exempt: true` in `server.yaml`, or
  `NOVAFABRIC_SERVER_METRICS_EXEMPT=1`. With
  `api_keys.enforce_workspace_binding` on, scrape with an API key that has no
  workspace binding: a bound key is refused (403).
- **`nova serve`:** `/metrics` sits behind the existing dashboard token.

### Scraping with Prometheus

With the exemption enabled (or a bearer credential configured), a minimal
scrape config:

```yaml
scrape_configs:
  - job_name: novafabric-server
    static_configs:
      - targets: ["nova-server.internal:7433"]
    # If /metrics stays role-gated, pass a token instead of exempting:
    # authorization:
    #   type: Bearer
    #   credentials_file: /etc/prometheus/nova-server.token
  - job_name: novafabric-serve
    static_configs:
      - targets: ["127.0.0.1:4321"]
    authorization:
      type: Bearer
      credentials_file: /etc/prometheus/nova-serve.token
```

**Grafana note.** Any Prometheus-backed Grafana works out of the box. Useful
starting panels: request rate by route
(`sum by (route) (rate(nova_http_requests_total[5m]))`), p95 latency
(`histogram_quantile(0.95, sum by (le, route) (rate(nova_http_request_duration_seconds_bucket[5m])))`),
429 pressure (`rate(nova_http_requests_total{status="429"}[5m])` — see the
[quotas & rate limits guide](quotas-and-rate-limits.md)), and the
`nova_readyz_check_status` gauges as a readiness stat row. NovaFabric does
not ship a packaged Grafana dashboard today.

## 5. Self-tracing (opt-in, default OFF)

**Status: experimental** (ADR-0182 D5). When enabled, the server app emits
**one OTLP/JSON span per HTTP request** into the deployment's *own* OTLP
trace ingest — by default the local serve app's `POST /api/otlp/v1/traces`
endpoint on `http://127.0.0.1:4321`. NovaFabric monitors itself with its own
flight recorder; spans never leave the deployment.

Enable via `server.yaml` (`~/.config/novafabric/server.yaml` or `--config`):

```yaml
observability:
  self_tracing: true
  # self_tracing_endpoint: http://127.0.0.1:4321/api/otlp/v1/traces  # the default
```

or environment: `NOVAFABRIC_SERVER_SELF_TRACING=1`
(+ `NOVAFABRIC_SERVER_SELF_TRACING_ENDPOINT` to override the target,
`NOVAFABRIC_SELF_TRACE_TOKEN` for the ingest's bearer token — a transport
credential only, never recorded in spans).

Guarantees, by construction:

- **No phone-home.** Non-loopback endpoint hosts are refused loudly at
  startup unless `NOVAFABRIC_SELF_TRACE_ALLOW_REMOTE=1` is set — and that
  override exists only for deployment-internal collectors.
- **Fail-open and non-blocking.** Spans go through a bounded in-process queue
  (default 1024) with a drop counter; a full queue or failed POST drops the
  batch and counts it — no retries, and request handling is never blocked or
  broken by tracing.
- **Attribute privacy.** Spans carry only the route template, method, status
  code, and timing. Never request bodies, auth headers, or tenant/workspace/
  user identifiers (normative).

Self-tracing is wired on the **server** app today; the serve app registers
`/livez`, `/readyz`, and `/metrics` but has no self-tracing switch yet.

## 6. Kubernetes probe example

```yaml
livenessProbe:
  httpGet: { path: /livez, port: 7433 }
  periodSeconds: 10
readinessProbe:
  httpGet: { path: /readyz, port: 7433 }
  periodSeconds: 10
```

The probe and metrics endpoints are **never rate-limited** when the ADR-0179
limiter is enabled — probes must not brown out with the API (see
[quotas & rate limits](quotas-and-rate-limits.md)).

---

## 7. Operational alerts (experimental, ADR-0192)

**Status: experimental** — first slice. NovaFabric can push an alert when a
condition an on-call human should hear about fires, instead of waiting for a
poll. The alert is an ordinary ADR-0137 lifecycle event from the new `ops.*`
family, carrying a first-class `severity` (`info | warning | critical`), and
rides the exact same emitter stack (hygiene scan, optional HMAC signing,
bounded-retry webhook delivery) — there is no second dispatcher.

Wired sources today: **`ops.quota.breached`** — emitted (severity `critical`) when a capsule write is rejected by an ADR-0179 hard storage quota,
and (severity `warning`) when an organization or workspace crosses its soft threshold — plus the
other five `ops.*` types, all now wired: `ops.rate_limit.sustained`
(`server/rate_limit.py`), `ops.policy.violation` (`registry/service.py`),
`ops.drift.detected` (`cli/drift.py`), `ops.seal.verify_failed` (`cli/verify.py`),
and `ops.backup.failed` (`cli/backup.py`).

Default **OFF**: with no `NOVA_ALERTS_*` configuration nothing is emitted or
sent — byte-identical to previous releases. Minimal opt-in:

```bash
export NOVA_ALERTS_WEBHOOK="https://alertgw.internal.example/nova"  # allowlist; NO default
export NOVA_ALERTS_MIN_SEVERITY="warning"    # per-endpoint minimum (positional list allowed)
export NOVA_ALERTS_DEDUP_WINDOW_S="300"      # ≤ 1 delivery per (endpoint, type, subject, window)
```

Alert-specific guarantees on top of the ADR-0137 fail-safe rules:

- **Dedup** — at most one delivery per (endpoint, event type, subject, window),
  held in a bounded in-process map (oldest evicted), so a flapping quota cannot
  page 400 times. Only a delivery that succeeded starts the window;
- **Retry after a failure** — a failed delivery holds that endpoint back for
  60 s (or the window, if shorter). The next emission of the alert after that
  sends it again, to the failed endpoints only. Nothing is queued: an alert that
  is not emitted again is not resent, and neither is one emitted while the
  failing delivery was still running. An email that the relay accepted for some
  recipients counts as delivered for the window;
- **Severity routing** — each endpoint declares a minimum severity;
- **Never blocks** — delivery runs off the request path; an unreachable
  endpoint never fails or slows the operation that raised the alert;
- **Auditable** — every delivery attempt appends one entry (endpoint id,
  event id, outcome, attempt count) to the hash-chained audit log
  (`NOVA_ALERTS_AUDIT_LOG`, default the house audit log). An endpoint that
  cannot render or send one event gets an `error` entry with `attempts: 0` and
  never stops delivery to the other endpoints. Line breaks in an email header
  (from a subject such as a drift metric name) are replaced by spaces, and
  `NOVA_ALERTS_DEDUP_MAX_ENTRIES` below 1 counts as 1. A `NOVA_ALERTS_DEDUP_WINDOW_S`
  that is negative or not a finite number is replaced by 300, with a warning; `0`
  turns the window off.

### Notification adapters (Slack / PagerDuty / email)

**Status: experimental** — the same alert can be *rendered* into a
provider-specific shape instead of the generic webhook JSON. Adapters are
**renderers, not integrations**: each takes the canonical event and produces
the target payload over the same delivery core — no OAuth, no account
management, no bundled MTA, and no hardcoded SaaS URL (even PagerDuty's Events
API endpoint is your config). Zero new dependencies.

Select the adapter per endpoint with `NOVA_ALERTS_ADAPTER`
(`webhook` | `slack` | `pagerduty` | `email`; default `webhook`, so unset
behavior is unchanged). One value applies to all endpoints; a comma-separated
list maps positionally to `NOVA_ALERTS_WEBHOOK`. An unknown value falls back to
`webhook` with a warning.

```bash
# Slack — incoming-webhook JSON (text + minimal blocks) to your webhook URL
export NOVA_ALERTS_WEBHOOK="https://hooks.slack.com/services/T000/B000/XXXX"
export NOVA_ALERTS_ADAPTER="slack"

# PagerDuty — Events API v2 (severity maps critical→critical, warning→warning,
# info→info); the endpoint URL and routing key are both your config
export NOVA_ALERTS_WEBHOOK="https://events.pagerduty.com/v2/enqueue"
export NOVA_ALERTS_ADAPTER="pagerduty"
export NOVA_ALERTS_PAGERDUTY_ROUTING_KEY="R0UT1NGK3Y"

# email — RFC 5322 via stdlib smtplib to your SMTP relay (no default relay)
export NOVA_ALERTS_WEBHOOK="smtp"          # a slot to position the endpoint; unused for email
export NOVA_ALERTS_ADAPTER="email"
export NOVA_ALERTS_SMTP_HOST="mail.internal.example"
export NOVA_ALERTS_SMTP_PORT="25"
export NOVA_ALERTS_EMAIL_FROM="novafabric@ops.example"
export NOVA_ALERTS_EMAIL_TO="oncall@ops.example"
```

### Dashboard read endpoint — `GET /api/alerts/recent`

**Status: experimental.** `nova serve` exposes recent alert activity for the
dashboard (shared-token auth, same as the other read routes):

```
GET /api/alerts/recent?limit=50        # limit 1..200, default 50
```

It returns the delivery audit trail (`alert.delivery` entries — endpoint,
outcome, attempts) **merged** with recent `ops.*` events from the durable
`events.jsonl` (emitted-but-maybe-undelivered ⇒ outcome `emitted`), newest
first and capped at `limit`. It is a bounded read (no capsule scans). A missing
audit log or events file yields an empty list, never a 500. A log that exists
but cannot be read (a directory, no read permission, an I/O error) answers 503
with `detail` `reading the alert audit log failed (details in the server log,
error ref …)` or `reading the events log failed (…)`, and no rows: an empty
list would say "no alerts" about a log nobody read. The dashboard's Alerts tab
shows that as a failed refresh. A malformed line inside a readable log is skipped
on its own and counted in `unreadable_lines`:

```json
{
  "alerts": [
    {
      "id": "…", "timestamp": "2026-07-17T12:00:00+00:00",
      "event_type": "ops.quota.breached", "severity": "critical",
      "subject": "quota:capsules", "outcome": "delivered",
      "endpoint_id": "webhook-1", "attempts": 1,
      "capsule_dir": null, "claimed_run_id": null, "first_divergence": null,
      "failed_run": null
    }
  ],
  "total": 1,
  "alerting_configured": true,
  "truncated": false,
  "unreadable_lines": 0
}
```

`alerting_configured` reflects whether a `NOVA_ALERTS_*` endpoint is configured for the
server. Built-in sources record no alert in a process without one, so with `false` an empty
`alerts` list does not mean nothing failed; the dashboard shows such counts as *unknown*.

Each request reads at most the last 8 MiB of each log (`MAX_ALERT_SCAN_BYTES`), as well as at
most `2 × limit` rows, so a poll never reads a whole large audit log. `truncated` is `true`
when a log's 8 MiB window ran out before that row cap was met: older alerts may exist that
this response did not read. For full history, export the audit log (`nova audit-log export`).

`unreadable_lines` counts the lines of both logs that were read and could not be parsed. Each
may have been an alert, so with a value above `0` the dashboard reads its counts as *at least N*
and marks the feed partial. The server log names the byte offset of each such line.

Three additive, nullable row fields feed the dashboard's triage panel (**experimental**, issue
#276); none is ever derived from `subject`. Today only `ops.seal.verify_failed` records them:

- `capsule_dir` — the directory `nova verify` found failing (absolute path on the host that ran
  it): the thing to re-verify. **Local only:** it is kept in the local `events.jsonl` and the
  `alert.delivery` audit details, so this token-protected endpoint and the dashboard show it,
  but it is stripped from every record sent off the host (`NOVA_EVENTS_WEBHOOK`, every
  `NOVA_ALERTS_*` endpoint), because the path can reveal a home directory and user name.
  External receivers get the seal's `capsule_id` instead; signed records are signed over the
  stripped body they receive. `ops.backup.failed` follows the same rule: the backup set's
  full path is in the local-only `target_path`, while `target` and the subject (`backup:<name>`)
  carry only its final component, and `reason` has that path and the home directory shortened.
- `claimed_run_id` — the run id **named by the failed capsule's own `capsule.yaml`, which the
  failed seal does not vouch for**. A tampered capsule can name any run: treat it as an
  unverified claim and verify independently. Only a plain ref is kept (`[A-Za-z0-9._:@-]`, at
  most 200 characters, never only dots), so the value cannot address another API path.
- `first_divergence` — `{path, reason, stream, divergent_files}`: the first evidence file that
  no longer matches the seal (file granularity).

These three ride in the event `payload` and, for delivered alerts, in the `alert.delivery` audit
entry's details (`capsule_dir` locally only, as above). Alerts raised before this change carry
none of them.

A fourth additive field, `failed_run`, is not recorded with the alert: the server works it out for
each answer. It is `null` when the alert has no `capsule_dir`, otherwise `{state, run_id}`. With
`held`, `GET /api/runs/{run_id}` serves exactly that directory; it is matched by its place in the
capsule store, not by its `capsule.yaml`, and describes the directory now. For `missing`,
`outside_store`, `not_linkable` (a link, or a name that is not a plain run id) and `unreadable`,
`run_id` is `null`. A server without this field does not look the directory up.

Decision record: [ADR-0192 — Alerting & notification bus](../decisions.md). The
full variable reference and normative semantics are in the maintainers' internal
design notes, which are not published.

---

## 8. Object store: capsules waiting for a signature (experimental)

**Status: experimental, opt-in, library only.** When NovaSeal cannot sign during
`ObjectCapsuleStore.put_capsule()`, the capsule is uploaded, parked in the local
SQLite WAL and returned as `PENDING_SIGNATURE`. It stays out of `list_capsules()`
and `get_capsule()` until a drain signs it and appends its chain commit. No
NovaFabric command or service constructs an `ObjectCapsuleStore` today, so
nothing drains the WAL for you: the code that builds the store starts the
drainer.

```python
store = ObjectCapsuleStore(adapter, novaseal_client, wal)
store.start_wal_drainer(interval_s=30.0, max_per_tick=100, max_backoff_s=600.0)
...
store.stop_wal_drainer(timeout=5.0)   # True once the thread has exited
```

The drainer is one daemon thread. Its first tick runs at once, so rows left by an
earlier process get one attempt without the constructor waiting on NovaSeal. Each
tick tries at most `max_per_tick` rows and ends early at the first "NovaSeal
unavailable", after two rows in a row for which the object store gave no answer,
or at a failed write to the WAL. After a tick that tried rows and drained none,
the wait grows exponentially, with random jitter, from `interval_s` up to
`max_backoff_s`; a tick that drains a row resets it. A second
`start_wal_drainer()` while one runs raises `WalDrainerAlreadyRunning`.
`drain_wal(limit=N)` still drains by hand, and two drains on one store never
overlap.

Ticks and `drain_wal(limit=N)` work through the pending rows in rounds: a round
covers the rows that were waiting when it began, and the next one starts again at
the oldest. So rows that keep failing do not hold back the others, and newly
arriving rows do not keep a failed row from being retried. `drain_wal()` without a limit tries every row, oldest first. After a
failure, capsules can therefore be committed in another order than they were
uploaded. Many rows with no answer in one block (one jurisdiction's backend down,
for example) are passed two per tick.

A drain reads each uploaded object back before signing it. Whether a failed row
counts an attempt, and is dead-lettered after `max_wal_attempts`, depends on the
error:

| Failure | Counted |
|---|---|
| NovaSeal does not sign | no |
| An error of the S3, Azure or GCS client or its HTTP layer: network, timeout, throttling, 5xx, refused access or login, missing bucket | no |
| Any other operating-system error (including a missing local key file or login token file), a WAL database error, a rejected upload checksum, an Object Lock that cannot be applied or read back, a chain commit conflict | no |
| The object is gone (S3 `NoSuchKey`, Azure `BlobNotFound`, GCS "No such object") or its bytes are not the ones uploaded | yes |
| AWS KMS rejects the wrapped data key (`InvalidCiphertextException`) | yes |
| Everything else: a `novaseal.json` at the capsule's key that is not a seal of it, a damaged chain, a shredded or undecryptable object (including with a wrong or malformed local key file) | yes |

An error that wraps another is judged by the outermost one in its chain of causes
that the table names; the last line is for chains where none is named. A row that
is not counted stays pending for as long as the error lasts, so it shows as a growing
oldest-pending age, not as a dead-lettered row. This includes errors that will not
go away by themselves, such as access denied to one object, or a damaged wrapped
key under Azure Key Vault or GCP KMS. `put_capsule()` raises
`CapsuleIntegrityError` when what is already at the key is not the capsule or its
seal, and `WormPolicyViolation` when the retention lock of either cannot be
confirmed. A drain leaves a row with an unconfirmed lock pending, uncounted. On
Azure Blob with only a container-level immutability policy, set
`container_policy_retention=True` on the adapter
([developer guide](../developer-guide.md)); pending rows then drain.

The NovaSeal leaf of a row is saved in the WAL before anything is committed, and
used again, so a failing upload or commit does not sign the row again. With a
`NovaSeal` signer, a saved leaf is dropped, and the row signed again, when the
signing certificate changed or the Merkle log no longer holds that leaf (another
log, or one restored from a backup). A `novaseal.json` already uploaded is never
replaced, so it keeps the signature it was written with, as after `put_capsule()`. A failed
WAL write ends the pass. A leaf that the WAL did not take is kept in memory, so the
same store object does not sign that row again, and a row that was committed but
could not be marked is found in the chain and not committed again.

A dead-lettered row is not retried and is no longer in the pending count. List
such rows, repair the cause, and requeue them; their attempts start again at zero.
A requeued capsule that the chain already lists, because it was stored again, is
not committed twice. No `nova` command does this:

```python
store.dead_lettered_count()
store.dead_lettered_entries()      # [(row_id, WalEntry), ...]
store.requeue_dead_lettered()      # or requeue_dead_lettered(row_id)
store.drain_wal()
```

Earlier releases counted store errors too, so a WAL written by one of them can
hold rows that an outage dead-lettered; requeueing recovers them.

`store.pending_signature_count()` and `store.oldest_pending_age_s()` read the
backlog from the WAL. To scrape them, register the gauges on a Prometheus registry
your process owns (needs `prometheus-client`, in the `[server]` extra); a third
gauge counts the dead-lettered rows:

```python
from prometheus_client import CollectorRegistry
from novafabric.object_capsule_store import register_wal_signature_gauges

registry = CollectorRegistry()
register_wal_signature_gauges(store, registry)
```

| Metric | Type | Notes |
|---|---|---|
| `nova_object_store_pending_signatures` | gauge | capsules waiting in the WAL; read at scrape time; NaN if the WAL cannot be read |
| `nova_object_store_oldest_pending_signature_seconds` | gauge | age of the oldest waiting capsule; 0 when none; NaN if the WAL cannot be read |
| `nova_object_store_dead_lettered_signatures` | gauge | rows no longer retried until requeued; NaN if the WAL cannot be read |

These gauges are not on the `nova server` or `nova serve` `/metrics` endpoint,
because neither process hosts the store. NovaFabric ships no alert rules; a
sample:

```yaml
- alert: NovaObjectStoreSignaturesPending
  expr: nova_object_store_pending_signatures > 0
  for: 5m
  annotations:
    summary: "Capsules have waited more than 5 minutes for a NovaSeal signature"
```

---

## See also

- [Quotas & rate limits](quotas-and-rate-limits.md) — the 429 surface these
  metrics make visible
- [Server admin guide](server-admin-guide.md) — auth, roles, and tokens used
  to gate `/metrics` and `/v0/version`
- [Server deployment](server-deployment.md) — deployment topologies
- [ADR-0182](../decisions.md) — the
  decision record
