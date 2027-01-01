# Server Administration Guide (multi-user `nova server`)

This guide is for the administrator of a shared, multi-user NovaFabric
deployment — the `nova server` REST API (`/v0`), not the single-operator
`nova serve` dashboard. It covers identity, roles, tenancy, and audit
administration. For installation and deployment topologies see the
[Server Deployment Guide](server-deployment.md); this guide does not repeat it.

Everything below is labelled per the docs honesty rule: **works today**,
**experimental**, **planned**, or **future design**.

> **The two servers, in one line:** `nova server` is the team/API surface
> (OIDC, RBAC, `/v0`); `nova serve` is the localhost dashboard (single shared
> token). See [`docs/api-reference.md`](../api-reference.md) for the full
> disambiguation table.

---

## 1. Enabling server mode

**Status: experimental** (v0.7+,
[ADR-0017](../decisions.md),
[ADR-0029](../decisions.md)).

```bash
pip install 'novafabric[server]'
nova server start                       # 127.0.0.1:7433 by default
nova server start --host 0.0.0.0 --port 8080
```

Configuration lives in `~/.config/novafabric/server.yaml`; only `--config <path>`
points the server at another file (for example `/etc/novafabric/server.yaml`).
`NOVAFABRIC_SERVER_*` environment variables override individual settings, and are held to the
same bounds as the YAML keys: an out-of-range value (`NOVAFABRIC_SERVER_PORT=99999`,
`NOVAFABRIC_SERVER_INGEST_MAX_CONCURRENT_UNPACK=0`) makes `nova server start` exit `2` with
`Invalid server config`, naming the field. A boolean override (`NOVA_TLS_ENABLED` included) must
be `1`/`true`/`yes`/`on` or `0`/`false`/`no`/`off`; any other value stops the server. Secrets
are **environment-only** and stripped from YAML: `NOVAFABRIC_POSTGRES_DSN`,
`NOVAFABRIC_OFFLINE_KEY_PATH`, `NOVAFABRIC_SCIM_TOKEN` and `NOVAFABRIC_SERVER_TOKEN`
(`server/config.py::load_config`). A key no setting reads — a misspelling such as `rate_limit:`
for `rate_limits:`, or `oidc.issuer_ur` — is ignored, so its setting stays at the default; the
loader logs a warning naming every such key path (never its value), and one for each secret key
found in the YAML, and `nova doctor` server preflight reports them as `WARN`. A future release
may refuse unknown keys. Under `tls`, `step_up` and `api_keys` this is already so: an unknown key
stops the server and the message names it and the closest valid key. So does a top-level key one
slip away from one of those three names (`tsl`, `stepup`, `api_key`), and one of those blocks, or a
key in it, given twice (YAML keeps only the last). Any other repeated key is a warning.

**A protection that reads as on but is not** (works today). `nova server start`, its `--workers`
processes and `nova doctor --check-server` apply the same checks:

| Setting | Result |
|---|---|
| `tls.cert_path` / `tls.key_path` (or `NOVA_TLS_CERT_PATH` / `NOVA_TLS_KEY_PATH`) without `tls.enabled` | refused, exit `2`: the listener would serve plain HTTP |
| `step_up.max_age_seconds` without `step_up.enabled` | refused, exit `2` |
| an unknown variable that starts with `NOVA_TLS_`, `NOVAFABRIC_SERVER_TLS_`, `NOVAFABRIC_SERVER_STEP_UP_` or `NOVAFABRIC_SERVER_API_KEYS_`, or is one slip from a real one (`NOVAFABRIC_SERVER_STEPUP_ENABLED`) | refused, exit `2`, naming the closest variable |
| any other unknown `NOVAFABRIC_SERVER_*` variable | warning |
| `rate_limits` settings or quotas without `rate_limits.enabled` | warning |
| the server token file, the `NOVAFABRIC_OFFLINE_KEY_PATH` private key or the `NOVAFABRIC_WEBHOOKS_KEK_PATH` file open to group or others; the registry database too, once it holds a webhook | warning (`FAIL` in `nova doctor`) |
| `NOVA_API_KEY_ROTATE_OVERLAP_S` that is not a whole number from 0 to 3153600000 (100 years) | warning at start; a rotation is refused, so the old key does not stay valid for the default 24 hours |

The variables Kubernetes sets in a pod for each Service of its namespace are not settings and are
skipped. For a Service called `nova-tls` they are `NOVA_TLS_PORT=tcp://…`, `NOVA_TLS_SERVICE_HOST`,
`NOVA_TLS_SERVICE_PORT…` and `NOVA_TLS_PORT_443_TCP…`. A Service called `novafabric-server` sets
`NOVAFABRIC_SERVER_PORT=tcp://…`: the server then keeps the port of its file, or the default.

A TLS path that is `null` or has no value (`cert_path:`) counts as not set. Write `enabled: false` to keep a block's settings with the protection off. See [Server Deployment Guide — Scenario 2](server-deployment.md) for the
Postgres backend and migration from SQLite.

> **Local auth (ADR-0184, experimental — shipped 2026-07-16).** With OIDC
> disabled, the server requires an auto-generated local bearer token (printed
> at startup only when stderr is a terminal; otherwise its fingerprint, ADR-0263;
> stored at `$NOVAFABRIC_HOME/.server-token` mode 0600, pinnable via
> `NOVAFABRIC_SERVER_TOKEN`). The old anonymous-admin behavior needs the
> explicit `--insecure-no-auth` opt-out and refuses non-loopback binds
> without `--i-know-this-is-public`
> ([ADR-0184](../decisions.md)). Each insecure start logs a warning **and**
> appends a `server.insecure_no_auth` entry (bind host, port, loopback,
> public-bind confirmation) to the hash-chained audit log at
> `NOVAFABRIC_AUDIT_LOG_PATH` (default `$XDG_DATA_HOME/novafabric/audit.jsonl`, else
> `~/.local/share/novafabric/audit.jsonl`; `NOVAFABRIC_HOME` does not move it — set the
> variable explicitly to put the log on a data volume).
> If the entry cannot be written the server refuses to start in insecure mode.

## 2. Identity backends

