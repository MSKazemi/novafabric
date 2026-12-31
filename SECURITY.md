# Security Policy

## Reporting a vulnerability

Please do **not** open a public GitHub issue for security vulnerabilities.

Use GitHub's [private vulnerability reporting](https://github.com/MSKazemi/novafabric/security/advisories/new) to report issues confidentially.

We will acknowledge reports within 5 business days and aim to release a fix within 30 days for confirmed vulnerabilities.

## Vulnerability response

The severity-tiered targets below refine the general promise above. NovaFabric
is a pre-1.0 open-source project maintained by a small team: these are
**best-effort commitments, not a contractual SLA**. They cover both privately
reported vulnerabilities (disclosure flow above — unchanged) and dependency
CVEs surfaced by our automated scanners.

Severity follows CVSS as assigned by the advisory source; triage may adjust it
for NovaFabric's actual exposure (e.g. a vulnerable code path we never call).

| Severity | Triage (acknowledge + assess) | Fix or mitigate |
|----------|-------------------------------|-----------------|
| Critical | 72 hours                      | 14 days         |
| High     | 7 days                        | 30 days         |
| Moderate | —                             | 90 days         |
| Low      | best effort                   | best effort     |

"Fix or mitigate" includes a documented workaround or a default-off toggle
when a complete fix needs longer than the window.

### Dependency scanning and waivers