| Backend | Status | Notes |
|---|---|---|
| OIDC (JWT Bearer + JWKS) | **experimental** | The primary team backend. Setup: [Server Deployment Guide — Scenario 3](server-deployment.md). JWKS cache flush: `nova server flush-jwks-cache`. [ADR-0018](../decisions.md) |
| Offline ed25519 tokens | **experimental** | Air-gapped/CI/SLURM machine identity without an IdP. `nova server issue-token --subject worker-01 --roles reader,writer --expires-in 30d`; revoke a token on the server with `POST /v0/admin/offline-tokens/{jti}/revoke` (admin; optional body `{"reason": "…"}`; idempotent; audited as `revoke_offline_token`) — the server checks its registry on every offline-token request, even when it holds only the `.pub`, and refuses the token if that store cannot be read. `nova server revoke-token <jti> --server URL` calls that route; without `--server` it only marks `<key-stem>-tokens.db` beside the key on the host where it runs, which a server elsewhere never reads. |
| SCIM 2.0 provisioning | **experimental** | Off by default (endpoints 404). Enable with `NOVAFABRIC_SERVER_SCIM_ENABLED=1` **and** `NOVAFABRIC_SCIM_TOKEN`. `/scim/v2/*` per RFC 7644; all provisioning actions land in the append-only `scim_audit_events` table. [ADR-0139](../decisions.md) |
| SAML 2.0 SSO | **experimental, opt-in** | SP metadata via `nova server saml-metadata`. `POST /v0/auth/saml/acs` consumes assertions only when `saml.experimental_acs_enabled: true` is set in `server.yaml` **and** `novafabric[saml]` (signxml + lxml, cleared the license gate in v0.73.0) is installed; otherwise it returns **501**. Even then a verified assertion is answered **501** `saml_session_unavailable`: the server cannot yet issue a session for a SAML login. NovaFabric never skips assertion signature verification. A Security-Architect review remains a pre-production blocking condition ([ADR-0138](../decisions.md) §D5). |
| Device-grant demo flow | **off by default (endpoints 404)** | The RFC 8628 `/v0/auth/device/code\|token\|approve` flow is local/testing scaffolding whose HS256 tokens the real verifier never honours; `/approve` is unauthenticated. It stays unmounted unless you set `NOVAFABRIC_SERVER_DEMO_DEVICE_GRANT=1`. **Never enable it in production** — use OIDC or offline tokens instead. [ADR-0198](../decisions.md) |

## 3. Roles and authorization

**Status: experimental.**

[ADR-0018](../decisions.md) defines six built-in roles.
Four are enforced as route-level checks:

| Role | Grants |
|---|---|
| `reader` | Read access to runs, capsules, lineage |
| `writer` | `reader` + create/ingest |
| `admin` | Everything, including role management |
| `auditor` | Orthogonal — audit trails and evidence only; cannot write |

The hierarchy is `reader < writer < admin`; `admin` satisfies every check;
`auditor` satisfies only auditor checks. The remaining two roles —
`promoter` and `approver` — implement separation of duties in the
maker-checker promotion and NovaSeal approval flows
([ADR-0058](../decisions.md)); the same
identity can never serve as both maker and checker for one proposal.

Assigning roles (either surface writes the same `role_assignments` table):

```bash
nova server assign-role alice@example.com writer
# or over HTTP (admin-gated):
#   GET/POST /v0/admin/roles, DELETE /v0/admin/roles/{subject}/{role}
```

⚠ A `role_assignments` row is consulted only once the workspace/org model is in
use (a scoped membership or service account exists). In a stock deployment it
grants nothing: `assign-role` then warns `this assignment is not in force` on
stderr and `GET /v0/admin/roles` reports `effective_now: false`. Carry the role
in the token instead (OIDC `nova_roles`/`roles` claim, or `issue-token --roles`).

The role and API key commands change the registry the server config names. For a
server started with `--config`, give them the same `--config`
([which registry](../cli-reference.md#which-registry-the-nova-server-admin-commands-change)).

**Experimental:** org/workspace-scoped role bindings and named service accounts
(`/v0/orgs`, `/v0/workspaces`, `/v0/service-accounts`) —
[ADR-0178](../decisions.md). The `name` of a new organization or workspace that shows
nothing, or holds one of the characters that are refused, is a `422`
([what a name may hold](./server-deployment.md)); one that is stored already can be read
and deleted.
Creating the first membership or service account is
what switches `role_assignments` rows on.

What a binding grants, when a credential's own roles fall short:

- A **global** `role_assignments` row grants its role everywhere.
- A **workspace or org membership** grants its role in full only on that
  workspace's own routes (`/v0/workspaces/{ws_id}/…`): a workspace `admin` can
  manage that workspace's memberships, not another's. On every other route a
  membership grants at most `writer` — enough for the data plane (the capsule store
  is not partitioned by workspace), never server-wide `admin`: a workspace admin
  cannot mint API keys, create orgs or assign global roles.
- A credential that carries **its own role set** — an API key, or an offline token
  issued with `--roles` — gets exactly those roles and never its owner's bindings,
  so a least-privilege key stays least-privilege. A role-less service-account token
  takes its roles from its bindings.
- **SCIM:** a user who is `active: false` gets no role from any mapped group, even
  when the IdP adds them to one; reactivation restores the roles of their groups.
  A group change that takes a role away revokes it before it saves the group, so a
  request that fails part way can be sent again. Some of the members it removes may
  already have lost the role while the group still lists them.

### Replays at once

**Status: experimental.** Each running replay holds its run in memory, so one server process runs
at most `replays.max_concurrent` of them at a time. While that many are running, `POST /v0/replays`
answers `503 server_busy` with `Retry-After` and creates no job. With several workers, each has its
own limit. A cancelled replay keeps its place until its work ends (for a run command, up to
10 minutes).

```yaml
replays:
  max_concurrent: 16   # 1-256; env NOVAFABRIC_SERVER_REPLAYS_MAX_CONCURRENT
```

### Replays that run the capsule's command

**Status: experimental.** A `mocked` replay runs the command recorded in the
capsule. Through `POST /v0/replays` that means on the server host, and any
`writer` can upload a capsule. It is therefore refused with `403 server_execution_disabled` by default. To allow it:

```yaml
replays:
  allow_mocked: true   # env NOVAFABRIC_SERVER_REPLAYS_ALLOW_MOCKED
```

With the setting on, `mocked` still needs the `admin` role (`403 forbidden`
otherwise). The command runs under bubblewrap (`bwrap`, ADR-0322): no network beyond
its own loopback, a read-only host file system (file permissions and timestamps
included), writes only in two directories made for that job, both outside the
capsule store and removed when the job ends (an empty working directory and a temporary
directory for the replay's own files), and reads only what its program needs. The server's working directory and the capsule's
recorded one are not used, so a command that reads or writes files by a relative path
does not find them, and the files it writes are discarded.

**Masking.** A server replay uses the server's own `.novafabric/masking.yaml`
(experimental, ADR-0135), read from the directory you started the server in, and never
takes one from a capsule or a request. Its maskers run in the server process and mask the
replay capsule and result. A config that cannot be loaded ends the job `aborted`
(`MaskingPipelineError`) before the command runs; the job's readers get that fact only,
and the server log says which file or module failed. An upload whose `run_id` is
`.novafabric` is refused, so that a capsule store used as the server's directory cannot
receive a configuration.

**What a server replay can read.** The sandbox does not show the host's file system. It
holds only:

- the server's own Python installation (the `bin`, `lib`, `lib64` and `pyvenv.cfg` of
  its virtual environment and of the interpreter under it) and the `novafabric` package;
- system programs and libraries: `/usr/bin`, `/usr/sbin`, `/usr/lib*`, `/usr/libexec`,
  `/usr/local/bin`, `/usr/local/lib*`, `/bin`, `/sbin`, `/lib*`;
- `/usr/share/zoneinfo`, `/etc/localtime`, `/etc/alternatives`, `/etc/ld.so.cache`,
  `/etc/ld.so.conf`, `/etc/ld.so.conf.d`, `/etc/hosts` and `/etc/nsswitch.conf`;
- the job's two directories, a new `/dev` and `/proc`, and empty temporary directories.

The capsule store, the server's home, working, state and configuration directories, key
files, `/etc/passwd` and everything else are not there. **Do not keep anything private
inside the directories listed above**: a command can read it. Where the capsule store,
`~/.novafabric`, `~/.config/novafabric`, the server's working directory or a path named
by a `NOVAFABRIC_*` variable lies inside one of them, the replay is refused (`check:
readable-path`; the server log names the path). A file the server is given only by its
YAML file or a command-line option is not checked. So a recorded command that needs a
program or library from anywhere else does not work in a server replay: another virtual
or Conda environment, `/opt`, `/srv`, `/nix`, an `LD_LIBRARY_PATH` outside the list, or
data under the rest of `/usr/share` or `/etc` (certificates included). Run it with
`nova replay`.

**What environment it gets.** Not the server's. The command receives only these
variables of the server process, where they are set: `PATH`, `LANG`, `LANGUAGE`,
`LC_ALL`, `LC_COLLATE`, `LC_CTYPE`, `LC_MESSAGES`, `LC_MONETARY`, `LC_NUMERIC`,
`LC_TIME`, `TZ`, `LD_LIBRARY_PATH` and `PYTHONPATH` (keep nothing secret in them).
`HOME` is the job's working directory, and the replay adds its own
`NOVAFABRIC_REPLAY_*` variables (and `PYTHONUSERBASE` where `novafabric` is installed
per user). Nothing in the capsule or the request adds to the list, and there is no
setting that does. The replay capsule's `env.lock` records from that list, not from
the server's environment, and names no project lock file. So API keys, database addresses, proxy settings and other
`NOVAFABRIC_*` settings (a URL registry included) do not reach the command. Recorded
model calls are still answered from the capsule, but a program that refuses to start
without a key or another variable of its own fails in a server replay; run it with
`nova replay`.

**bubblewrap is required.** Where it cannot start, the replay ends `aborted` with
`error.type: HermeticUnavailable` and the command does not run. The **job** of any aborted
replay reads `status: failed`, with the same reason in `error`, and its event stream ends with
`failed` (experimental); a replay that ran and reports `failure` still reads `completed`.
Landlock is not used
instead, because it does not block metadata changes, and there is no opt-out. The
server host needs `bwrap` on the server's `PATH` and permission to create
unprivileged user namespaces. **Neither shipped deployment provides this as it is:**

- the server container image does not include bubblewrap, and container runtimes'
  default seccomp profiles (the Helm chart uses `RuntimeDefault`) commonly deny the
  namespaces it needs;
- the Ansible role's `novafabric.service` sets `RestrictNamespaces=yes` and
  `SystemCallFilter=@system-service`, which are expected to stop `bwrap` starting;
- Ubuntu 23.10 and later restrict unprivileged user namespaces with AppArmor (see
  [Hermetic replay](../architecture/replay-modes.md#hermetic-replay---hermetic-experimental-adr-0322)).

Relaxing any of these weakens the host's or the service's hardening; decide that
deliberately. The server's own file checks read only the
job's working directory, so a recorded file anywhere else is reported as not compared.
`forensic` and `dry_run` run nothing and keep
needing `writer` (`dry_run` does not check for bubblewrap). In every mode the server
reads no entry file a capsule names: an adapter capsule started as a script or module
is refused (`entry_not_verifiable`). To replay without giving the server this power,
run `nova replay` where the command may run. A mocked replay also looks into the launched
program only where the sandboxed command may read it.

### Long-lived streams re-check the credential

**Status: experimental.** `GET /v0/replays/{replay_id}/events` (Server-Sent Events)
stays open after the request was authenticated. The server therefore repeats the
whole check (the credential and the `reader` role) every 15 seconds and ends the
stream when a new request would be refused: a revoked or expired API key, a revoked
or expired token, a disabled service account, a de-provisioned user or a lost role.
A successful write on the API-key, offline-token, role, organisation, workspace,
service-account or SCIM routes of the same server process makes open streams check at
once. Only that process is told. **With more than one worker (or replica), a change
made through another one is caught only at the next interval: up to 15 seconds by
default** (see the upper limit below). The same holds for a change made by the CLI or directly in the store (for
example an organisation-level membership, which has no REST route). Set the interval
with `NOVA_SERVE_STREAM_RECHECK_SECONDS` (more than 0; a larger value than 30 is
lowered to 30, and a value that is not a positive number means 15), the same variable
`nova serve` uses. The re-check reads the registry database, so it runs off the event loop
that serves other requests, and it has a time limit of 5 seconds: a re-check that does not
answer in time is treated as a failed one, and the stream ends (the server logs "re-check
timed out"). At most 4 re-check threads exist at once, including ones whose read has not
returned; a re-check that finds them all busy waits for one within the same 5 seconds, and
is treated the same way if none comes free.

**How long taking access away can take.** An open stream ends within one interval plus 10
seconds (twice the time limit): 25 seconds at the default interval, 40 at the longest. The
extra time covers a re-check that was already running when access was taken away. With a
registry database that answers promptly, expect about the interval, or at once for a write
made through the same process.

## 4. Tenancy and isolation

**Status: experimental** (Postgres backend only).

**`nova server` does not fill these tables today.** `POST /v0/capsules` registers a
run only when the caller carries a tenant, and no credential the server accepts
(local token, API key, offline token, OIDC token) carries one, so an upload adds no
row. Row-level security protects rows written through the metadata store; it does
not limit which capsules a REST caller can list or read. Run `nova server` for a
single tenant. Where the server should take the tenant from is not decided
([ADR-0271](../decisions.md), proposed).

With the Postgres metadata store, tenant isolation is enforced **in the
database**, not in application code: `FORCE ROW LEVEL SECURITY` with a
`tenant_isolation` policy on `runs`, `capsules`, `signatures`, and
`retention_policies`, a per-transaction `SET LOCAL app.current_tenant_id`
(safe under pgBouncer transaction pooling), and a split between the
`novafabric_app` role (no `BYPASSRLS`) and `novafabric_migrator`
([ADR-0040](../decisions.md),
[ADR-0052](../decisions.md)).
The policy holds only when the server connects as a role that is neither a
superuser nor `BYPASSRLS`. A Postgres superuser bypasses row-level security even
under `FORCE`, so never point `NOVAFABRIC_METADATA_DSN` at a superuser. **The
database user of the bundled Compose stack and Helm chart is a superuser, so
row-level security is not enforced there.** `novafabric_app` is `NOLOGIN`, so you
cannot connect as it directly. Create your own login role that owns the tables,
as in the [Cluster-Scale Migration Guide §1.1–§1.2](cluster-scale-migration.md#11-start-postgres-and-create-a-restricted-role):
the server alters the tenant tables when it first uses them. The app
role is granted `SELECT, INSERT, UPDATE` on the tenant tables. Capsule deletion
(`DELETE /v0/capsules/{run_id}`, `POST /v0/capsules/bulk-delete`) also needs `DELETE` on
`runs`, `capsules` and `signatures`, which migration `v005` grants — run
`nova db upgrade --backend postgres` after upgrading.
A CI gate (`.github/workflows/metadata_store_security_gate.yml`) re-proves
cross-tenant isolation on every pull request and push to `main` that touches
`src/novafabric/metadata_store/`, its tests, `pyproject.toml` or `uv.lock`
(path-filtered, plus manual dispatch).

Row-level isolation keys on a single flat `tenant_id`. The organization /
workspace layer of [ADR-0178](../decisions.md) (**experimental**, §3) is
registry-tier scoping only: it does not change the RLS key, and the capsule
store is **not** partitioned by organization — `nova server start` refuses to
run more than one organization unless you pass
`--i-accept-shared-capsule-store` (`NOVAFABRIC_SERVER_I_ACCEPT_SHARED_CAPSULE_STORE=1`).
A running server applies the same rule: without that flag, `POST /v0/orgs` for a
second organization is refused with `409 shared_capsule_store_not_acknowledged`, so a
server never gains an organization it would refuse to restart with.

## 5. Audit trails

**Status:** the hash-chained log works today; server mode and the SCIM, retention,
ledger and seal-log trails are **experimental**. The chain is unkeyed: it shows
accidental or partial edits, not a rewrite by someone who can write the file. To detect
that, ship the log to a system that account cannot write; `nova ledger` (experimental) anchors a
capsule's event streams, not these logs.

- Hash-chained append-only audit log; domain trails for SCIM
  (`scim_audit_events`), tokens (`token_audit`), SAML (redacted records), and
  retention decisions ("deletion is evidence", [ADR-0134](../decisions.md)).
- `nova audit …` maps capsule evidence to regulatory controls;
  `nova ledger anchor|verify|status` runs the adversary-anchored
  accountability ledger ([ADR-0094](../decisions.md));
  `nova seal log …` operates the Merkle log.
- Give compliance staff the `auditor` role — read-only by construction.

## 6. API behavior an admin should know

- **Versioning:** all resource routes sit under `/v0`; the canonical contract
  is [`api/openapi.yaml`](../../api/openapi.yaml). The deprecation/sunset
  policy of [ADR-0188](../decisions.md) is **experimental**: the
  `Deprecation`/`Sunset`/`Link` header mechanism and the removal gate ship
  (`server/deprecation.py`, `server/deprecation_gate.py`), and no `/v0`
  endpoint is deprecated today — the register in
  [`docs/api-reference.md`](../api-reference.md) is empty.
- **Ids in requests are names, never paths** (**works today**): a `run_id`
  in a request (`POST /v0/evidence`, `POST /v0/replays`, `GET|DELETE
  /v0/capsules/{run_id}`) and a `run_id`/`parent_run_id` in an uploaded
  `capsule.yaml` must be one path segment: no `/`, `\`, `..`, NUL or other
  control character, not absolute, at most 255 bytes, else **400**. An entry of
  the capsule store that is a symbolic link is refused with **400** by the read,
  evidence and replay routes, not followed. `POST /v0/evidence` writes the bundle only to
  `<evidence dir>/<run_id>.zip` (`NOVAFABRIC_EVIDENCE_DIR`, default
  `$NOVAFABRIC_HOME/evidence`), written to a new file and renamed into place, and
  returns the file name as `bundle_path` (the full path only to an `admin`, so a `writer` or
  `auditor` is never told where the server keeps its bundles). When that directory is inside a sealed
  capsule the request answers **409** `sealed_capsule` and writes nothing
  (**works today**). A request that names an `output_path` is
  refused with **400**: before v0.107.0 a `writer` used it to overwrite any file
  the server could write (review server-01). The signing key the server creates on
  first export (`$NOVAFABRIC_HOME/keys/signing_key.pem`) is written mode `0600`.
- **Pagination:** cursor-based, default 50 / max 500 per page (**works
  today**). `GET /v0/capsules` and `GET /v0/assets` now serve **keyset**
  cursors — see 6a (**experimental**).
- **Rate limiting/quotas:** **experimental, default off** — in-process rate
  limiting + storage quotas ([ADR-0179](../decisions.md)),
  plus per-workspace usage metering, `GET /v0/usage` reporting,
  per-workspace budgets, and the `nova server usage reconcile|export`
  drift-reconciliation / chargeback-export CLI
  ([ADR-0208](../decisions.md)).
  See [Quotas & rate limits](quotas-and-rate-limits.md); with the master
  switch off (the default), plan capacity accordingly.
- **Health and self-observability** (**experimental**,
  [ADR-0182](../decisions.md)): `GET /health` and `GET /livez` (unauthenticated
  liveness), `GET /readyz` (database and migration-head checks, which give 503, and disk-space and
  writable-storage checks, which only report `degraded`; its
  `object_store` check always reports `skipped`, because no object-store check is
  wired into the probe, also with the S3 capsule store configured), `GET /v0/version` (`reader` role) and
  Prometheus `GET /metrics` (`reader` role unless `observability.metrics_exempt:
  true`; needs `prometheus-client` from the `[server]` extra). `/health`,
  `/livez`, `/readyz` and `/metrics` are exempt from rate limiting;
  `/v0/version` is not (it is a `read`-class route). For deeper diagnostics
  use `nova doctor` (add `--check-storage` for schema/migration state).

### 6a. Bulk capsule operations + keyset pagination (experimental, ADR-0206)

**Status: experimental** — shipped by
[ADR-0206](../decisions.md). The normative contract is
specified in the maintainers' internal design notes and is not published.

**Ingest indexing failures (experimental):** after a capsule ZIP has been
published, metadata registration and the runs-cache update are best-effort.
Metadata registration is skipped for every credential the server accepts today
([§4](#4-tenancy-and-isolation)).
Failure does **not** roll back a valid upload. Server logs now emit
`capsule_metadata_index_failed` or `capsule_runs_cache_index_failed` with the
run ID and exception *type* (never exception text, tokens or SQL). A
runs-cache miss is repaired by the next `GET /v0/capsules` list-time
reconciliation; a MetadataStore registration failure is **not** repaired by
that SQLite reconciliation and requires investigation of the configured
MetadataStore and an explicit rebuild/re-registration process. Do not treat
HTTP 201 as proof that all derived indexes were updated successfully.

**Keyset pagination on `GET /v0/capsules`:**

- List order is pinned to `created_at DESC, run_id DESC`; `next_cursor` is
  an opaque v1 keyset cursor — pass it back verbatim. Page requests are
  O(page) against a derived runs-cache index (lazily backfilled from the
  capsule directory, which stays the source of truth) instead of re-parsing
  every `capsule.yaml`.
- When the index cannot be written (another worker holds its lock for more than
  5 seconds, or the disk is full or read-only), the list still answers, with every
  stored capsule and the right `total`: the request brings a private copy of the
  index up to date in memory. It is slower, and the log says
  `capsule_list_index_not_written`. If the index cannot be read either, every
  manifest is read, and the log adds `capsule_list_index_not_read`.
- List requests that arrive together at one server process share one update of the
  index, and uploads take turns writing their row of it. The first list on a new or
  deleted index reads every capsule, and the requests that arrive meanwhile wait
  for it.
- `total` appears on first-page (and legacy-cursor) responses only; cursor
  pages omit it by design.
- A corrupted/tampered cursor is now a **400 `invalid_cursor`** — it no
  longer silently restarts from the first page.
- Legacy `{"offset": N}` cursors still work for one deprecation cycle
  (ADR-0188); those responses carry `Deprecation: true`. Set
  `pagination.legacy_offset_cursors: false` (a top-level `pagination:` block in `server.yaml`)
  (`NOVAFABRIC_SERVER_PAGINATION_LEGACY_OFFSET_CURSORS=false`) to refuse
  them early.

**Keyset pagination on `GET /v0/assets`** (experimental, ADR-0206 P2) — same
cursor format and rules as above: order `created_at DESC, id DESC`, seek in
the registry SQL (`spec_json` is never read for a list page), `total` on the
first page only, 400 `invalid_cursor` on garbage (previously a silent restart
at page one), legacy `{"offset": N}` cursors served with `Deprecation: true`
until `legacy_offset_cursors: false`. Cursors are not bound to the
`asset_type`/`status` filters — reuse a cursor only with the filters it was
issued under.

**Keyset pagination on `GET /v0/lineage/nodes`** (experimental, ADR-0206 P2)
— order `node_id ASC` (the primary key, so the seek needs no new index), the
same v1 cursor with `k = [null, node_id]`; a cursor from another listing is a
400 `invalid_cursor`. `total` on the first page only (and on legacy pages),
legacy `{"offset": N}` cursors served with `Deprecation: true` until
`legacy_offset_cursors: false`. Behaviour change: items used to come back in
insertion order and a garbage cursor silently restarted at page one. Cursors
are not bound to the `kind` filter — reuse a cursor only with the filter it
was issued under. With `kind=`, SQLite walks the primary key and filters; a
`(kind, node_id)` index would make that seek O(page) (future design — a
registry schema change with no ROADMAP target).

**`GET /v0/webhooks/{hook_id}/deliveries`** pages by offset: pass back the
`next_cursor` it returns. A malformed, negative or foreign (keyset) cursor is a
400 `invalid_cursor`; it used to restart silently at page one.

**Governed deletion (`admin` role only — writer/reader/auditor get 403):**

- `DELETE /v0/capsules/{run_id}` — removes the capsule directory plus its
  derived index rows (runs-cache, content-search, and the MetadataStore row
  when the caller carries a tenant) and appends a `capsule_delete` audit entry.
  Re-deleting is a 404. The capsule is first renamed into a sibling
  `.deleting/` tombstone, then the index rows go, then the tombstone is purged;
  if an index step fails the capsule is restored (500 `delete_failed`) so
  files and index never silently disagree, and a purge failure leaves hidden
  residue that is reaped after an hour. Also served by `nova serve`'s
  `DELETE /api/runs/{id}`.
  **On a full volume** the answer is 507 `storage_full` (503 `storage_not_writable` on a
  read-only one) and the capsule is kept: a delete first needs a little space for its marker, the
  index and its audit entry. So a volume that is completely full cannot be freed through the API.
  Free a few megabytes outside NovaFabric or grow the volume, then delete. Room for the audit entry is
  claimed before the capsule is touched, so a full volume of the audit log alone refuses the delete too
  ([details](incident-runbook.md#deleting-on-a-full-volume)). If the capsule was
  deleted and only the audit entry could not be written, the answer is 500 `audit_append_failed`, and `nova serve` says the same.
  That answer still names what the delete left (`error.details.not_erased` and `residue`; `nova serve` in its text).
  When the dashboard audit log cannot be opened at all (a directory or a link in its place, or a path inside a
  sealed capsule), both routes answer 503 before doing anything (`audit_unavailable` from `nova server`).
  When the capsule directory is its own mount, or its parent cannot be written,
  the tombstone is `<capsule-dir>/.novafabric/deleting/` instead (works today;
  removed once empty), and the `<data>/.deleting/` paths below mean that
  directory. Backups and scans skip it (`nova backup create` names a
  `*.inconsistent` entry left there in a `capsules-failed-delete: skipped`
  coverage row), a symbolic link in its place is never
  followed, and no capsule may be uploaded or imported as `.novafabric` or
  `.deleting`.
  **If the rollback also fails** the response is 500 `delete_inconsistent`: the
  tombstone then holds the capsule's *only* copy. It is renamed to
  `<data>/.deleting/<run_id>.<epoch>.<hex>.inconsistent` (the exact path is in
  the server log and the audit entry; an API answer names only the tombstone, in
  `details.tombstone` and the error text) and is
  **never reaped, whatever its age**. Restore it with
  `mv <data>/.deleting/<run_id>.<epoch>.<hex>.inconsistent <data>/capsules/<run_id>`,
  then the next list request re-syncs the runs-cache; or remove the
  directory yourself once you are sure the capsule is meant to be gone. Until
  then a retry of the same delete is refused (409 / `delete_inconsistent_pending`,
  per-item `error` in bulk) instead of returning a bare 404 or creating a second
  tombstone. `nova serve`'s `DELETE /api/runs/{id}` gives the same 409. If even
  the marking rename fails, the reported path is a plain tombstone; the reaper
  still keeps it (whatever its age) while the run has a runs-cache or
  MetadataStore row or an unfinished-delete audit entry (`capsule_delete_failed`
  with no later `capsule_delete`), or if either source cannot be read. Only
  orphans whose index rows are gone are reaped after an hour.
  **A delete whose server process was killed** (works today) leaves the capsule in
  `<data>/.deleting/`, hidden from every reader; the reaper never removes it.
  Call `DELETE /v0/capsules/{run_id}` again to finish it: the capsule is put back,
  the hold, WORM, retention-policy and seal checks run again, and a refusal
  moves it aside again. A delete that is still running is left alone. The bulk
  route and `nova serve`'s `DELETE /api/runs/{id}` finish it the same way (a
  bulk `dry_run` leaves it where it is), as does `nova capsule delete`. On
  Windows, or a filesystem without `flock`, none of them picks it up.
- `POST /v0/capsules/bulk-delete` — body
  `{"run_ids": [...], "dry_run": false}`; per-item outcomes
  (`deleted | held | not_found | invalid_id | duplicate | error`) plus
  summary counts; no rollback — partial progress is reported, not undone.
  Batch size is capped by `bulk.max_items` (top-level `bulk:` block)
  (`NOVAFABRIC_SERVER_BULK_MAX_ITEMS`, default 100, ceiling 1000);
  oversized batches are a 422 before any work. `dry_run: true` returns the
  identical report and deletes nothing. If an audit entry cannot be written, the
  batch stops deleting and says so per item (`audit_append_failed`: deleted
  without its entry; `audit_unavailable`: not deleted) and in `audit_errors`.
  A capsule whose folder the server may not read is an `error` item (`capsule_file_unusable`), and the
  batch goes on.
- **A delete can be partial** (experimental). Both routes, and `nova serve`'s
  `DELETE /api/runs/{id}`, answer 200 with a `not_erased` list when a configured
  store may still hold the run's rows. See
  [what is not erased](../cli-reference.md#nova-capsule-delete-capsule-id).
- **Legal holds always win:** any unreleased hold in any registry's
  `holds.jsonl` — the one hold store `nova hold` and `POST /api/holds` both write
  (`$NOVAFABRIC_HOME/registries/`), plus the pre-unification locations
  `<capsule-dir>/../registries/` and `./.novafabric/registries/` — refuses deletion (409 `legal_hold_active` / per-item
  `held`) and there is **no force override**. A
  [retention binding with `legal_hold: true`](../cli-reference.md#binding-legal-hold) (experimental)
  refuses the same way for the capsules it matches. `nova hold list` and `GET /api/holds` list such
  bindings apart from the registry holds (experimental), as does the Holds tab. Honest limit: registry holds are
  registry-global today — one active hold freezes the whole delete
  surface. When `nova serve` is given a store that is a link, it reads the locations beside the
  link and beside its target. In `nova serve` and `nova server`, a location that the server saw,
  at its start or at an earlier delete, and that is gone (storage unmounted) refuses single and
  bulk deletes as `__corrupt__:<registry>` until it is back or the server is restarted. The memory
  is per process: a restart, or another worker process, knows only what it saw itself, so mount
  the hold storage before you start the server. A server whose working directory is gone
  (deleted or replaced) still starts, but cannot locate `./.novafabric/registries` and refuses
  every delete the same way until it is started in a directory that exists (works today). Unexpired WORM locks refuse with 409 `worm_hold`: a
  lock on the capsule's directory name, on the `run_id` in its manifest, or on any run when the
  manifest does not say which run it has (repair the manifest, then retry) or names a run other
  than the directory (make the two agree on the run the capsule was captured as). So does a
  `worm.db` row carrying a legal hold (`LocalWormAdapter.lock`) after its retention date. A
  `retention-policy.yaml` that sets `deletion_mode: prohibited` in **any** registry (same
  locations as holds) refuses with 409 `deletion_prohibited` (bulk: per-item `held`), and one
  that cannot be read or validated refuses with 409 `retention_policy_unavailable`; no flag
  overrides either. Registry-global, like holds, because these routes have no registry for a
  capsule. `nova capsule delete` applies the same registry-global check (naming another
  `--registry` does not sidestep it). The retention *window* (`retention_days`,
  experimental) is applied by these routes too, from **every** registry's policy: a capsule
  whose age (from the manifest's `created_at`; unreadable counts as 0) is inside one refuses
  with 409 `retention_window_active` (bulk: per-item `held`). `nova serve`'s `force=true`
  and `nova capsule delete --force` skip only this check; the `/v0` routes have no override.
  `nova capsule delete` applies the same longest window to the smaller of that age and `--age-days`; `nova retention apply
  -r <r>` takes its bindings from registry `<r>`, and a `purge` also applies every
  registry's window, `deletion_mode` and WORM locks (experimental). **NovaSeal-sealed
  capsules (`.seal/` present) refuse with 409 `sealed_capsule`** — fail closed: any
  `.seal` entry counts, including a regular file, a dangling symlink or one that cannot be
  statted, so a broken seal never makes a capsule deletable — unless
  `NOVAFABRIC_ALLOW_SEALED_DELETE=1` (experimental; never overrides a hold or
  WORM). If a configured `worm.db` (any `registries/*/worm.db` under
  `$NOVAFABRIC_HOME`, `./.novafabric` or the capsule store's parent) exists but cannot be
  read, deletion refuses with 409 `worm_state_unavailable` instead of assuming the capsule
  is unlocked; single, bulk, dashboard and metadata-index deletion all apply it, with no
  override. Repair the file first ([runbook](backup-restore.md#unreadable-worm-or-retention-policy-files)).
  No `worm.db` anywhere means no local WORM is configured. The `LocalWormAdapter` is
  **dev/test-only** and is not compliance-grade immutability.
  Refusals append `run.index_delete_refused` to the chained audit log;
  removed MetadataStore rows append `run.index_delete`. With
  `NOVAFABRIC_PURGE_SHARED_LINEAGE=1` (experimental), each run that a purge asks a PostgreSQL or
  JanusGraph lineage store to remove also appends `run.index_delete`, with `scope: shared_lineage`
  and the stores under `cleared` and `may_remain`.
  **Since v0.98.0 a corrupt line in `holds.jsonl` fails closed:** an
  unparseable line is treated as an *active, blocking* hold (and logged as a
  warning) rather than skipped, because a truncated or damaged line may encode
  the very hold that must block the delete. Symptom: deletion refuses with
  `legal_hold_active` and `nova hold list` shows an active
  `__corrupt__:<registry>` hold — repair or remove the damaged line before retrying.
- **Order of checks and a runnable probe** (experimental, ADR-0206 P2): hold, then WORM, then
  retention policy (`deletion_mode`), then seal, then the retention window. The same function backs `DELETE /v0/capsules/{id}`, bulk delete and `nova serve`'s
  `DELETE /api/runs/{id}`. Against a throwaway directory (no server needed):

  ```python
  from novafabric.server.capsule_delete import check_deletable, DeleteBlockedError
  # base/run-1/.seal/ exists, NOVAFABRIC_ALLOW_SEALED_DELETE unset
  try:
      check_deletable(base, "run-1")
  except DeleteBlockedError as e:
      print(e.code, "|", e)
  ```

  ```text
  sealed_capsule | Deletion blocked: 'run-1' is NovaSeal-sealed.
  ```

  With `NOVAFABRIC_ALLOW_SEALED_DELETE=1` (exactly `1`; any other value is off) the same call
  returns without raising. **Behaviour change:** before this release a sealed capsule could be
  deleted through these routes; it is now refused unless you opt out. The refusal `details`
  name the env var.
- Audit actions: `capsule_delete` (per deletion, `via: api|bulk`),
  `capsule_delete_refused` (single-delete 409s), `capsule_bulk_delete`
  (one summary per bulk request, dry runs included).
- Bulk **export** is separate and already shipped —
  [ADR-0141](../decisions.md)
  (`nova export-blob`).

### 6b. Limits of one answer

*Works today.* One request reads and returns a bounded amount, however large the store is. What is
left out is always said: the list is marked (`truncated`, with the reason), or the request is refused
and names the limit. A total over part of the data is never returned.

**Limits you can set** (shared `nova serve` and `nova server`; a `nova serve` that only its own machine
reaches has none unless you set one): the `NOVA_SERVE_MAX_DIFF_*` variables bound what is read of one
run, by default 100,000 records, 60 MB of record files, 2,400,000 values, 100 levels and 4 MB of
`capsule.yaml`. A run over one is a 413, or is named in `unusable_capsules` by a query over many runs.

**Fixed limits:**

| Answer | Limit | Over it |
|---|---|---|
| `POST /api/query`, a widget's data ¹ | 10,000 runs of the time window; 200,000 model calls and scores | 422: set a later `since` |
| same, while runs are not indexed yet ¹ | 2,000 new runs per request; one background job adds the rest | 503 with `Retry-After` and `indexing` |
| rows of a query or widget | 5,000 | `truncated`, `truncated_reasons` |
| `GET /api/filter/runs`, `/api/filter/suggest` ¹ | the same runs and calls, newest first | `truncated`, `incomplete_reasons` |
| Evaluation, policy and seal reports | newest 500 rows | `truncated`, `notes`, `-partial.csv` |
| Evidence inventory | newest 10,000 bundles | same |
| Run history as HTML or PDF | newest 10,000 matching runs | a note in the file; the CSV holds all of them |
| Alert digest | 1,000 rows; last 8 MiB of each log | same |
| Dashboard audit report | 5,000 entries; last 8 MiB of the log | same |
| `GET /api/audit`, one page | 2,000 entries; 8 MiB of the log | `next_cursor` goes on; a larger entry is a placeholder (`too_large`, `offset`, `size`) |
| One request text in an audit record | first 4,096 characters | the text says it is cut |
| `GET /api/views`, `GET /api/dashboards` | 500 files of each kind | `truncated`, and a reason |
| `GET /api/holds` | 16 MiB of hold ledgers, long reasons cut | 413; every hold stays in force |
| Reason of a hold placed with `POST /api/holds` | 4,000 characters | 400; an older, longer one is listed cut |
| `GET /v0/usage` | 10,000 workspaces | 413: ask for one `workspace` |
| `GET /v0/usage/export` | 100,000 rows, 120 months | 413: fewer months, one `workspace` or `org` |
| Members of one SCIM group | 100,000 | 413 on the create or change |
| Unpaged lists of `nova server` | 10,000 rows | marked, or 413 |
| Background knowledge-graph ingest | 200 runs at a time; the limits of one run | the run is logged as failed |

¹ On a shared `nova serve`, or a local one with any `--max-diff-*` limit set.

The `nova` commands on the server's machine (`nova query`, `nova view list`, `nova hold list`,
`nova server usage export`) have none of the fixed limits. Listing the runs folder is not limited: it
costs one directory read and one file status per run. For a time window, a shared server also reads
each manifest once, to see when the run started, and keeps the dates in the query index file. The
first such request on a large store is slow (about 1.4 ms of CPU per run on a loaded laptop); a restart
does not repeat it.

## 7. Backup and restore

See the dedicated [Backup & Restore Runbook](backup-restore.md) — manual
procedures that work today, the `nova backup` tooling
([ADR-0181](../decisions.md),
`experimental`), and the automated Postgres restore
(`nova restore` — pg profile auto-detected, ADR-0217,
[ADR-0211](../decisions.md),
`experimental`).

### 7a. Startup schema-skew guard (experimental, ADR-0211)

Before the server touches its database at startup, the lifespan compares the
DB's Alembic stamp against the installed build's migration head (registry
track; both `sqlite` and `postgres` backends):

- schema **behind** the build → the server **refuses to start**
  (`E-SKEW-BEHIND`), naming both revisions and the fix:
  `nova db upgrade --track registry --backend <backend>`;
- stamp **unknown to this build** (migrated by a newer/different NovaFabric)
  → refuses (`E-SKEW-AHEAD`): upgrade the package, do **not** downgrade the
  schema;
- **unstamped** DB (any `init_schema()`-bootstrapped deployment) or an
  **unknown** state → starts with one structured warning — never a refusal
  based on ignorance, never a fake `ok`. For an unstamped SQLite registry, which
  is what the server creates itself, the line is `INFO`, not a warning.

Break-glass: `NOVAFABRIC_ALLOW_SCHEMA_SKEW=1` downgrades refusals to a
structured warning (`event=schema_skew_overridden`) and starts — for
emergency read-mostly access only; unset after the incident. Refusal happens
**before** `init_schema()` and the org bootstrap, so a refused server mutates
nothing. Error/warning text carries backend name and revisions only — never
DSNs or hostnames. `/readyz`'s `migrations` check uses the same comparator
and reports real `ok`/`fail` for Postgres too.

## 8. Enterprise hardening at a glance

First slices shipped `experimental` 2026-07-16; tracked in the
enterprise-readiness plan:

| Feature | ADR | Status |
|---|---|---|
| Secure-by-default local auth (no anonymous admin) | [0184](../decisions.md) | experimental |
| Workspaces, organizations, service accounts (`/v0/orgs`, `/v0/workspaces`, `/v0/service-accounts`) | [0178](../decisions.md) | experimental |
| Rate limiting + storage quotas (default off; quota enforcement is warn-then-reject) | [0179](../decisions.md) | experimental |
| `/metrics`, `/livez`, `/readyz`, `/v0/version` | [0182](../decisions.md) | experimental |
| Support bundle (`nova support-bundle`) | [0187](../decisions.md) | experimental |
| Backup sets (`nova backup create/verify`, `nova restore` local profile) | [0181](../decisions.md) | experimental |
| Automated pg restore (`nova restore`, manifest-driven — [0217](../decisions.md)) + startup schema-skew guard ([0211](../decisions.md) Part B) | 0217 / 0211 | experimental |

## 9. Webhook subscriptions (experimental)

**Status: experimental** ([ADR-0205](../decisions.md)) — API
shapes may change. Server mode only; the env-configured `NOVA_EVENTS_*` /
`NOVA_ALERTS_*` sinks are unchanged.

API-managed outbound event subscriptions: `/v0/webhooks` CRUD + test ping, a
persisted per-attempt delivery log with explicit redelivery, and HMAC-signed
delivery through the ADR-0137 sink core.

```yaml
# ~/.config/novafabric/server.yaml
webhooks:
  enabled: true                  # default false — off ⇒ no dispatch worker at all
  queue_max: 1000                # queued events, and per webhook waiting sends and retries
  max_attempts: 5                # POSTs per delivery chain (1–10); backoff 0s/30s/2m/10m/1h
  timeout_s: 5.0                 # per-POST timeout
  delivery_retention_days: 30    # delivery-log age cap
  delivery_retention_rows: 10000 # delivery-log per-webhook row cap
  allow_insecure_url: false      # permit non-loopback http:// endpoints (audited opt-out)
  allow_internal_targets: false  # v0.98.0 SSRF guard opt-out — see below
```

Env overrides follow `NOVAFABRIC_SERVER_WEBHOOKS_*` (plus the spec's
`NOVAFABRIC_WEBHOOKS_QUEUE_MAX` alias for the queue bound).

Operating notes:

- **RBAC:** mutations (create/update/delete/ping/redeliver) are `admin`-only;
  list/get and the delivery log are `admin` or `auditor`; `reader`/`writer`
  have no access.
- **SSRF guard (v0.98.0, works today).** A webhook URL whose host resolves to a
  private, link-local, reserved, or unspecified address — or to any other
  address that is not globally reachable, such as the shared address space
  `100.64.0.0/10` (carrier-grade NAT, the Alibaba Cloud metadata service), or to a
  cloud platform address that is publicly routable (`168.63.129.16`) — is
  **rejected at create/update time** — the server refuses to be used as a probe of your
  internal network. The host is resolved and checked again before **every
  delivery attempt**, so a name that later resolves to an internal address
  (DNS rebinding) receives nothing: the attempt is recorded as failed, with the
  blocked address in `last_error`, and retried on the normal schedule.
  `last_error` is bounded and names the endpoint by scheme, host and port only:
  no URL credentials, path or query, and no response body, reason phrase or
  redirect target from the receiver. The `webhook.create` and `webhook.update`
  audit entries name the URL the same way. Each
  attempt resolves the host once and connects to an address that lookup
  returned (the `Host` header and TLS server name still name the original
  host), so a direct connection always goes where the check looked. A name that
  does not resolve is recorded as a failed attempt. ⚠ When the server's
  environment routes the hook's host through a proxy (`HTTPS_PROXY`,
  `HTTP_PROXY` or `ALL_PROXY`, not exempted by a `NO_PROXY` entry matching the
  host *name*), the delivery goes through that proxy by name, and the proxy
  resolves and connects. That is outside this guarantee: the proxy's own
  egress policy decides what it can reach. **Loopback is always allowed**, so local webhooks keep
  working unchanged. A self-hosted deployment that legitimately posts to an
  internal receiver (`http://alertmanager.internal/...`) sets
  `webhooks.allow_internal_targets: true` — a documented, auditable opt-out,
  exactly like `allow_insecure_url`. The rejection message names the blocked
  address and the setting that overrides it. **Config-file only:** unlike the
  other webhook settings there is no `NOVAFABRIC_SERVER_WEBHOOKS_*` env
  override for this one today, so it must be set in `server.yaml`.
- **Credentials in the URL:** percent-encode reserved characters (`/ ? # @ : %`)
  in a webhook user name or password; an unencoded `/` ends the host part.
  Create, list, get and update answers show `***` for a password, for a user
  name given on its own, for every path segment after the first (for a lone
  segment too), for every query value and for the fragment
  (`https://hooks.example.com/services/***?token=***`). Scheme, host, port, the
  first of two or more path segments (only when it looks like a name: up to 24
  letters, digits, `-` or `_`, with no run of 12 or more mixing letters and
  digits) and query names stay; a token placed in the host name stays visible.
  Sending the masked URL back unchanged keeps the stored one. To change it, send
  the whole new URL: one that still holds `***` is refused. Deliveries use the
  full URL.
- **Signing secret** (`nvwh_…`) is returned **exactly once** by
  `POST /v0/webhooks` and is never retrievable afterwards. At rest it is
  wrapped via the ADR-0185 key-wrapping path when
  `NOVAFABRIC_WEBHOOKS_KEK_PATH` names a local 256-bit KEK file; otherwise it
  is stored **as-is** in the registry DB (a documented fallback —
  `secret_at_rest: plaintext|wrapped` on every GET shows your posture).
  Creating a webhook, or changing its URL, takes the database's group and
  other permissions away. For webhooks an earlier release created, run
  `chmod 600` on the database and on its `-wal` and `-shm` files.
  Secret rotation is future design (ADR-0205 P2, no ROADMAP target); until
  then, delete + recreate.
- **Verify deliveries** with the `X-NovaFabric-Signature: t=<unix>,v1=<hex>`
  header: `v1 = HMAC-SHA256(secret, "{t}." + raw_body)`; reject when
  `|now − t| > 300 s`. A reference verifier ships as
  `novafabric.server.webhooks.verify_delivery_signature`.
- **Delivery contract:** best-effort notification, not evidence transport —
  5 bounded attempts, then the row is terminal `failed` and visible in
  `GET /v0/webhooks/{id}/deliveries`; recover with
  `POST /v0/webhooks/{id}/deliveries/{delivery_id}/redeliver`. The log keeps only
  the first 64 KiB of a payload, so a longer one is sent in full the first time and
  cannot be redelivered (`409 not_redeliverable`, nothing is sent). A dead endpoint
  never delays or fails ingest (bounded queue, drop-with-audit on overflow).
  Scheduled retries are in-memory (P1) and are not resumed after a restart.
  A shutdown ends `failed` the rows waiting and the ones being sent, so redeliver
  them. A process that was killed leaves them `pending`/`retrying`; redelivery
  accepts those once they are more than an hour overdue. A process refuses one it
  still holds itself; with several workers, another worker may still hold it.
  Up to four webhooks are sent to at once, each one delivery at a time, so one slow
  endpoint delays its own deliveries and not the others'. Each webhook has at most
  `queue_max` deliveries waiting for their first attempt and `queue_max` waiting for
  a retry; past that a delivery ends `failed` and can be redelivered. Four or more
  slow endpoints at once can still delay the rest.
- **Audit:** every lifecycle change, test ping and manual redelivery (each
  under the requesting principal), delivery attempt, and queue overflow
  appends to the hash-chained audit log (and flows to SIEM export as
  `webhook.*` OCSF rows). The secret never appears in any audit entry.