- CI runs [pip-audit](https://pypi.org/project/pip-audit/) against every
  tracked Python lockfile (the root `uv.lock` and
  `examples/plugin-hook-reference/uv.lock`, plus the hash-locked CI tool list in
  `.github/tools/mcp-client/`) daily; HIGH/CRITICAL findings fail the job.
- CI runs `npm audit` against every tracked npm lockfile (`ui/dashboard/`,
  `packages/nova-dashboard/`, `packages/nova-sdk-ts/`,
  `examples/typescript-ai-sdk/` and `.github/tools/mcp-inspector/`) daily, behind the same severity gate;
  HIGH/CRITICAL advisories fail the job.
- Both audits report on every pull request to `main`. They audit it when it changes a
  dependency manifest or lockfile, or the audit itself; otherwise the job succeeds without
  auditing and says so. Pushes to `main` are audited too (`npm audit` only when the push
  changes an npm lockfile, a waiver or the audit).
- Release container images are built into a throw-away local registry and scanned with
  trivy on each platform (linux/amd64 and linux/arm64) before any tag is pushed to GHCR
  or Docker Hub; CRITICAL findings with an available fix block **container image
  publication**. They do not block the PyPI package, the GitHub Release or the Helm chart,
  which run as independent workflows. Only a run on a `v*` tag ref publishes; a manual run
  on any other ref is scan-only. The gate is part of the workflow file of the tag being
  released. The publishing jobs run in the GitHub Environment `release`; its protection rules
  (tag-only deployment policy, the Docker Hub token as an environment secret) are maintainer
  settings listed in the [release process](docs/release-process.md). Releases publish
  automatically from a release tag. Only repository admins can create release tags, tags cannot
  be moved or deleted, and nothing publishes until CI has passed on the exact tagged commit.
  The GHCR push uses the job's own token, not
  an environment secret. This ordering is **experimental** until a tag run has executed it
  (see "The image gate" there).
- `main` requires one status check, `ci-ok`, which covers the jobs of
  `ci.yml` only. The pip-audit and npm-audit jobs are not required checks: a
  failing one turns the pull request red, but GitHub still allows the merge, so
  it is stopped by maintainer practice, not by a repository setting. (The
  Python license policy does block: the unit tests run it too.) No approving
  review is required. See
  [what gates what](docs/ci.md#what-actually-gates-what-works-today).
- Exceptions go through the checked-in waiver files
  [`.pip-audit-waivers.toml`](.pip-audit-waivers.toml) and
  [`.npm-audit-waivers.toml`](.npm-audit-waivers.toml) — one schema, parsed
  by the same code: every waiver carries the vulnerability id, a written
  justification, and an **expiry date**. An expired waiver fails CI by
  construction, so accepted risk is always time-boxed and re-reviewed —
  waivers cannot rot into permanence.

## Supported versions

NovaFabric is pre-1.0 and releases frequently (v0.107.0, v0.108.0 and v0.109.0
shipped between 2026-10-23 and 2026-11-22). Given that cadence, only the latest tagged
release is supported — there is no maintained LTS line before v1.0. See the
[releases page](https://github.com/MSKazemi/novafabric/releases) for the
current version.

| Version           | Supported              |
|-------------------|------------------------|
| Latest tag        | Yes                    |
| Anything earlier  | No — upgrade to latest |

The full policy — what upgrading promises today, the runtime support matrix,
and the channel/LTS structure that takes effect at the v1.0 freeze — lives in
[`docs/support-policy.md`](docs/support-policy.md).

## Security fixes by release

### 0.129.0

- The secret scan reads UTF-16 text that has no byte-order mark, so its values are masked. The CHANGELOG entry
  states which forms it still does not read.
- A named secret such as `password:` or `api_key =` is masked when up to 64 spaces or tabs align it (rule pack
  0.15.10). Capsules written before are not changed: check them and rotate the value.
- The Ray Serve and Ray Train adapters redact a long value before they cut it, so a key lying across the cut is not
  stored in part (experimental).
- A linked project views directory is no longer written to or deleted from.
- The Kubernetes runner refuses an option it does not know, so a misspelt hardening option no longer runs the Job
  without it; `security_profile=restricted` is new (experimental).
- Pod messages and `kubectl` errors quoted by the Kubernetes runner are masked like other client output
  (experimental).
- `nova incident handover` refuses more telephone formats (experimental).
- A `record.tool` call that was denied by `hold=` and whose arguments a decorator completes is now recorded.
- Details: the CHANGELOG `[0.129.0]` section and the [release note](docs/releases/v0.129.0.md).

### 0.128.0

- Every export that copies capsule files checks the redaction proof; the waiver over `nova serve` needs `operate`.
- An intervention replay no longer runs a tool that `replay.yaml` denies.
- Text removed by `nova redact` no longer stays in the content-search index, and server deletes remove more of a
  deleted run.
- Verification fails for changed or removed evidence files and for a sealed manifest with a repeated or merge key.
- Masking covers more forms of quoted and UTF-16 text, and custom maskers reach every kept text file.
- `nova serve` answers follow the caller's scope in more places, and URLs with credentials are not stored or shown
  (partly experimental).
- Details: the CHANGELOG `[0.128.0]` section and the [release note](docs/releases/v0.128.0.md).

### 0.127.0

- `crypto-shred` keeps a subject's key while a capsule that stays holds text that the key opens, also one captured
  under another pepper (experimental).
- The capsule secret rules mask an `sk-` key that an apostrophe splits, under limits the release note states (rule
  pack 0.15.7). Support bundles and exported records mask more split keys and quoted values, and replace a line
  holding such a split key whole (experimental).
- The MCP evidence server repeats fewer names of a capsule in `verify_capsule` errors (experimental).
- More command lines in server logs and `nova server` audit records are quoted for a shell.
- Details: the CHANGELOG `[0.127.0]` section and the [release note](docs/releases/v0.127.0.md).

### 0.126.0

- The capsule secret rules mask more forms of a secret, also in `capsule.yaml` and when a capsule's finalization
  fails (rule pack 0.15.6).
- Support bundles and audit records mask a `Bearer` credential with two to four apostrophes in a row (experimental).
- Comparing a run and the MLflow model registry calls refuse a Databricks address (experimental).
- The MLflow run lookup, feedback import and score receipts follow no redirect (experimental).
- Details: the CHANGELOG `[0.126.0]` section and the [release note](docs/releases/v0.126.0.md).

### 0.125.0

- Evidence Bundle verification, `nova verify-envelope` and signed approvals refuse a JSON object that names a key
  twice.
- `nova serve` records dashboard sign-ins and limits refused ones.
- Run deletes by `nova serve`, `nova capsule delete` and the retention purge erase only the directory they checked.
- Erasure records are kept with the key destruction and name every destroyed key (experimental).
- More secret forms are masked, and the incident handover refuses telephone numbers (experimental).
- The knowledge graph's reader of capsule ZIPs limits what one archive unpacks to.
- Details: the CHANGELOG `[0.125.0]` section and the [release note](docs/releases/v0.125.0.md).

### 0.124.0

Contains what was prepared as 0.123.0, which was never tagged or published.

- **Masking** covers more passwords, tokens and keys in capsules, support bundles, logs and exports, and below `forensic` a
  network event no longer keeps the query of the requested URL. Existing files are not changed: check them before you
  share them.
- **Project maskers:** from v0.59.0 to v0.122.0 a masking step that failed could leave a file unmasked. The changelog says
  how to find such captures.
- **Passwords in URLs and DSNs** are no longer shown in messages of the storage and backup commands, and a small archive
  from another party can no longer make NovaFabric use far more memory than its size.
- **Requests from web pages** are refused by `nova api-proxy`, `nova mcp-proxy --listen` and
  `nova server start --insecure-no-auth`.
- **Deletes (experimental)** follow the longest retention window of any registry and find legal holds beside a linked
  capsule tree; `nova restore --force` keeps those holds and refuses to lose WORM locks.
- **Crypto-shred (experimental):** `nova retention apply` no longer destroys a key while a capsule it cannot look into may
  share it, and `nova restore` no longer destroys the key of a subject captured again after a shred. An erasure also
  deletes the key-row copies that `nova pii dek-rows` made. Do not change `NOVA_PII_PEPPER`.
- **Holds (experimental):** redaction, recovery, schema migration and the commands that rewrite `capsule.yaml` follow legal
  holds and WORM locks; `revoke_tenant_kek` follows legal holds.
- **Seals:** an unusable entry at `.seal` no longer reads as "not sealed", and exports refuse a capsule without a seal while
  `novaseal.yaml` does not load.
- **Evidence Bundles:** an edit of the manifest entries that no signature covers now fails verification.
- **Trust checks:** `verify_bundle_archive` no longer reports a signer as anchored when the trusted keys are an empty
  generator, and `nova seal verify` (experimental) refuses an approval signed with the proposer's own key. Many misspelt
  safety settings are refused, or fall to the safer behaviour.
- **Server replay** of a mocked run is sandboxed with bubblewrap, gets only the program and library
  paths, the locale and the time zone of the server's environment, reads only what its
  program needs and no longer reads an adapter entry file.
- **`nova verify`** fails a sealed capsule or Evidence Bundle whose capture stopped part way, and an in-process capsule
  whose secret scan did not complete is no longer taken as scanned.
- **Replay results** hold keyed digests instead of compared content, the MCP evidence server no longer presents
  tampered or incomplete evidence as good, and browser headers, sign-out and log redaction are stricter.
- Details: the CHANGELOG `[0.124.0]` and `[0.123.0]` sections and the [release note](docs/releases/v0.124.0.md).

### 0.122.0

- **Redaction** masks PEM private keys, JWTs, bearer tokens, more vendor tokens and secret-flag values in recorded
  commands, and `nova api-proxy` / `nova mcp-proxy` redact before writing and no longer echo an upstream URL that does
  not parse.
- **Removed seals** are no longer read as "never sealed" by `nova assure` and the exports when the seal log records
  the run (experimental).
- Details: the CHANGELOG `[0.122.0]` section and the [release note](docs/releases/v0.122.0.md).

### 0.121.0

- **`nova server`** runs no recorded command unless the operator allows it, and enforces SCIM de-provisioning and
  workspace-bound API keys on more routes.
- **`nova verify`** reports a removed seal as tampering when the seal log holds the run, and Evidence Bundle
  verification refuses more altered archives.
- **`nova serve`** closes stalled responses, and a topology viewer on another origin receives a short-lived read-only
  token. **`nova replay`** masks secret-shaped values in its terminal output.
- Details: the CHANGELOG `[0.121.0]` section and the [release note](docs/releases/v0.121.0.md).

### 0.120.0

- **Evidence Bundle verification** compares more of an archive's structure (member headers and the ZIP64 end
  records), so one archive has one reading in `nova verify`, `nova serve` and the browser verifier.
- **Sealed capsules**: more commands and directory variables leave a sealed capsule as it is.
- **`nova serve` and `nova server`** tell a role below `admin` less: the file name of an evidence bundle, not its
  path, and no library error text in an evidence verification answer. The redact route refuses a field it does not know.
- Details: the CHANGELOG `[0.120.0]` section and the [release note](docs/releases/v0.120.0.md).

### 0.119.0

- **The dashboard** no longer stores a pasted token in the browser, and its Content-Security-Policy no longer allows
  `'unsafe-eval'`. Sessions end when idle, and a link can be limited to a scope.
- **`nova serve`** tells a caller without a token less, gives absolute server paths only to `admin`, sends
  `Strict-Transport-Security` over TLS, checks the WebSocket `Origin` and limits open streams per token.
- **The API docs pages** run no script and load nothing from another host.
- **Replay and the safety case** check the seal against the configured signer CA.
- **Redaction** reads a `thinking` block signature with the prefixed-key rules only; a key without a known prefix is
  not detected in that one field.
- Details: the CHANGELOG `[0.119.0]` section and the [release note](docs/releases/v0.119.0.md).

### 0.118.0

- **Webhook URL credentials** were written to the server INFO log and to the `webhook.create` and `webhook.update`
  audit entries in earlier releases. Existing entries are not rewritten: rotate URL credentials and restrict access
  to old logs and audit files.
- **The capsule an intervention replay writes** is now secret-scanned.
- **A replay request over the API** refuses modes that were never implemented, and `dry_run` no longer runs the
  command.
- **Evidence Bundle verification** is stricter about the archive itself.
- **More server answers** no longer carry server paths or library error text.
- Details: the CHANGELOG `[0.118.0]` section and the [release note](docs/releases/v0.118.0.md).

### 0.117.0

Tagged but never published; these fixes ship in 0.118.0.

- **The `nova serve` dashboard link** no longer carries the token; a link works once.
- **`nova audit`** no longer counts files a capsule's seal does not cover as evidence, and **the accountability ledger**
  no longer signs a checkpoint over such files.
- **Refusals of the export and evidence routes** of `nova serve` and `nova server` answer with fixed text instead of
  repeating server paths, library errors or a policy's reason.
- Details: the CHANGELOG `[0.117.0]` section and the [release note](docs/releases/v0.117.0.md).

### 0.116.0

- **Exports, reports and signed attestations** no longer speak for files added to a capsule after it was sealed,
  and transport exports refuse a broken seal.
- **The Inspect importers** no longer write through a link inside a capsule.
- Details: the CHANGELOG `[0.116.0]` section and the [release note](docs/releases/v0.116.0.md).

### 0.115.0

- **Bundle verification** no longer accepts a member it cannot read when a crafted manifest names it
  (affected since 0.107.0).
- **The `novafabric server` replay event stream** re-checks its credential while it is open, and the
  dashboard's Topology button no longer puts the token in a URL.
- **Inspect log import** masks secret-shaped names and ids. Capsules imported earlier are not rewritten.
- Details: the CHANGELOG `[0.115.0]` section and the [release note](docs/releases/v0.115.0.md).

### 0.114.0

- **Users an older server deleted over SCIM are now blocked.** `nova server` of 0.114.0 writes the
  missing tombstones from the `user.delete` audit events each time it starts. Where a delete's audit
  event is not in the registry, revoke that user's API keys and offline tokens yourself.
- **Air-gap bundle verification** refuses data after the archive end and damaged headers. Verify with a
  verifier you obtained independently of the bundle. The bundle builder refuses a member that carries the
  signing key, also inside a larger file; verification does not search an existing bundle for keys.
- **Further security-relevant fixes** are listed in the CHANGELOG `[0.114.0]` section and the
  [release note](docs/releases/v0.114.0.md). Their advisories are published under
  [GitHub security advisories](https://github.com/MSKazemi/novafabric/security/advisories) after the
  packages are available.

### 0.113.0

- **The HPC NATS hub reference config had no authentication.** A hub started
  from `deploy/hpc/cluster-hub.conf.tmpl` as shipped in 0.57.0 to 0.112.0
  listened on every interface and accepted anonymous clients and leaf nodes,
  without TLS. If you run such a hub, restrict ports 4222 and 7422 to trusted
  hosts, then follow the upgrade steps in the CHANGELOG. Anyone who could reach
  the hub could have read, written to or deleted its stream. Severity: not scored
  (a reference file in the repository, not an installed package).
- **The Compose stack's NATS service asked for no password.** In the `prod` profile (the default
  profile does not start it), `deploy/docker/docker-compose.yml` ran a `nats:2.10-alpine` server with
  JetStream that accepted clients without credentials or TLS, in every release from 0.57.0 (the
  earliest checked) to 0.112.0. In 0.57.0 to 0.63.0 its ports 4222 (clients) and 8222 (monitoring)
  were published on every interface, so anything that could reach the host could use it. In 0.64.0 to
  0.112.0 they are published on `127.0.0.1` only: local users and processes, any container on the Compose
  network `novafabric-net`, and anything that can reach the host's loopback could use it; other
  hosts could not. Whoever reached it could have
  read, written to or deleted its streams. It now runs nats-server 2.14.10 and asks clients on port
  4222 for the password `NOVA_NATS_PASSWORD`. Both ports are still published on `127.0.0.1` only,
  over plain TCP, and the monitoring port 8222 still answers `/healthz`, `/varz`, `/jsz` and
  `/connz` without a password (the password is not in the answers). If you ran the `prod` profile of 0.57.0 to 0.63.0, restrict ports 4222 and
  8222 to trusted hosts now, then follow the upgrade note in the CHANGELOG. An existing `.env` needs
  `python3 scripts/compose_bootstrap.py` before `docker compose` will start any profile.
  Severity: High (7.8 for 0.64.0 to 0.112.0).
- **Further issues fixed in 0.113.0** are published as
  [GitHub security advisories](https://github.com/MSKazemi/novafabric/security/advisories):
  `nova server` read request bodies before authentication and without a size limit
  (High; a CVE id has been requested); the secret scanner missed credentials
  after some terminal control sequences (Medium); Evidence Bundles were built from
  capsules that fail seal verification (Medium); and replay attestations could claim an
  equivalence that no recorded comparison supported (Medium). 0.113.0 also finishes the fix
  of the request-body advisory for `nova serve` (High; a CVE id has been requested).

### 0.111.0 (2026-12-11)

Seven issues fixed in 0.111.0 have GitHub security advisories, each with its own
severity. Three are published under
[security advisories](https://github.com/MSKazemi/novafabric/security/advisories):
revoked credentials and SCIM (High), request bodies read before authentication (High)
and the secret scanner and escape sequences (Medium). The other four appear there when
they are published.
Three Low-severity issues were fixed in the same release and are recorded here
rather than as advisories. All three affect 0.110.0 and earlier; upgrade to
0.111.0 or later.

Three of the seven were partial fixes. Users removed with SCIM `DELETE` by a server
running 0.110.0 or earlier are **not** blocked by 0.111.0 to 0.113.0; 0.114.0 blocks
them at server start where the delete's audit event is in the registry. Otherwise
revoke their API keys and offline tokens yourself, as the advisory describes. The
secret scanner of 0.111.0 and 0.112.0 reads JSON escapes and colour codes only;
0.113.0 also reads most other terminal control sequences. `nova serve` of 0.111.0
and 0.112.0 limits a request body to 16 MiB but still reads it before it checks the
caller; 0.113.0 checks the caller first. No upgrade rewrites a capsule written
earlier, so check those and rotate any credential they hold.

- **`nova server` step-up exempted offline tokens minted with roles.** With
  step-up enabled (experimental, off by default), a credential without an
  authentication time skipped the re-authentication check, and offline tokens
  never carried one, so a role-bearing offline token kept destructive-route
  access for its whole lifetime. An offline token's issue time now serves as
  its authentication time; only role-less service-account tokens stay exempt.
- **Some capsule readers followed symbolic links and opened FIFOs.** The OTel
  GenAI span emitter, the run-tree reader (`nova run show --with-children`,
  `GET /api/runs/{id}/tree`) and `nova comment` read capsule files without the
  no-follow, regular-file checks the other readers use, so a link planted in a
  capsule could pull a host file into it, and a FIFO could hang the command.
  They now refuse both.
- **`nova verify` could report a certificate that did not hold the signing
  key.** When a signature entry carried both a public key and a certificate,
  the signature was checked with the key but the subject and fingerprint shown
  came from the certificate. The trust level stayed `self-asserted`, so
  `--ca-bundle` and `--strict` were not affected. A certificate whose key did
  not verify the signature now fails the identity check (`certificate_not_bound`).

## Scope

NovaFabric is local-first: in its default configuration it is a self-contained
CLI tool with no network surface. The always-present attack surfaces are:

- YAML parsing (malicious spec files)
- SQLite database access (local filesystem)
- CLI argument handling

Several **opt-in** surfaces exist and are disabled by default; each has a
STRIDE analysis in the project's internal threat model:

- **Server mode** — two HTTP surfaces, neither started by any other command.
  Both bind `127.0.0.1` by default (works today):
  - `nova serve` (the dashboard and its local API, `127.0.0.1:4321`) requires a
    bearer token on every route except an explicit public list: the session
    token (`NOVAFABRIC_SERVE_TOKEN`, else `$NOVAFABRIC_HOME/.serve-token`, mode
    `0600`, kept after the server exits) holds `admin`; tokens you issue from
    it are stored as SHA-256 digests and default to `admin` scope unless you
    name a narrower one (`read`, `operate`, `audit`). The links it prints carry
    a single-use ticket, not the token; the dashboard exchanges it for a
    short-lived `HttpOnly`, `SameSite=Strict` cookie that counts only on
    same-origin requests that also carry a per-session page key (details:
    [Dashboard sign-in](#dashboard-sign-in-in-nova-serve)). It refuses a
    non-loopback `--host` (exit 2) unless the hidden `--insecure` flag is
    given. `--insecure` lifts only that refusal: authentication stays on, and
    a DNS-rebinding guard still answers `403` to any request whose `Host`
    header is not `localhost`, `127.0.0.1`, `[::1]` or a host the operator
    listed with `--allowed-host` / `NOVAFABRIC_SERVE_ALLOWED_HOSTS`
    (experimental; none by default). A listed host is matched exactly, on any
    port, without wildcards; `X-Forwarded-Host` and `Forwarded` are not read,
    and a request with two `Host` headers is refused. Listing a name lets
    browsers reach the server under it, so list only names whose DNS you
    control. A reverse proxy that keeps the public `Host` needs that name
    listed. If a proxy on the same host adds no forwarding header and no host is
    listed, set the
    [diff caps](docs/api-reference.md#long-runs-paging-and-the-comparison-limits) explicitly
    (`--max-diff-calls` / `--max-diff-bytes`, or `NOVA_SERVE_MAX_DIFF_CALLS` /
    `NOVA_SERVE_MAX_DIFF_BYTES`), because the server then treats requests as
    local. Put TLS in front of any non-loopback bind.
  - `nova server` (the multi-user REST API, `127.0.0.1:7433`) authenticates
    with OIDC bearer JWTs (asymmetric algorithms only; `exp`, `iss` and `aud`
    required) when `issuer_url` and `audience` are configured, and otherwise
    with a generated local admin token (`$NOVAFABRIC_HOME/.server-token`,
    `0600`). API keys (`nvfk_…`, stored as SHA-256 of the secret) are accepted
    in either mode, and Ed25519 offline tokens too once an offline key is
    configured. Roles are `reader < writer <
    admin` plus the separate `auditor` (RBAC, experimental). It binds a
    non-loopback host with authentication on; anonymous access needs the
    escape hatches below.
- **Outbound lifecycle webhooks** (`NOVA_EVENTS_WEBHOOK`) — no default
  destination. Each event's subject carries refs and digests; the free-form
  `payload` is not limited by schema, and every record is secret-scanned
  before emission. HMAC signing (`NOVA_EVENTS_SIGN_SECRET`) is optional and
  recommended.
- **Other outbound network paths** — each is off until you configure it;
  NovaFabric has no telemetry and no update check: alert and
  bypass-notification webhooks (`NOVA_ALERTS_WEBHOOK`,
  `NOVA_BYPASS_NOTIFY_WEBHOOK`), the `nova server` webhook registry, RFC 3161
  timestamping (NovaSeal `tsa_url`; `nova export-evidence --timestamp`, which
  uses the public `freetsa.org` TSA when you name none), OIDC discovery and
  JWKS fetches, cloud KMS signing, S3, Rekor, OpenLineage, ClickHouse, NATS,
  the Langfuse observations reader (experimental, only when your code calls it),
  an LLM judge endpoint, and self-tracing (loopback targets only unless
  `NOVAFABRIC_SELF_TRACE_ALLOW_REMOTE` is set).
- **SCIM 2.0 provisioning** (`/scim/v2`) — inbound, active only when both the
  config flag and the dedicated `NOVAFABRIC_SCIM_TOKEN` are set; otherwise 404.
- **SAML endpoints** (`/v0/auth/saml/*`) — **experimental, assertion
  verification only.** Every SAML endpoint, SP metadata included, answers 404
  unless a `server.saml` block sets `enabled: true`; with it, the SP metadata
  is served read-only and unauthenticated. Login and ACS answer 501 unless the
  operator also sets `server.saml.experimental_acs_enabled: true` (the
  ADR-0138 D5 license gate cleared in v0.73.0 via the Tier-A `signxml`
  library). With that opt-in, the ACS verifies the assertion's signature
  (never skipped) and its conditions, then still answers 501
  `saml_session_unavailable`: no session or token is issued for a SAML login,
  so **SAML cannot authenticate a request today** — use OIDC, an API key or
  an offline token. Security-Architect review is a recorded pre-production
  blocking condition regardless of the opt-in flag.
- **OTLP GenAI ingest** (`POST /api/otlp/v1/traces`, on `nova serve` only) —
  needs a token with `operate` scope; foreign span data is secret-scanned at
  write time, the manifest is redacted, and the finished capsule gets the same
  residual pass, `evidence_digests` and opt-in seal as `nova capture` (since
  v0.105.0). Ingested capsules stay labeled `capture_level: ingested-otlp`.
- **Remote runners** (`nova capture --runner {docker,kubernetes,slurm,lsf,pbs}`)
  — send the workload to a container, cluster or batch scheduler. They forward a
  **default-deny allowlist** of environment variables (`NOVAFABRIC_*` except
  credential-shaped names such as `NOVAFABRIC_SERVER_TOKEN` or `NOVAFABRIC_POSTGRES_DSN`,
  plus `PATH` for `slurm` and any explicit `extra_env`), never the submitting shell's
  environment (ADR-0270). `pbs` is narrower: its job gets only `extra_env`,
  `PYTHONPATH` and the capture variables (no other `NOVAFABRIC_*`), and `qsub` is run
  without `-V`. Since v0.106.0, `sbatch` and `bsub` themselves also run
  with a minimal environment (ADR-0311), because both copy their own environment
  into the job by default. `--runner local` is the deliberate exception: it runs
  as you, on your machine, inside the existing trust boundary.

  Fixed in this line: **B2** (disclosed 2026-08-28, fixed 2026-09-10) — the
  Kubernetes runner wrote every submitting environment variable into the `Job`
  object as a literal `value:`, readable with `get job` and persisted in etcd.
  If you ran `nova capture --runner kubernetes` on an affected version, treat any
  credential that was in that shell as exposed to anyone with read access to the
  namespace, and rotate it.

  Fixed in v0.106.0 (ADR-0311): with `--runner slurm` or `--runner lsf`, the
  job script was filtered but `sbatch` / `bsub` copied the submitting shell's
  whole environment into the job, as both do by default. If you used either
  runner on v0.105.0 or earlier, treat any credential that was in that shell as
  readable by the job and by anyone who can read its environment on the
  cluster, and rotate it. Workloads that need a variable now get it through
  `extra_env`. Also fixed in v0.106.0: every off-host runner (`docker`,
  `kubernetes`, `slurm`, `lsf`) forwarded `NOVAFABRIC_*` credentials such as
  `NOVAFABRIC_SERVER_TOKEN`, `NOVAFABRIC_API_KEY` or a `NOVAFABRIC_*_DSN`, and
  SLURM wrote them into the job script on `sbatch`'s command line; rotate any that
  were set when you used one of those runners.

  Fixed in v0.107.0: `--runner slurm` passed its job script — `extra_env`
  values included — as `sbatch --wrap <script>`, readable by every user on the
  submit host through `ps`; `--runner lsf` wrote the same values to
  `nova-<run>.lsf` in the capsule directory, where the capsule sealed it; and
  `--runner docker` passed `-e NAME=VALUE`. If you passed a credential through
  `extra_env` with one of these runners, rotate it. The value given on `nova
  capture`'s own command line (`--runner-option extra_env=K=V`) is still in that
  process's argv for the run, and Docker values remain visible to `docker
  inspect`.

  Also fixed in v0.107.0, in the opt-in server and export surfaces:
  a symbolic link inside a capsule made `nova export-evidence` and other
  exporters copy its target (any file the exporting user could read) into the
  output, and let a read-scope `nova serve` token read it — **inspect bundles,
  backups and exports made from capsules that contained links**; `nova serve`
  wrote the first 8 characters of its token into the audit log and SIEM export —
  **rotate the serve token if those records left the machine**; an
  `operate`-scope token could read or write files anywhere the server could;
  and the cluster collector served unauthenticated callers on every interface
  when no `NOVA_COLLECTOR_TOKEN` was set (it now serves only loopback,
  non-proxied requests — set a token whenever anything proxies to it).

  Also fixed in v0.107.0: a spec could register an asset directly into
  `production` (CLI, `nova serve` `operate` scope, `nova server` writer role),
  bypassing every promotion gate; reusing a version number after `unregister`
  let new content inherit rollback evidence; a read-scope `nova serve` caller
  could read files outside capsules through a link in a sibling capsule or a
  linked capsule root; and an `operate` credential could release a legal hold.
  If you run `nova serve` or `nova server` with non-admin credentials, review the
  registry for assets in `production` with no promotion history.

  Also fixed in v0.107.0, in capture and verification: with
  `--runner docker` or Kubernetes, links a containerised workload planted in its
  capsule directory could make host-side finalisation write host files (the
  secret scanner, `capsule.yaml`, `env.lock`, health and proof files); a capsule
  whose `capsule.yaml` was swapped for an edited `capsule.json` passed `nova
  verify` and the trust radar; the radar and run-verify API could show a tampered
  capsule as attested; `POST /api/evidence/{id}/verify` accepted tampered or
  re-signed bundles; and a Postgres `merkle_db` DSN was written to disk as a
  directory name, password included. **Re-verify capsules and bundles you relied
  on from these surfaces, rotate a Postgres password you put in `merkle_db`, and
  delete any stray `postgres:`/`postgresql:` directory where you ran `nova`.**

  Also fixed in v0.107.0: with `--pii-subject`, a workload could make
  capture overwrite a host file through a planted `redaction_manifest.json` link
  or a hard link; links and FIFOs nested below the capsule root survived capture
  and passed `nova verify` and `nova validate`; concurrent appends could fork the
  audit log's hash chain; and Evidence Bundle members no signature covered
  (`README.md`, the bundled schemas, `verifier_instructions`) could be rewritten
  without failing verification. **Re-run `nova validate`/`nova verify` on capsules
  captured from untrusted workloads, and treat Evidence Bundles exported before
  v0.107.0 as "signed content only".**

  **High, fixed in v0.108.0.** A second line-by-line code review (about 280 findings) found, among
  others: in `nova serve` ≤ v0.107.0, `GET /api/storage/validate` called S3 on a caller-chosen
  `endpoint_url` with the server's AWS credentials, and a capsule whose recorded command was HTML ran
  script in the Reports tab (stored XSS); `dek.db` (the raw per-subject PII keys), the erasure queue
  and the audit log were created at the umask mode (commonly world-readable) and the token files
  followed a symbolic link planted at their name; a revoked approver could still approve through an old
  policy version; the collector's `novaseal_batch_signer` forwarded every batch **unsigned**, also with
  `fail_open: false`; and `nova pii erase` wrote an unkeyed `sha256(subject_id)` into the audit log
  (dictionary-reversible for an email address). **Upgrade; then `chmod 0600` an existing audit log
  (`$NOVAFABRIC_HOME`) and any `dek.db`/token file you did not let v0.108.0 narrow on open, and treat
  erasure entries written before the upgrade as still carrying the old digest (the log is append-only).**
  The dashboard fixes take effect in the shipped bundle of this release. Full list: CHANGELOG
  `[0.108.0]`.

  **Critical, fixed in v0.107.0.** In `nova server` ≤ v0.106.1 a principal with the
  `writer` role could overwrite any file the server process could write through
  `POST /v0/evidence` (`output_path`, or an absolute/`..` `run_id`), and
  auto-generated evidence signing keys were world-readable (0664). In `nova serve`
  ≤ v0.106.1 any non-admin issued token could obtain the admin session token by
  posting Rego that read `opa.runtime().env` to `/api/policy/check` (the default
  single-token laptop setup is already `admin`). **Upgrade; then rotate the serve
  token and any non-admin issued tokens, rotate an auto-generated
  `$NOVAFABRIC_HOME/keys/signing_key.pem`, and check server-writable files if
  untrusted writers had access.** Known limits: audit-log locking uses
  advisory `flock`, which NFS without lock support and Lustre without `-o flock`
  do not honour; the audit chain is unkeyed.

If you find a way to make any disabled-by-default surface reachable without
explicit opt-in, that is a vulnerability — please report it.

**Capsule secret scanning is pattern-based.** Every file in a Run Capsule is
scanned and matches are redacted before the capsule is digested and sealed, and
`redaction-proof.json` records what was scanned and redacted. That includes
`otel-genai-spans.json` from `nova capture --emit-otel-genai`, which is written
before the residual pass and the digest step, so it is scanned and covered by
the seal like every other capture file (its message content is exported only
with `--capture-content`, through that path's own redaction first). Files that
other commands add to a capsule after capture are not covered by its seal; see
[docs/architecture/run-capsule.md](docs/architecture/run-capsule.md). It does **not**
prove that a capsule holds no secret: formats with no rule (a password with no
name, URL or secret flag beside it, a named value shorter than 8 characters or made
of only letters or only digits, Azure keys, an AWS secret key with no key name next
to it, personal data) pass through. The
full list is in
[docs/architecture/run-capsule.md](docs/architecture/run-capsule.md#what-the-scanner-detects-and-what-it-does-not).
A secret in a format the pack *claims* to detect that survives into a finished
capsule is a vulnerability — please report it. A format on the "not detected"
list is a feature request.

**`nova server` does not scan uploads (works today).** `POST /v0/capsules` stores a
capsule as sent: no secret scan, no redaction, and `redaction-proof.json` is not required
or read. Secret scanning is the producer's step. See
[server deployment](docs/ops/server-deployment.md#uploads-are-not-secret-scanned-works-today).

**What `nova verify` proves, and what it does not (works today).**

- **Sealing is opt-in.** A capsule is sealed only once you run `nova seal init`
  (or configure `novaseal.yaml`); a default capture is unsealed. `nova verify`
  on an unsealed capsule exits 1 ("not sealed"): such a capsule carries no
  integrity evidence beyond its own files.
- **The signer is self-asserted unless you supply an anchor.** The signature is
  checked against the key or certificate carried in the envelope. Without a CA
  bundle (`--ca-bundle`, or `ca_bundle` in `novaseal.yaml`) `nova verify` exits 0
  and reports `identity_trust: self-asserted`: whoever held that key signed, and
  nothing binds the key to a person, organisation or machine. `nova verify
  --strict` exits 1 in that case. The same holds for an RFC 3161 timestamp
  without `--tsa-ca-bundle` (`timestamp_trust: unanchored`), see
  [Trust surfaces](docs/trust-surfaces.md#timestamp-trust-anchored-unanchored-absent-invalid).
- **What the seal covers.** The signed payload is the manifest (`capsule.yaml`),
  including `evidence_digests`: a SHA-256 of every regular file present when the
  capsule was sealed, apart from `.seal/` and `capsule.yaml` itself, which is
  bound by comparison with the signed payload. A changed or missing digested
  file, a substituted manifest, a symbolic link or special file, or a new file
  that a signed `*_ref` field names fails verification.
- **What it does not cover.** A file added after sealing that nothing signed
  names is listed as "not covered by the seal" and does **not** fail `nova
  verify`; do not rely on such a file. A seal shows the capsule is unchanged
  since it was sealed by that key, not that what the capsule records is true.

**Local WORM locks fail closed (ADR-0318).** If a configured `worm.db` (`LocalWormAdapter`, dev/test-only) cannot be
read, no capsule is deleted: every governed delete path and `nova retention` refuse with `worm_state_unavailable`.
In v0.107.0 and earlier, an unreadable or truncated `worm.db` was treated as "no locks". This does not make the local
adapter tamper-proof. For compliance retention, use object-store locks (S3 Object Lock, Azure immutable blob, GCS
Bucket Lock).

### Dashboard sign-in in `nova serve`

Status: works today, inside `nova serve`, which is experimental. `nova server`
has no dashboard and no cookie sign-in. There are no user accounts: whoever
presents a token or an unused link is signed in as that token, also where OIDC
variables are set.

**Signing in**

- A printed link carries a ticket that works once, for 10 minutes. It stands for
  the server token (`admin`), or, from `nova serve --new-link --scope
  read|operate`, for an issued token of that scope.
- The page sends the ticket, or a pasted token, to `POST /api/session`. It gets
  back a session cookie and a random page key, and stores only the key. A token
  for a server on another origin, or one for which no session could be opened,
  is held in the page's memory instead.
- The cookie (`nova_session_<port>`) is `HttpOnly`, `SameSite=Strict`, `Path=/`,
  with no expiry date of its own. It is `Secure` only when the server sees HTTPS:
  its own TLS, or a proxy named in `FORWARDED_ALLOW_IPS` that reports it.

**When a cookie counts**

Cookies are not separated by port, so another service on the same host can
receive this one. It counts only when all of these hold:

- `X-Nova-Session` carries that session's page key;
- the request has no `Authorization` header;
- `Sec-Fetch-Site`, if sent, is `same-origin`; otherwise the `host:port` of
  `Origin`, if sent, equals `Host`. A request with neither header passes this
  step, so the page key is what protects it.

There is no separate CSRF token. Another origin cannot send `X-Nova-Session`
without a CORS preflight, which `nova serve` does not allow. CORS is off unless
`NOVAFABRIC_SERVE_DEV_CORS` is on; it then allows four loopback development
origins, without cookies. A session has exactly the scope of its token and is
recorded in the audit log under that token's fingerprint.

**How a session ends**

- After 8 hours, or 30 minutes without a request that carries cookie and key (a
  page's own polling counts as use), or when the server restarts. Sessions are
  held in memory: at most 256, and 32 per token; the oldest is dropped first.
- **Disconnect** (`DELETE /api/session`, decided by the page key) ends the
  session, its unused stream and download tickets and its open streams, and
  revokes the topology-viewer tokens it asked for. It revokes no other token,
  also none that the session issued. If the request does not reach the server,
  the session lasts until a time limit.
- `nova serve --end-sessions` ends every session and unused link, and revokes the
  tokens of scoped links and topology viewers. Open session streams close at
  their next check (15 seconds by default, 30 at most). It does not change the
  server token: if that token leaked, replace it and restart the server.
- Revoking the issued token behind a session ends its access and its streams.
  Revoking any issued token also revokes the topology-viewer tokens it asked for,
  through a session or with a `Bearer` header. Viewer tokens asked for with the
  server token cannot be traced back to one request; they end at their time limit or with
  `nova serve --end-sessions`.
  A viewer token asked for with a `Bearer` header is not ended by **Disconnect**,
  which ends what a browser session asked for.

**Records and the sign-in limit**

- Signing in, signing out, a refused sign-in, `nova serve --new-link` and
  `nova serve --end-sessions` are written to the dashboard audit log
  (`session.sign_in`, `session.sign_out`, `session.refused`, `session.new_link`,
  or `issue_token` for a scoped link, and `session.end_all`), without tokens,
  tickets, page keys, cookies or source addresses.
- After 10 refused sign-ins within 60 seconds from one address,
  `POST /api/session` answers `429` with `Retry-After`. A token is then not looked
  at. A fresh link still signs in, and open sessions are not affected.
- An IPv6 /64 counts as one address, and so do all loopback addresses together.
  So another local user can block token sign-in from the same machine by sending
  wrong tokens; a fresh link still signs in. The address is the one the server sees:
  `X-Forwarded-For` counts only from a proxy named in `FORWARDED_ALLOW_IPS`, so
  behind a proxy that is not named there all clients share one limit.
- The log cannot be flooded by this: per address and window it takes one record
  of a `429` and 10 of requests from another origin (which use up no sign-in). Per
  window it takes in all at most 100 refused sign-ins, and at most 20 requests from
  another origin, counted apart so that they cannot keep a wrong token out of the
  log. The counts are held in memory.

**The two WebSockets** (`/topology/stream`, `/api/tv5/ws`) never read the cookie.
They need `Authorization: Bearer`, or a single-use ticket that lasts 30 seconds,
from `POST /api/stream-ticket`; `?token=` is not accepted. The token must hold
`read`. Before accepting, the server checks `Host`, and `Origin` where one is
sent: it must have the host and port of `Host`, or name a host listed with
`--allowed-host` (then any port). A socket is closed when its session is signed
out or ended, or its issued token stops being active.

**What this does not protect against**

- Whoever can read `.serve-token`, or has an unused link, or has both the cookie
  and the page key, has that access. Script that runs in the dashboard's own
  origin can use the session, although it cannot read the cookie; the
  Content-Security-Policy limits which scripts run there.
- **A time limit does not close a stream that is already open.** It goes on
  until sign-out, `--end-sessions`, revocation of an issued token, a restart or a
  disconnect. If you think a session was copied, run `--end-sessions`.
- A stream that a script opened with the server token, without a session, is
  closed by neither sign-out nor `--end-sessions`.
- Over plain HTTP, tokens, tickets, page keys and cookies can be read on the
  network. Use TLS for any non-loopback bind.
- The sign-in limit covers `POST /api/session` only. A wrong token sent to any
  other route is answered `401` with no limit and no record, so the limit does not
  protect a weak token. Keep a pinned `NOVAFABRIC_SERVE_TOKEN` long and random.
- A time limit, a restart and `--end-sessions` write no sign-out record. An audit
  log that cannot be written stops neither sign-in nor sign-out; the server's log
  says that the record was lost.

### What a capsule stores: model responses (changed in v0.109.0)

A capsule is evidence of what an agent did, so by default it stores model prompts and
responses in `model-calls.jsonl` after the capture-time secret scan, at every capture
level (works today): `NOVA_CAPTURE_LEVEL` does not change what the SDK and wire hooks
record, and no setting stops prompts (request messages) from being stored. A
metadata-only `minimal` level is **future design**. It is not a digest-only record:
treat a capsule as you treat the conversation it captured. `--pii-subject`
(experimental) tokenises the personal data its detector finds; `--capture-content`
governs only the OpenTelemetry span export.

**Since v0.109.0 more response bodies are stored** (experimental, ADR-0324). A call made
through `httpx`/`httpx2` or `requests` to a host the URL registry classifies as a model
provider (for example Mistral, Cohere, Together, Hugging Face Inference, Gemini, Vertex AI,
or an OpenAI-compatible server you register) now stores its response body, the
completion text, at every capture level, as OpenAI responses already were. Ollama
(`/api/chat`, `/api/generate`) and AWS Bedrock `Converse` responses are stored as well
(ADR-0320, ADR-0323). This is what lets `nova replay --mode mocked` serve those calls.

To stop storing the HTTP-layer bodies, set `NOVAFABRIC_CAPTURE_WIRE_RESPONSES=off` (`0`,
`false` and `no` also work). Those calls are then recorded without a response and a
strict replay refuses them (`ModelSurfaceNotServable`). The variable does not affect the
dedicated OpenAI, Anthropic, Ollama and Bedrock surfaces. Check what your capsules hold
before you share them, and see the CHANGELOG entry for 0.109.0 for the full list.

### Escape hatches — every safety default that an environment variable can turn off

These exist so an operator can make a deliberate, auditable exception. They were
**undocumented until 2026-09-10**, which is the part that mattered: a control you
cannot find is a control you cannot audit, and a deployment review that greps the
docs for its own risk surface would have missed them.

| Variable | Turns off | Consequence |
|---|---|---|
| `NOVAFABRIC_SERVER_INSECURE_NO_AUTH` | authentication | restores pre-ADR-0184 **anonymous admin** — every request is an administrator |
| `NOVAFABRIC_SERVER_I_KNOW_THIS_IS_PUBLIC` | the non-loopback refusal | this and the row above **combine**: `insecure_no_auth` on a non-loopback bind raises `InsecureBindError` unless this is also set. ADR-0184 makes anonymous admin on a network-reachable interface a *doubly*-explicit choice — this is the second half |
| `NOVAFABRIC_SERVE_PATH_ROOTS` | the `nova serve` path allowlist | Extra absolute directories, `:`-separated, that `nova serve` endpoints may read and write when a request names a path (evidence export, capsule migrate, policy sign/test, KG/lineage `capsule_path`, metadata rebuild). Without it, writes are confined to `$NOVAFABRIC_HOME/exports`, `$NOVAFABRIC_HOME/evidence` and `$NOVAFABRIC_EVIDENCE_DIR`, and reads also to `$NOVAFABRIC_HOME` and the capsule dir. This is an **allowlist**; the former denylist opt-out `NOVAFABRIC_SERVE_ALLOW_ANY_PATH` is no longer honoured. Reads never reach the server's own secrets (token stores, `.serve-token`, `.env`, `dek.db`, ratchet state, `config.yaml`, audit logs) nor, for source reads, key material |
| `NOVAFABRIC_SERVER_WEBHOOKS_ALLOW_INSECURE_URL` | webhook URL validation | permits insecure webhook destinations for the server webhook registry, an outbound path that leaves the trust boundary (the other outbound paths are listed under [Scope](#scope)) |
| `NOVAFABRIC_SERVER_DEMO_DEVICE_GRANT` | the device-grant guard | enables local/testing scaffolding whose `/approve` endpoint is **unauthenticated**. The code's own comment says it is off by default "so no production deployment exposes an unauthenticated role-approval surface" |
| `NOVAFABRIC_SERVER_REPLAYS_ALLOW_MOCKED` | the server's refusal to run a capsule's recorded command (experimental) | `POST /v0/replays` with mode `mocked` runs that command on the server host, for callers with the `admin` role. It runs only under bubblewrap: no network, a read-only file system, and reads limited to the server's Python installation, system programs and libraries and the job's own directories. It gets a fixed list of environment variables (program and library paths, locale, time zone), not the server's environment. Capsules are uploaded by writers |
| `NOVAFABRIC_ALLOW_SEALED_DELETE` | the sealed-capsule delete refusal | `DELETE /v0/capsules`, `bulk-delete` and `nova serve`'s `DELETE /api/runs` may delete a NovaSeal-sealed capsule (`.seal/` present), destroying sealed evidence. It never overrides a legal hold or WORM lock; deletions stay audited (experimental, ADR-0206) |
| `NOVAFABRIC_SERVER_CAPSULE_STORE_ALLOW_INSECURE_ENDPOINT` | the loopback-only rule for a plain `http` S3 endpoint (experimental capsule store) | capsules, and the S3 requests that carry them, may cross the network without TLS |

Each on/off variable in the table accepts `1`/`true`/`yes`/`on`, except
`NOVAFABRIC_ALLOW_SEALED_DELETE`, which accepts only `1`.

Already documented elsewhere, listed here so this table is the complete set:
`NOVAFABRIC_ALLOW_SCHEMA_SKEW`, `NOVAFABRIC_SELF_TRACE_ALLOW_REMOTE`,
`NOVAFABRIC_SERVER_I_ACCEPT_SHARED_CAPSULE_STORE`, and the `NOVA_BYPASS_NOTIFY_*`
family; and, re-checked 2026-11-27, four that were missing from this list:
`NOVAFABRIC_PROMOTE_INSECURE_SELF_SIGNED=1` (any self-signed promote signer is
accepted — development and tests only), `NOVAFABRIC_PROMOTE_BYPASS_AUDIT_OPTIONAL=1`
(promotion verification no longer requires a bypass's audit entry),
`NOVA_OBJECT_STORE_ALLOW_PLAINTEXT_READS` (an encrypted object store also returns
non-envelope, plaintext objects; each such read is logged) and
`NOVAFABRIC_SERVER_METRICS_EXEMPT` (`nova server`'s `/metrics` needs no
authentication). Re-checked 2026-12-31, three more that relax a default:
`NOVAFABRIC_SERVE_DEV_CORS` (`nova serve` allows cross-origin calls from four loopback
development origins; off by default), `NOVAFABRIC_SERVE_ALLOWED_HOSTS` and
`NOVAFABRIC_SERVER_ALLOWED_HOSTS` (comma-separated extra `Host` names that
`nova serve`, and an unauthenticated `nova server`, accept past their DNS-rebinding
guard; a listed name is also trusted as an `Origin`, on any port).

**If you operate a NovaFabric server, grep your deployment for these names.** A
set value is not a bug — it is a decision someone made, and it should appear in
your change record with a reason.

## FIPS 140-3 posture (ADR-0195 — accepted 2026-07-17)

**NovaFabric does not claim to be FIPS 140-3 validated or "FIPS compliant."**
FIPS 140-3 validation applies to cryptographic *modules*, not applications.
NovaFabric implements no cryptographic primitives of its own: every primitive
is delegated to the `cryptography` package (which calls OpenSSL) and stdlib
`hashlib`/`hmac` (which use OpenSSL where available). Whether a deployment
operates with a validated module is a property of the OpenSSL that deployment
links, plus the algorithm caveat below.

### Crypto inventory (verified against the tree, 2026-07-30; rows added 2026-12-31)

| Primitive | Where used | FIPS approvability |
|---|---|---|
| Ed25519 | NovaSeal envelopes/ratchet (`trust/novaseal/`), trust keyring, offline tokens (`server/offline_tokens.py`), hybrid-signature envelope default algorithm (`trust/novaseal/hybrid_signature.py`, ADR-0072), did:key + Verifiable Credentials (`trust/did.py`, ADR-0075), delegation-chain grants (`trust/delegation.py`, ADR-0106), transparency-log witness cosigning (`trust/novaseal/witness.py`, ADR-0097), jurisdiction site-seals (`compliance/sovereignty.py`, ADR-0077) | Approved as an algorithm (FIPS 186-5); **module coverage caveat below** |
| ECDSA P-256 (DSSE) | NovaSeal signing backend, RFC 3161 verification, x509 certificate-pinned signing identity's EC path (`trust/novaseal/x509_identity.py`, ADR-0055) | Approved (FIPS 186-4/186-5) |
| RSA-PSS-SHA256 (2048+) | x509 certificate-pinned signing identity's RSA path (`trust/novaseal/x509_identity.py`, ADR-0055) — added v0.91.0 | Approved (FIPS 186-4/186-5, SP 800-56B for key sizes ≥2048) |
| AES-256-GCM | Envelope encryption at rest (ADR-0185), key wrapping, cloud-KMS DEK wrap/unwrap (AWS KMS / Azure Key Vault / GCP KMS backends, `trust/novaseal/signing_backend.py`), encrypted PII values (`pii/envelope.py`) | Approved (SP 800-38D) |
| SHA-256 | Merkle trees (RFC 6962 evidence log + pairwise NovaSeal log — two incompatible constructions, do not mix), Merkle Mountain Range accumulator (`trust/novaseal/mmr.py`, ADR-0110 §NF-051), ledger/audit hash chains, CAS addressing, RFC 3161 | Approved (FIPS 180-4) |
| HMAC-SHA256 | Lifecycle-event/webhook signing (`events/signing.py`), keyed content digests (`capture/content_digest.py`), secret and masking match digests (`capture/secrets.py`, `masking/_pipeline.py`), PII subject pseudonyms (`pii/envelope.py`) | Approved (FIPS 198-1) |
| HKDF-SHA256 | Seal key ratchet (`trust/novaseal/ratchet.py`) | Approved (SP 800-56C) |
| RSA-OAEP-256 | Default key-wrap algorithm of the Azure Key Vault signing backend (`trust/novaseal/signing_backend.py`) | Approved (SP 800-56B) |
| RSA PKCS#1 v1.5 and PSS, ECDSA P-256/384/521, with SHA-256/384/512 (verification) | OIDC token verification in `nova server` (`server/auth.py`), RS256 delegation import (`trust/delegation_import.py`), RFC 3161 timestamp tokens (`trust/novaseal/tsa_trust.py`) | Approved (FIPS 186-4/186-5) |
| BLAKE3 (optional) | `storage/dual_object_store.py` acceleration, SHA-256 fallback exists | **Not approved** — leave the optional `blake3` package uninstalled in FIPS deployments |
| ML-DSA (post-quantum) | Registry slot only in the hybrid-signature envelope (`trust/novaseal/hybrid_signature.py`, ADR-0072 Phase 1) — **not implemented** there, so the "hybrid" envelope today signs Ed25519 only. Separately, `nova export-evidence --pq-key` can add an ML-DSA-65 signature beside an Evidence Bundle (experimental, via `cryptography`; `evidence/pq_signature.py`) | FIPS 204 algorithm; no claim of a validated module |

No ChaCha20 or bespoke primitives are used. Two legacy hashes appear, neither
as a signature or integrity primitive of NovaFabric's own (re-checked
2026-11-27): MD5 is computed only as the `Content-MD5` upload checksum the Azure
immutable-blob WORM adapter must send (`object_capsule_store/worm/azure.py`; the
object is addressed and checked by SHA-256), and SHA-1 only to match an RFC 3161
token's ESSCertID v1 signer-certificate hash, which RFC 2634 defines as SHA-1
(`trust/novaseal/tsa_trust.py`). `nova verify` accepts ESSCertID v1 tokens; a
v2-only check exists as a parameter of the Python verifier but no CLI option
sets it.

### Operating with a validated module (documented intent — not a tested claim)

- The PyPI `cryptography` wheels statically link their **own, non-validated**
  OpenSSL. A FIPS deployment must build `cryptography` from source against the
  system OpenSSL 3.x with the FIPS provider installed and enabled; non-approved
  algorithms then fail at call time instead of silently degrading.
- Stdlib `hashlib`/`hmac` ride the same system OpenSSL in CPython builds linked
  against it.
- Do not install the optional `blake3` package (the SHA-256 fallback engages
  automatically).
- Verifying that the module actually runs in FIPS mode is a deployment
  responsibility; NovaFabric documents the recipe and certifies nothing.
  This recipe is **documented intent** until a FIPS-mode deployment has
  actually been exercised.

### The Ed25519 caveat, stated plainly

FIPS 186-5 (2023) approves EdDSA including Ed25519, but as of this writing the
widely deployed **validated** OpenSSL FIPS providers (3.0.x line) do not list
EdDSA among approved services — check the approved-algorithm list of your
specific validated module. Where the module lacks approved EdDSA:

- capsule signing has a FIPS-friendly profile — the **ECDSA P-256 DSSE** path;
- the **ed25519-only surfaces** (offline tokens, trust keyring, NovaSeal
  envelope/ratchet) have no P-256 alternative today and either operate
  non-approved or are unavailable in a strict FIPS deployment. This is a
  known, documented gap; algorithm agility for those surfaces would be its
  own ADR.
