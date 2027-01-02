# NovaFabric REST API Reference

**Status:** experimental. Every route below is implemented and mounted by the current code, but
`nova serve` itself needs `--experimental` and this API is unversioned (no lifecycle promises; see
the [Deprecation register](#deprecation-register-adr-0188)). The tables come from the live
`nova serve` FastAPI route table (`src/novafabric/serve/app.py`), and
`tests/docs/test_api_reference_matches_routes.py` fails CI when a row names a route the app does
not mount, or a mounted route has no row.

The `nova serve` dashboard server exposes **313 HTTP routes** and **2 WebSocket routes**: 211 in
the generated tables, 16 in the hand-maintained
[dashboards section](#dashboards-saved-views-filter-bar-evidence-cart-and-replay-workspace-experimental),
2 in [Browser sessions](#browser-sessions-the-dashboard-link-and-its-cookie), 81 in
[Console read operations](#console-read-operations-experimental), and the 3 TV-5 HTTP routes plus both WebSockets in
[Conditional routes](#conditional-routes-tv-5-and-websockets-experimental). That is every route
`nova serve` can mount across its flags. Some are conditional: `GET /` exists only when no dashboard
is mounted; `--topology` adds `/api/topology/*`, `/topology/*`, `GET /metrics/stream` and
`WS /topology/stream`; `--topology` or `--tv5` adds `/api/tv5/*`; `--console-read` adds
`/api/console/read/*`. The authorization table
classifies all 313 HTTP routes. All require a valid auth token except the eight `public` routes: `POST` and `DELETE /api/session` (they check the link ticket, token or cookie themselves), the probes `GET /api/health`, `GET /livez` and `GET /readyz`, the API docs `GET /api/docs` and `GET /api/openapi.json`, and `GET /` (the placeholder served when no dashboard is mounted). Two of them say less without a token: see [What a caller without a token gets](#what-a-caller-without-a-token-gets). The multi-user `nova server` API is specified separately in `api/openapi.yaml`.

## Authorization (ADR-0228, experimental)

A valid token is necessary but no longer sufficient. Every route carries one of four scopes,
enforced by a single declarative table (`src/novafabric/serve/authz.py`):

| Scope | Reaches | ADR-0027 layer |
|---|---|---|
| `read` | every read-only endpoint, **including the `POST` routes that only compute and return** — `/api/query`, `/api/policy/check` (packaged policies only), `/api/mcp/scan`, `/api/kg/blast-radius`, and the whole `/api/compliance/export/*` family | Layer A |
| `operate` | bounded, reversible mutations — register, promote, score, placing a hold, incident, ingest | Layer B |
| `admin` | irreversible or privilege-affecting — capsule/run deletion, releasing a legal hold, PII erase, seal bypass, signing, key ratchet, role and token management, and the `forensic`/`semantic`/`exact` replay routes (none of the three re-executes the workload; each writes a replay result beside the capsule) | Layer C |
| `audit` | everything `read` reaches **plus** `GET /api/audit`, `GET /api/reports/dashboard-audit`, `GET /api/reports/policy-audit` (and their `/export`), `GET /api/policy/recent-decisions`, `GET /api/policy/explain`, `GET /v1/kg/audit` — and **never** `operate` or `admin` | orthogonal |

`admin` ⊇ `operate` ⊇ `read`, and `admin` also reaches `audit`. Insufficient scope returns
**403** with the required and held scope in `detail`, and appends an `authz.denied` record to
the dashboard audit log. A missing or unrecognised credential on a classified route still
returns **401**, and writes nothing.

Two rules sit on top of the table:

- **A derived route is never weaker than its base.** `GET /api/reports/{report_id}/export` needs the scope of `GET /api/reports/{report_id}`: exporting `dashboard-audit` or `policy-audit` needs `audit`, exporting `api-key-inventory` needs `admin`, and an unknown report id needs `admin` (so a non-admin gets 403, not 404).
- **Rego the server did not ship needs `admin`.** `POST /api/policy/check` with a non-blank `policy_source`, and `POST /api/policy/test` with a `bundle_path`, return **403** below `admin` (audited like any other denial). A `read` credential evaluates and tests the packaged policies only.
- **A signing key the request names needs `admin`.** `POST /api/evidence/{run_id}` with a `key_path` returns **403** below `admin`; without it, `operate` exports with the server's default key.

### Server paths in responses

Only an `admin` credential gets an absolute server path. Every other scope gets the path
relative to the server user's home (`~/...`) or, outside it, the last component alone. That
form is for display: it cannot be sent back, or pasted into a command in place of the full
path. It applies to `capsule_dir` (`GET /api/runs`), `db_path` (`/api/health`, `/api/kg/status`,
`/api/doctor`), `bundle_path` (`POST /api/evidence/{run_id}`, `/api/policy/test` and its
`output`, `/api/policy/list`), `policy_db`, `capsule_directory` (`/api/aibom/status`), the
`directory` of `/api/infra/backups`, the `source` of `/api/infra/collector`, `socket_path`
(`/api/ops/daemon-status`), the path details of `/api/doctor`, the saved-view routes
(`views_dir`, `path`, `deleted`, warnings and refusals) and the knowledge-graph notes.

It also applies to `capsule_path` (the run listings, search, the live run stream,
`GET /api/runs/{run_id}` and `/api/assure/{run_id}`), `capsule_dir` (`/api/alerts/recent`), the `reasons` of
`/api/runs/{run_id}/ledger`, `replay_dir` (`/api/runs/{run_id}/replayability`), `data_dir`
(`POST /api/compliance/audit/report` and the `audit-report.json` of `POST /api/compliance/audit/bundle`), `path` (`POST /api/aibom/generate`), `kg_path` and
`capsule_base` (`POST /api/kg/ingest`, `/api/kg/ingest-all`), `db_path` (`/v1/kg/audit`) and
every path in the text of audit records (`/api/audit`, `/api/policy/explain`, the
`dashboard-audit` report and its export). The stored records are not changed. What a run
itself recorded, such as its command line and working directory, is returned as captured.

The reason why a capsule was left unsealed (`metadata.finalization_error` in its manifest) can name any
file of the server. Below `admin`, `GET /api/runs/{run_id}`, `GET /api/runs/{run_id}/file/capsule.yaml` and the
`capsule.yaml` in the archives of `POST /api/compliance/export/rocrate` and `POST /api/compliance/audit/bundle`
give a fixed text in its place (see [Archives below `admin`](#archives-below-admin)).
An Evidence Bundle (`GET /api/evidence/{bundle_id}/download`) is a signed copy of the capsule and
cannot be masked: its digests cover every file. So below `admin` the download and its ticket
answer **403** for a bundle that holds a file or folder hidden by its name (`.seal/` aside) or the
recorded reason, in any of its capsules, and for one the server cannot look into. Every other
bundle downloads as before. A run statement that records a hidden file as not covered by the seal
(its path and digest, not its content) refuses the download too, and one that cannot be read counts
as not checked. `GET /api/evidence/{bundle_id}` leaves hidden files out below `admin` and counts them.
Below `admin`, `POST …/evidence/{bundle_id}/verify`, `POST /api/runs/{run_id}/verify` and the
`seal_notes` of `POST /api/evidence/{run_id}` write a hidden file as `(hidden file N)` under the folders
above it, so the run's lists and `seal_notes` keep their length; a bundle `errors` line that names one
keeps only which check failed, and equal lines are given once *(experimental)*. So do
`not_covered_by_seal` of `/api/runs/{run_id}/trust-radar` and of `/api/assure/{run_id}`, the names
in `inputs` and `outputs` of `GET /api/runs/{run_id}`, and
`first_divergence.path` of `/api/alerts/recent`; a line of the assure report's `integrity_detail` or
`completeness_detail` that names one keeps only which check failed *(experimental)*. A file added after
sealing counts too: a bundle of a sealed run that `nova ledger anchor` wrote `.ledger/` into afterwards
is refused with 403 below `admin`, also for `operate`. An `admin` token gets any bundle, and so does reading the file in the
server's evidence folder on its host *(experimental)*.

Whoever asks, every `opa` that `nova serve` (or the CLI) starts is **sandboxed**: it gets no environment from the server except a fixed `PATH`, and runs with an OPA capabilities file derived from the installed binary minus `opa.runtime`, `http.send` and `net.lookup_ip_addr`, with no network allowed. Rego that calls one of those fails to compile and the decision is a deny whose `reason` names the undefined function. If the capabilities cannot be derived (an `opa` too old for `opa capabilities --current`), nothing is evaluated and the decision is a deny. Request-path evaluations run in a worker thread with a 10 s timeout per `opa` call.

**The default is unchanged:** the `.serve-token` holds `admin`, as does any token issued before
this landed (a `tokens.jsonl` record with no `scope` field). Mint a narrower one with
`POST /api/admin/tokens` with a `scope` field and `"confirmed": true` (without it the answer is
**400** and nothing is minted). The scope must be exactly `read`, `operate`, `admin`
or `audit`; anything else is refused with **422** and nothing is stored. A stored record whose
`scope` is not one of those (for example a hand-edited typo) holds **no** scope: it is refused with
403 on every non-public route, and `GET /api/admin/tokens` lists it as `none`.

The audit fingerprint of the server token (`actor_token_fp` in route records,
`session_token_fingerprint` in `GET /api/admin/tokens`, `user.uid` in the SIEM export) is 12 hex
characters of a domain-separated SHA-256 of the token. It is stable, and it is never a prefix of
the token.

### `?token=` is refused on plain HTTP routes

**Behaviour change in v0.111.0 (experimental):** a plain HTTP request whose only credential is
the `?token=` query parameter gets **401** with `WWW-Authenticate: Bearer error="invalid_request"`
and the detail "?token= is not accepted; send the token as Authorization: Bearer <token>, or open a
live stream with a ticket from POST /api/stream-ticket". v0.110.0 announced this with a
`Deprecation` header. The four live-stream routes kept `?token=` longer and now refuse it too (see
[below](#live-streams-tickets-and-token-re-checks)). A token in a URL ends up in browser history,
server and proxy logs, and `Referer` (RFC 6750 §2.3 and §5.3); a header does not. Each refusal of a
plain HTTP request is counted in `nova_query_token_requests_total{app="serve",route=…}` on
`/metrics` (without `prometheus-client`, one warning is logged at most every ten minutes). A request
with a `Bearer` header is unaffected; a stray `?token=` next to it is ignored.

Page links such as `/dashboard?token=…` and `/topology/?token=…` no longer sign in: the browser app
only removes the token from the address bar. Use a link `nova serve` printed
([Browser sessions](#browser-sessions-the-dashboard-link-and-its-cookie)) or paste the token into the
connect form. The live streams are covered [below](#live-streams-tickets-and-token-re-checks).

Send `Authorization: Bearer <token>` from scripts and `curl`. For a browser download, which cannot
send a header, mint a single-use ticket with `POST /api/evidence/{bundle_id}/download-ticket` and
follow its `download_url` (`?ticket=`, valid once for 60 s, for that bundle only).

### Browser sessions: the dashboard link and its cookie

**Works today (experimental).** The links `nova serve` prints and opens carry `?ticket=`, a
**link ticket**, instead of the token. It works once, within 10 minutes, on the server process that
printed it. The page removes it from the address bar and exchanges it:

| Method | Path | What it does |
|---|---|---|
| `POST` | `/api/session` | Takes `{"ticket": "…"}`, or an `Authorization: Bearer` token, and sets the session cookie. Answers `{"expires_in": 28800, "page_key": "…"}`; **401** for a used, expired or unknown ticket or token. A page that already holds a page key sends it as `X-Nova-Session`, and that sign-in is [continued or ended](#signing-in-again). **429** with `Retry-After` after too many refused sign-ins from one address. |
| `DELETE` | `/api/session` | Ends the session and clears the cookie (the dashboard's Disconnect), and with it the session's unused [stream tickets](#live-streams-tickets-and-token-re-checks), its open live streams and the `topology-viewer` tokens it asked for. The page key decides which session that is, so it also works with the cookie of a session that was just replaced, or with none. A cookie that by now belongs to another sign-in is left as it is, and so is that sign-in. **403** when the cookie's session is live and the page key ends nothing. A successful answer carries `Clear-Site-Data: "cache"` *(experimental)*. |

The cookie `nova_session_<port>` is `HttpOnly`, `SameSite=Strict` and `Path=/`. It is a session
cookie (no `Max-Age`). The server ends the session after 30 minutes without a request, and after
8 hours however much it is used (a page that refreshes itself counts as using it). It is
`Secure` over HTTPS, including behind a TLS proxy listed in `FORWARDED_ALLOW_IPS`; over plain HTTP on
loopback a browser would not keep a `Secure` cookie, so it is not set. `nova serve` trusts no proxy's
`X-Forwarded-*` headers unless that variable names it (for a proxy on the same host,
`FORWARDED_ALLOW_IPS=127.0.0.1`). A session stands for the token it was opened with: same scope, same audit
fingerprint, and it stops working when an issued token is revoked. Sessions are held in memory, so
a server restart ends them; so does `nova serve --end-sessions`, below.

**Records and limit.** Sign-in, sign-out and refused sign-ins are written to the dashboard audit
log as `session.sign_in`, `session.sign_out` and `session.refused`, without what was presented.
After 10 refused sign-ins (**401**) within 60 seconds from one address, `POST /api/session` answers
**429**: a Bearer token is not looked at until the window has passed, a fresh link ticket still
signs in, and open sessions go on. An IPv6 /64 is one address, and all loopback addresses are one:
another local user can block token sign-in from the same machine, while a link still works. Behind a
reverse proxy that is not named in `FORWARDED_ALLOW_IPS`, all clients are one. The limit covers this
route only.

**The cookie alone opens nothing.** Cookies are not separated by port, so another service on the
same host receives it. The request must also carry, as `X-Nova-Session`, the session's **page key**:
the `page_key` the exchange answered with, which the dashboard keeps in its own origin's storage.
It must also come from a page of this server: `Sec-Fetch-Site: same-origin` or, where a browser
sends no fetch metadata, an `Origin` that matches `Host` (a reverse proxy must then pass `Host`
through). `/api/session` needs the header (any value while opening a session) and the same origin
check, or answers **403**. Signing in again with the page key the page holds, and the same token,
keeps that key, so other tabs stay signed in; without it the earlier session is left to expire. A request with an `Authorization` header ignores the cookie, so
scripts, `curl` and the CLI are unchanged. `EventSource` and WebSocket cannot send the page key, so
the live streams use stream tickets.

**Another link.** A link works once. `nova serve --new-link` (with `--topology` for a topology
link, `--port` for another port) prints a new one for the server already running, under the same
10-minute, single-use rule. It sends the server nothing: it leaves the digest of the ticket, as an
empty file of mode 0600, in `$NOVAFABRIC_HOME/serve-links` (mode 0700), and the server takes it from
there, once; so it needs the server's `NOVAFABRIC_HOME` and user, and takes nothing from a `serve-links`
directory that another user owns or can write to. A link that was used, has expired or
is unknown opens the connect screen, which says so and names the command. The token can be pasted
there instead.

**A link with less than admin.** A link holds the server token's `admin` scope unless it is made
with `nova serve --new-link --scope read` or `--scope operate`. The command then issues a token of
that scope, labelled `dashboard-link`, and the link's session stands for it: routes above the scope
answer **403**, `GET /api/admin/tokens` lists it, and revoking it ends the session. Only that token's
digest is stored. It is derived from the server token and the ticket, so whoever holds the link gets
the session and never a token; the entry in `serve-links` has its own name, so a server older than
this option refuses the link rather than taking it for an admin one. Links the server prints or opens
itself are `admin`.

**Signing everyone out.** `nova serve --end-sessions` ends every session and unused link of the
running server, without restarting it; it needs the server's `NOVAFABRIC_HOME` and user. It writes a
new mark to `$NOVAFABRIC_HOME/serve-sessions-ended`, which the server reads on its next request (and
while that file cannot be read, no session is honoured). It also revokes every token labelled
`dashboard-link`, which exists only to back such a session, and every token labelled `topology-viewer`,
the short-lived ones for a viewer on another origin. An event stream or WebSocket that one of those
sessions opened is closed at the server's next [re-check](#live-streams-tickets-and-token-re-checks),
within 15 seconds by default. Other tokens stay valid: a script that holds one, a token the dashboard
holds in memory, and a stream opened with a token and no session are not cut. Revoke an issued token to
end its access.

**Signing out** (**Disconnect**, `DELETE /api/session`) does the same for one session, at once: it closes
the streams that session opened and revokes the `topology-viewer` tokens it asked for (audited as
`revoke_topology_credential`), also when the session had already reached its time limit or been pushed
out by newer ones. Other sessions, and viewer tokens asked for with an `Authorization`
header, are not affected. A restarted server no longer knows which session asked for a viewer token, so
a sign-out does not revoke those from before the restart; they expire within 15 minutes. If the token store cannot be written, the session still ends, the server logs
a warning, and such a token works until it expires, within 15 minutes.

<a id="signing-in-again"></a>
**Signing in again** with the page key, also after a time limit ended the session: with the same token the
page key stays the same, and a later sign-out also ends what the earlier sign-in left open. With another
token (such as a `--scope read` link after an admin one) the earlier sign-in is ended first, as by signing
out. **Without the page key the server cannot tell that it is the same browser**, because the cookie alone
proves nothing: the earlier sign-in's open streams then stay open, and a later sign-out does not close
them. That is the case for a page that has gone back to the connect form because its session ended: it no
longer holds the key. Close the pages that were open before, or run `nova serve --end-sessions`.

**A pasted token** is exchanged the same way (`POST /api/session` with `Authorization: Bearer`), and
the dashboard stores only the page key; a token stored by an earlier version is removed when it
starts. The exchange needs the page and the server to be one origin: a dashboard pointed at another
server holds the token in memory only, so a reload asks for it again.

### Live streams: tickets and token re-checks

**Works today (experimental).** `GET /api/runs/stream` and `GET /metrics/stream` (Server-Sent
Events) and the WebSockets `/topology/stream` and `/api/tv5/ws` stay open, and the browser APIs
behind them cannot send a header. A client opens one with a **stream ticket**:

```bash
curl -X POST http://127.0.0.1:4321/api/stream-ticket \
  -H "Authorization: Bearer $TOKEN" -H "content-type: application/json" \
  -d '{"stream": "runs"}'      # runs | metrics | topology | tv5
# {"ticket": "…", "stream": "runs", "expires_in": 30}
```

Then connect with `?ticket=<ticket>` (`/api/runs/stream?ticket=…`). A ticket works once, for the
stream it names, within 30 seconds, on the server process that issued it (tickets are held in
memory, and `nova serve` runs one process); a used, expired or unknown ticket is **401** (WebSocket close
`4401`). Ask for a new one before every reconnect. `runs` and `metrics` need a `read` token.
A ticket asked for with a [session cookie](#browser-sessions-the-dashboard-link-and-its-cookie) is
also refused once that session has ended: by sign-out, `nova serve --end-sessions`, a sign-in with
another token, or its time limits. All but the time limits also close the streams that session has open;
a page left on screen keeps its stream.
`topology` and `tv5` take the server token or an issued token that holds `read` or more (*experimental*,
since v0.121.0; before it they took the server token only and an issued token got
**403**). A script that can set headers can still open the two event streams with `Authorization: Bearer`.

The server re-checks the issued token and the browser session behind an open event stream or WebSocket
every 15 seconds and ends it when the token is no longer active (revoked, or past its `expires_at`) or the
session was ended by `nova serve --end-sessions` (WebSockets close with `4401`). A revocation through
`DELETE /api/admin/tokens/{fingerprint}` on the same server, a sign-out, or a sign-in with another token
([when it has the page key](#signing-in-again)) ends it at once. Set the interval with
`NOVA_SERVE_STREAM_RECHECK_SECONDS` (more than 0, at most 30). The server token has no record in
the token store: a stream opened with it and no session lasts as long as the server does.

**WebSocket `Origin`.** A browser says which page opens a socket. Both WebSockets refuse one whose
`Origin` names neither the same host and port as `Host` nor a
[listed host](cli-reference.md#allowed-hosts) (close code `4403`). A client that sends no `Origin`
is not affected. A reverse proxy passes the public `Host` on, or, if it rewrites `Host`, the public
name is listed with `--allowed-host`.

**Open streams.** One token holds at most 32 event streams and WebSockets together; one more is
refused with **429** (WebSocket close `4429`). `NOVA_SERVE_MAX_STREAMS_PER_CREDENTIAL` sets
another number.

A dashboard connected to a server without `POST /api/stream-ticket` (older than 0.114.0) shows
"Live updates need server >= 0.114.0" on the Runs list; the list then changes only when reloaded.

**Removed:** `?token=` on the four stream routes, deprecated in 0.114.0, is refused: **401** on the
event streams, close code `4401` on the WebSockets. Use a stream ticket, or send
`Authorization: Bearer` from a client that can set headers (for a WebSocket, the server token or an issued
token that holds `read` or more).

The server redacts `token` and `ticket` values, and those of parameters named like a secret,
a password, an API key or the session page key, in uvicorn's log lines, also when the app runs
under your own uvicorn with its access log on. A percent-encoded name, or such a parameter encoded
inside another value, is redacted too. A reverse proxy in front keeps its own logs.

### Cross-origin dashboards (development CORS)

`nova serve` answers no other origin by default: the dashboard it serves needs none. A dashboard
on another loopback port (`npm run dev` in `ui/dashboard`, or the dashboard of a second
`nova serve`) is refused by the browser until the server it talks to is started with development
CORS on *(experimental; releases up to v0.122.0 allow these origins without the variable)*:

```bash
NOVAFABRIC_SERVE_DEV_CORS=1 nova serve --experimental
```

`1`, `true`, `yes` or `on` allow `http://localhost:4321`, `http://127.0.0.1:4321`,
`http://localhost:4322` and `http://127.0.0.1:4322` (methods `GET`, `POST`, `DELETE`), and no other
origin; anything else leaves it off. Every route still needs its token. `nova server` sends no CORS
headers at all.

The `nova serve` API is outside the `/v0` [Deprecation register](#deprecation-register-adr-0188),
so this deprecation has no register row or `Sunset` date.

### Paths in requests

Fields that name a server-side file or directory (`output_path`, `key_path`, `cert_path`,
`db_path`, `source`, `output`, `capsule_path` (body, and the `?capsule_path=` query of
`GET /api/assure/{run_id}`), `capsule_base`, `bundle_path`, `target_db`, a non-built-in
compliance `profile`, and an `/api/ingest-capsule` `run_id` that contains a `/`) are
confined to allowlisted roots. A **write** may target only `$NOVAFABRIC_HOME/exports`,
`$NOVAFABRIC_HOME/evidence` or `$NOVAFABRIC_EVIDENCE_DIR`. A **read** may also target
`$NOVAFABRIC_HOME` and the server's capsule directory. Each path is resolved, symlinks included,
before it is checked. A `..` segment, or a path that resolves outside the roots, is refused with
**403**. An empty path, a NUL byte, a path of more than 4,096 characters or 128 segments, or a
folder where a file is to be written (`output_path`, `db_path`, `target_db`) is refused with **400**. A file to be written that is already in a capsule
under a legal hold or WORM lock is refused with **409** (experimental); a new one is added.
In the evidence folder (`$NOVAFABRIC_EVIDENCE_DIR`, else `$NOVAFABRIC_HOME/evidence`) a bundle is listed and downloaded
by its file name, so the `output_path` of `POST /api/evidence/{run_id}` is refused with **409** there unless the file name
is exactly `<run_id>.zip` and no folder between the evidence folder and the file has a name ending in `.zip`. A symlink is
followed first. Anywhere else under a write root any file name is accepted; if the evidence folder is
set to `$NOVAFABRIC_HOME/exports`, relative paths land in it and follow this rule. Relative paths are taken from
`$NOVAFABRIC_HOME` (reads) or `$NOVAFABRIC_HOME/exports` (writes). Operators add directories with
`NOVAFABRIC_SERVE_PATH_ROOTS` (absolute paths, `os.pathsep`-separated).
`NOVAFABRIC_SERVE_ALLOW_ANY_PATH` is no longer honoured.

The same roots bound **run ids**. An entry of the capsule directory that is a symlink is
never listed by `/api/runs`, `/api/runs/search`, the reports, the cost report or any other
route that scans capsules. Named directly (`/api/runs/latest`), it is served only when it
resolves inside the read roots; otherwise every `{run_id}` route answers **403**. A capsule
whose top level holds a symlink or a special file (FIFO, socket, device) is refused with **403**,
and a symlinked or special file in a *sibling* capsule is read as absent by every scanning route.
See [Links inside a capsule are never followed](concepts.md#links-inside-a-capsule-are-never-followed-works-today).

A route that shows a run, its files or its records holds that directory until it has answered
(works today). So do the RO-Crate export, `POST /api/evidence/{run_id}`, the evidence cart preview
and export, AI-BOM generation, `POST /api/ingest-capsule` with a `run_id`, the capsule comparison and
compliance posture reports, and a route that takes the run as `capsule_path`. When the
directory is replaced, removed or made a link in the meantime, the answer is **409**
`Not shown: run changed while reading, retry.` An evidence export then publishes no bundle, and no
`aibom.json` is written to what took the run's place. A change inside the directory, such as a new
score or a redaction, is not a replacement. On a route that writes, a 409 can follow a write that
already happened: read the run again before you repeat the request.

`nova server` holds the run directory the same way (works today): on `GET /v0/capsules/{run_id}`,
`POST /v0/capsules`, `GET /v0/capsules?cursor=` with an offset cursor, `POST
/v0/capsules/{run_id}/scores`, `POST /v0/evidence`, `POST /v0/seal/{capsule_id}/verify`, `GET
/v0/runs/suggest-register` and the job that `POST /v0/replays` starts. The answer is **409**
`run_changed` with the same message; a replay job ends `failed` with it. `DELETE
/v0/capsules/{run_id}` and `POST /v0/capsules/bulk-delete` refuse an entry that is a link (**400**,
per item in a bulk delete) and delete only the directory they checked: one that changed in the
meantime is left where it is, with `run_changed`.

`nova serve`'s `DELETE /api/runs/{run_id}` does the same (works today): **400** for an entry that
is a link, and **409** `run_changed: ...` when the directory changed after it was found. `nova
capsule delete` then exits 1, and a retention purge records the capsule as skipped or failed.

A **read** never reaches the server's own secrets, even inside a root: the token stores
(`tokens.jsonl`, `.serve-token`, `.server-token`), `.env`, the PII key store (`dek.db`, its
SQLite sidecars and the row copies in `dek-row-backups/`), the NovaSeal ratchet state, `config.yaml` and the audit logs are refused with
**403**, and so is a directory that contains one of them (`$NOVAFABRIC_HOME` itself, for
example). A source read (`source`, `capsule_path`, `capsule_base`, `bundle_path`, `profile`)
also refuses key material: `$NOVAFABRIC_HOME/keys`, the NovaSeal keyring, and any `*.pem` or
`*.key` file. `key_path`/`cert_path` may name key material, which the server uses to sign and
never returns.

Values a route joins onto a server directory as one name (`node_id` on `/api/seal/ratchet/*`,
`capsule_id` on `/api/seal/sigstore/*` and `/api/seal/{capsule_id}/...`, `run_id` on
`/children` and `/validate-distributed`) are refused with **400** if they contain `/`, `\`,
`..`, a NUL or other control character, are absolute, or are longer than 255 bytes (one rule,
shared with `nova server`'s `/v0` routes and `nova import`); an evidence-cart `cart_id` must match `[A-Za-z0-9_-]+`
(**422** otherwise). Ratchet responses never include the chain key.

### Error text of the export and evidence routes

A refusal or failure of the compliance export, evidence export, evidence cart and evidence bundle
routes answers with a short fixed message, `capsule <run id>:` where there is one, and an error
reference. It does not repeat the underlying exception or name a server directory; search the server
log for the reference to get the detail.

A policy denial of an evidence cart export (403) also carries a rule id and a sentence from this
fixed set; the decision's own reason is in the audit log, not in the answer:

| Rule id | Meaning |
|---|---|
| `policy.denied` | the export policy refused this export |
| `policy.engine_missing` | a policy is required and `opa` is not installed |
| `policy.engine_error` | the policy engine could not evaluate the export policy |
| `policy.timeout` | the policy engine did not answer in time |
| `policy.not_boolean` | the export policy did not answer true or false |

A promotion denied by policy (403 or 412) carries the same rule ids, with "promotion" in place of
"export".

Other refusals follow the same rule when the underlying error could quote a server path, an OS or
library error, subprocess output or a policy's text: the answer is a fixed message with an error
reference. Messages that only repeat values of your own request (an unknown asset, a query clause)
are returned as they are.

### Archives below `admin`

*Status: experimental.*

`POST /api/compliance/audit/bundle` and `POST /api/compliance/export/rocrate` need `read`. Both
archives hold the run's files, `inputs/` and `outputs/` included. For a
scope below `admin` their archive also differs from the capsule:

- `capsule.yaml` holds the fixed text above in place of `metadata.finalization_error`. Where that
  changes the file, `.seal/manifest.dsse` is left out too, because the signed copy of the manifest
  holds the recorded text.
- Files and folders whose name starts with `.` are left out. The `.seal/` folder stays.

An archive that lacks something says so: the bundle has a `LEFT-OUT.txt` member, and the crate's
root entity has a `novafabric:leftOut` list. Both give counts, not the names of hidden files.
`nova verify` on the extracted files reports a sealed file that was left out as missing, and cannot
verify a seal whose envelope was left out. An `admin` token and the CLI (`nova audit bundle`,
`nova export-rocrate`) leave none of this out. The response fields are the same for every scope.

### Capsule files and symbolic links

No route returns the target of a symbolic link planted in a capsule.
`GET /api/runs/{run_id}/file/{path}` answers **404** for a link or a special file; a capsule
with a link at its top level is refused with **403** by every `/api/runs/{run_id}/...` route;
`POST /api/compliance/export/rocrate`, `POST /api/compliance/audit/bundle` and
`POST /api/compliance/examiner/bagit` answer **409** for a capsule whose redaction is skipped or
unproven, unless the body holds `"allow_unsafe_skips": true`. That field needs the `operate`
scope: **403** for a `read` or `audit` token, while the same export without it stays `read`. The
audit bundle's **409** names the refused capsule. See
[the redaction gate](cli-reference.md#redaction-gate-of-the-capsule-exports).

`POST /api/compliance/export/rocrate` answers **422** for a capsule holding any link. See
[Concepts: links inside a capsule](concepts.md#links-inside-a-capsule-are-never-followed-works-today).

### Single-actor promotion into a protected stage

`POST /api/assets/{name}/{version}/promote` and `POST /api/assets/{asset_id}/promote` apply the
same ADR-0312 gate as `nova promote direct`: `production` needs an explicit `promote_direct`
policy allow, and `force` does not bypass it. Without one, the answer is **403**. Without OPA there
is never an explicit allow. Reach `production` through `nova promote propose` + `approve`. The
policy subject is `serve:<credential fingerprint>`, not the request's `actor` field.

Registration is not a way in either. `POST /api/assets` registers every asset as
`development`; a spec that declares any other `status` is refused with **422** (audited as
an error) and `POST /api/assets/register-from-yaml` answers `ok: false`. The same answers
refuse a spec with more than 10,000 `dependencies`, which `nova server`'s `POST /v0/assets`
refuses with **422** too *(experimental)*. A version that was
ever in production cannot be registered again (**409**). A rollback restores, without a
policy decision, only a version whose *current* registration has production history; see
[`nova rollback`](cli-reference.md#nova-rollback-name---actor-id).

### Confirmation on state-changing routes

Nineteen `POST` routes refuse to act unless the JSON body carries `"confirmed": true`; without it
they answer **400** and change nothing:
`/api/admin/tokens`, `/api/admin/rebuild-metadata-db`, `/api/admin/reindex-runs`, `/api/assets`,
`/api/assets/{asset_id}/approve`, `/api/assets/{asset_id}/eval`,
`/api/assets/{asset_id}/promote`, `/api/assets/{name}/rollback`,
`/api/assets/{name}/{version}/eval`, `/api/assets/{name}/{version}/promote`,
`/api/compliance/erasure/request`, `/api/evidence/{run_id}`, `/api/evidence/cart/export`,
`/api/runs/{run_id}/redact`, `/api/seal/ratchet/rotate`, and the four
`/api/runs/{run_id}/replay/{dry-run,exact,forensic,semantic}` routes. The flag is a guard
against an accidental click, not an authorization step: the scope check
runs first.
`rebuild-metadata-db`, `reindex-runs` and `ratchet/rotate` accept only the JSON boolean `true`:
a string such as `"false"` is answered **400**, as a missing flag is.

### Body field types (works today)

Routes that take a plain JSON object answer **422**, naming the field, when a value they read has
another JSON type: text for a boolean (`"false"`), a string for a list, a number for text. An
absent or `null` optional field and a key the route does not read are accepted. A path field that
is checked against the allowed roots keeps its **400**.

`POST /api/runs/{run_id}/redact` also rewrites the copies of the run's text in the server's registry
and query cache, as [`nova redact`](cli-reference.md#nova-redact-capsule) does, and answers
`derived_copies_cleared`. `false` means that step failed for one of those databases: redact the run
again when nothing else uses them. `true` means it ran; it does not promise that no byte of the
earlier text is left in their files.

`POST /api/runs/{run_id}/redact` answers **409** and writes nothing when the capsule already holds a
`redaction-proof.json` that is not a regular file holding a redaction proof with a findings list.

It also answers **409** and writes nothing while a legal hold is active in any registry, a WORM lock is
on the run, one of the two cannot be read, or the holds cannot be locked (experimental). A hold placed
after the scan [waits until the writes are done](cli-reference.md#hold-and-running-delete).

`POST /api/runs/{run_id}/redact` rewrites the capsule in place, so its body takes `confirmed` and nothing
else: a field it does not know (`dry_run`, say) is refused with **422** and nothing is redacted. The scan
runs off the event loop, one at a time per run: a second request for a run whose redaction is still
running answers **409** and scans nothing. A run over a `--max-diff-*` limit is refused with **413**,
which names the file and the limit; a local server has these limits only when you set them
([the limits](#long-runs-paging-and-the-comparison-limits)). The limits do not count the files under
`inputs/` and `outputs/`, which are scanned whatever their size, so they do not bound how long a redaction
takes. A redaction takes
[time in proportion to the size of the run](benchmarks.md#redacting-a-run-of-tiny-values).

It has a time limit (works today), on a local server and on a shared one: `600` seconds, or
`NOVAFABRIC_REDACT_TIME_LIMIT` (`1` to `86400`, read when the server starts). At the limit the
route answers **413**, names the limit and writes nothing, so treat the run as not redacted. It
answers **409**, and writes nothing, when a file it reads or the run's `redaction-proof.json` was
changed, added or removed during the scan, when the run was sealed or put on hold meanwhile, or
when a folder under `inputs/` or `outputs/` cannot be read. It reads
[the same files as `nova redact`](cli-reference.md#nova-redact-capsule); no other file of the run
is scanned. The writes after the scan are made file by
file: if they stop part way (a full disk, a folder that cannot be written), it answers **500**, the
run may be partly redacted and has no new redaction proof. That answer says whether earlier text may
also remain in the server's registry or query cache, and the dashboard audit entry records
`derived_copies_cleared`. When the run's files cannot be checked before the first write, it answers
**500** and says that nothing was redacted or rewritten.

### Request body size (works today)

`nova serve` answers **413** `request body exceeds N bytes` for a request body over
`NOVA_SERVE_MAX_BODY_BYTES` (default 16 MiB). A declared `Content-Length` over the cap is refused
before the body is read; a chunked body is read no further than the cap. The OTLP routes
(`/api/otlp/v1/traces`, `/api/otlp/v1/logs`) keep their own 16 MiB cap, and
`/api/dashboards/validate` and `/api/dashboards/apply` their lower 256 KiB one.

`nova serve` also bounds the body bytes of all requests together (**experimental**): a request that would
take the total past `NOVA_SERVE_MAX_INFLIGHT_BODY_BYTES` (default 64 MiB on a shared server, off on
one only this machine reaches) is answered **503** with `Retry-After: 5`. See
[request bodies in hand](operator-guide.md#request-bodies-in-hand-nova-serve).

A shared server also caps the reports that are built and not yet sent (`GET /api/diff`,
`/api/reports/...`, the RO-Crate export; **503** with `Retry-After: 5` over the cap), and `nova serve`
resets a connection whose response makes no progress (**experimental**). See
[reports not yet sent and stalled sends](operator-guide.md#reports-not-yet-sent-and-stalled-sends-nova-serve).

Only a few requests read a capsule's manifest at once, one when it is over 256 KiB, and the others
wait their turn (`GET /v0/capsules/{run_id}`; on `nova serve` the run detail, run children, failure
diagnosis, forensics timeline, safety case, trust radar, OpenLineage events and `GET /api/runs/{run_id}/replayability`). A run detail that is
paged or held to read limits takes its turn at its own reader instead, one at a time. When 8
requests already wait, the next is answered **503** with `Retry-After: 5`; on `nova server` its code
is `server_busy`. The places in the queue are not shared out between callers: one caller who keeps
asking for a large run can fill them, and the others are then answered 503.

`nova serve` and `nova server` check the credential first: with a body within the size limit, a
missing or invalid credential is answered **401** whatever the body holds, and a body with a declared
length is not read for it. Role and scope checks (**403**) apply as usual within the limit.

On `nova server` every **401** of `/v0` and `/scim/v2` carries `WWW-Authenticate` *(works today)*:
`Bearer realm="nova-server"` (`nova-server-scim` for SCIM), with `error="invalid_token"` when a
bearer token was sent and refused, or `error="insufficient_user_authentication", max_age="<seconds>"`
when step-up authentication wants a fresher sign-in. The scheme is always `Bearer`, for which
browsers open no sign-in window of their own.

`nova server` answers **503** `registry_unavailable`, with `Retry-After: 5`, when its registry
cannot be read while it checks a credential or a role (API keys, SCIM de-provisioning, workspace
bindings, offline-token revocation, service accounts, role bindings), or the caller's memberships
for the usage listing and export. Access is never granted on such a failure; the server log has the
detail.

`nova server` answers **413** `payload_too_large` (`details.limit_bytes`) for a request body over
`server.max_body_bytes` (env `NOVAFABRIC_SERVER_MAX_BODY_BYTES`, default 16 MiB); the message names
the setting.
`POST /v0/capsules` keeps its own bound, `server.ingest.max_upload_bytes` (default 256 MiB,
`0` disables it). Neither setting changes the other. In `server.yaml` the keys are `max_body_bytes` and
`ingest.max_upload_bytes`; see the [operator guide](operator-guide.md#request-body-limits-nova-server).

`nova server` also bounds the body bytes of all requests together (**experimental**): one that would
take the total past `server.max_inflight_body_bytes` (default 64 MiB), or for uploads past
`server.ingest.max_inflight_upload_bytes` (default 1 GiB), is answered **503** `server_busy` with
`Retry-After` and `details.limit_bytes`. The requests of one token subject or API-key owner may hold
three quarters of either total. The header `X-Nova-Admission: busy` is added when no handler
saw the request, so that sending it again is safe. See
[request bodies in hand](operator-guide.md#request-bodies-in-hand-nova-server).

A declared length over the limit is answered **413** before the role is judged. On `nova server`,
a `GET` or an unknown path gets **413** whether or not a credential is sent, but a route that
requires a credential answers a missing or invalid one **401** first, and a SCIM route that takes a
body answers **404** while SCIM is disabled. A route that requires no credential (the device sign-in
routes and the SAML consumer) is judged by its size only. On `nova serve`, a declared length over the general limit
is answered **413** before the credential is looked at. The OTLP routes, which keep their own 16 MiB
limit, and `/api/dashboards/validate` and `/api/dashboards/apply`, which keep their 256 KiB limit,
answer a missing or invalid credential **401** first; the two dashboard routes answer **413** to a
declared length over 16 MiB whatever the credential.

A request-validation **422** lists at most 100 errors (`errors_omitted` counts the rest), replaces a
repeated `input` or `ctx` over 2,000 characters of JSON with a placeholder, and cuts a location key at
200 characters. A list field reports only its first invalid item. An answer that none of these touches
is the framework's own. This applies to `nova serve`, `nova server` and the collector.

### Error text in responses (works today)

Many routes answer a failure with `ok: false` and the reason in a field such as `error`, `note`,
`message`, `output` or `errors`, instead of a 5xx. When the reason is one of NovaFabric's own
validation or refusal messages (an invalid spec, an unknown run or incident, a refused
registration status, a missing ratchet state, a refused rebuild source), the field carries that
message. When the
failure comes from a library or the operating system (a database or ClickHouse driver, an S3
client, a file read, an optional extra that cannot be imported), the field carries a fixed text
naming the operation and a short reference instead, for example
`KG status failed (details in the server log, error ref 3f9c2a7d1e04)`. The exception's type,
message and traceback are written to the `nova serve` log at `ERROR` under the same reference, so
the operator can find them; the caller never receives paths, SQL, hostnames, connection strings or
file contents from it. The log line is redacted with the support-bundle ruleset: a password in a
URL or a libpq `password=`, `token=` and `ticket=` values, and bearer or basic credentials are
written as `[REDACTED]`. Of a text over 32,768 characters, only whole lines of its start and end are
logged, followed by the exception's type. Field names, status codes and the `ok` flag are unchanged.

The same holds for a refusal in the 4xx range, of `nova serve` and of `nova server`: it says what is
wrong with the request, or carries a fixed text with an error reference. What is wrong with the request
is mostly a sentence of NovaFabric. It can also be the words of the library that read what the caller
sent, such as a damaged ZIP member, invalid JSON, a token or a spec.

For example, on `nova server`, reading, scoring, exporting, replaying or deleting a capsule whose folder
the server may not read is a **409** `capsule_file_unusable` that names the run and not the folder, and
so is the upload of a child of that capsule. `GET /v0/capsules/{run_id}` answers the same for a
`capsule.yaml` that is not valid YAML or not a mapping. `POST /v0/capsules/bulk-delete` reports such a folder as
an `error` item with that code and goes on with the other capsules.

If the server may not enter the capsule store itself, it cannot tell which runs exist. Reading, scoring,
exporting, replaying or deleting a capsule is then a **503** `capsule_store_unavailable`, and a bulk
delete reports that code for each run. The server log names the store and the cause.

### Stored records that cannot be read (works today)

A stored record can be damaged: a partial restore or a manual edit can leave a row that holds text that
is not JSON, JSON of the wrong type, or a word where a time belongs. A route that reads such a record
answers **422** with a fixed text and an error reference, for example
`a stored webhook cannot be read (details in the server log, error ref 3f9c2a7d1e04)`. The answer never
repeats what is stored. The server log has the cause under the same reference and, except for the
promotion policy, the durations of `GET /api/analytics/summary`, and a run or an asset in a list whose row is not
UTF-8 text, the id of the record. One damaged
record refuses the whole list, so a list never leaves a record out without saying so. The run-history CSV
checks every run that its filters match before it starts, so it is refused as a whole and not cut off.
The routes are:

| Server | Record | `GET` routes |
|---|---|---|
| `nova serve` | a run in the runs index | `/api/runs`, `/api/runs/search`, `/api/runs/{run_id}` (when only the index still has the run), `/api/reports/run-history`, `/api/analytics/summary` |
| `nova serve` | an asset spec | `/api/assets/{name}/diff` |
| `nova serve` | an asset whose row is not UTF-8 text | `/api/assets`, `/api/assets/{asset_id}`, `/api/assets/{name}/{version}`, `/api/assets/{name}/diff`. The list does not read specs. `latest` refuses only when the newest registration is damaged; `latest_note` says that the label is not known when the version text or the creation time of another one is damaged |
| `nova serve` | an entity review item | `/api/kg/entity-queue` |
| both | the promotion policy | `/api/seal/policy`, `/v0/seal/policy` |
| `nova server` | a run in the runs index | `/v0/capsules` |
| `nova server` | an asset whose row is not UTF-8 text | `/v0/assets` (it does not read specs), `/v0/assets/{asset_id}` |
| `nova server` | an API key | `/v0/api-keys` |
| `nova server` | a webhook | `/v0/webhooks`, `/v0/webhooks/{hook_id}`, `/v0/webhooks/{hook_id}/deliveries` |
| `nova server` | a replay job | `/v0/replays/{replay_id}`, `/v0/replays/{replay_id}/events` |
| `nova server` | a SCIM user | `/scim/v2/Users`, `/scim/v2/Users/{user_id}` (in the SCIM error shape) |

These writes read a stored record first. When it cannot be read they answer 422 and change nothing:

| Server | Record | Routes |
|---|---|---|
| `nova serve` | the status of an asset | `POST /api/assets/{asset_id}/promote`, `POST /api/assets/{name}/{version}/promote`, `POST /api/assets/{name}/rollback`, `DELETE /api/assets/{name}/{version}` |
| `nova serve` | an asset spec | `POST /api/assets/{asset_id}/eval`, `POST /api/assets/{name}/{version}/eval`, both `promote` routes (also with `force`), and `rollback` to such a version, or without `to_version` when it would come to one that is not UTF-8 text. A version text of the asset that is not UTF-8, or an unreadable status of a version that entered production after the one to withdraw, refuses every `rollback` of it; for the version text the server log says how to repair it. Archiving with `promote`, and `DELETE`, do work for such an asset |
| `nova serve` | the creation time of a data subject's key | `POST /api/compliance/pii/erase`: the retention window cannot be checked, so the key is kept. The server log does not name the subject |
| `nova serve` | a legal-hold ledger that is not UTF-8 text | `POST /api/holds/{hold_id}/release`, when no other ledger has the hold. The ledger stays an active hold, and holds in other registries can be released |
| `nova server` | the status or the spec of an asset | `PUT /v0/assets/{asset_id}/promote`. With `to_status: archived` only the status and the type |
| `nova server` | the event filter of a webhook | `PATCH /v0/webhooks/{hook_id}` without `event_types` |

A line of the issued-token file that cannot be read, for example because of one byte that is not UTF-8
or a lone surrogate (`"\ud800"`), authenticates nothing. The other tokens keep working and can be revoked, the line is kept as it is, and
`nova doctor` reports it.

`GET /api/compliance/erasure/status` answers 200 with the other requests, and gives a damaged one the state
`UNKNOWN` (experimental). A damaged request does not stop a new erasure of any subject that has a key.

A damaged record does not block the actions that take access away:

- An asset whose spec cannot be read can be archived, out of production too, and a rollback can withdraw it. Its status
  must be readable.
- `DELETE /v0/api-keys/{key_id}` revokes any key, the damaged one too. `POST /v0/api-keys/{key_id}/rotate`
  works for the other keys; the damaged one answers 422 and nothing is written, because its successor would
  copy the damage. Revoke it and create a new key.
- SCIM `PATCH` and `DELETE` on a user work when the stored e-mails cannot be read, and so do group changes
  with that user as a member. The `PATCH` answer then has no `emails`, and the server log names the user.
  A `PUT` on the user works too and repairs the e-mails.
- A name that is not UTF-8 text does not fail the list it is in *(experimental)*: `GET /api/admin/roles`,
  `/v0/admin/roles`, `/v0/orgs`, `/v0/workspaces`, `/scim/v2/Users` and `/scim/v2/Groups` show it with
  escapes such as `\xed`. The SCIM routes for that one user or group answer 500. No route stores such a name; `POST /api/admin/roles` answers 422 to one.
- A new name must show something and hold no hidden character, line break or unusual space *(experimental)*:
  [what a name may hold](ops/server-deployment.md#what-a-name-may-hold-experimental).
- A webhook whose event filter cannot be read gets no events. The audit log records each event it may have
  missed (`event not queued for delivery`), and the other webhooks get theirs. Set `event_types` with
  `PATCH /v0/webhooks/{hook_id}` to repair it.

Some fields have a fallback instead, and the route still answers 200: the payload of a lineage node or
edge and the context of a review item read as empty, an erasure receipt reads as
`{"kind": "unparseable_receipt"}`, and an evaluation score reads as `null`. `GET /api/admin/api-keys`
reports a key store it cannot read in its `error` field.

An API key whose stored roles are not a JSON list of strings, whose expiry or rotation end is not a time
with an offset, or whose owner or workspace is not UTF-8 text, grants nothing: a request that uses it gets
**401**, not a 503, and the server log names the key id. A damaged `last_used_at` refuses nothing: the next request that uses the key writes a good time over it.

## Aggregates and the honest-degradation rule (ADR-0234, experimental)

> An aggregate that cannot be computed faithfully must refuse, and say why. It may not render an
> approximation, a partial result, or a zero in place of an unavailable one.

Endpoints that return an aggregate carry an additive `aggregate` block:

```json
{"computable": false,
 "condition": "source_unavailable",
 "reason": "cost aggregation needs the ClickHouse cost store, which is not configured; …",
 "remedy": "set NOVA_CLICKHOUSE_URL … or read per-run cost from the capsule's cost facet instead"}
```

A refusal carries **no `value`** — not zero, not null. A computable verdict carries
`{"computable": true, "value": …}` and may carry non-fatal `notes`.

| `condition` | Meaning |
|---|---|
| `source_unavailable` | the backing store is not configured or did not answer |
| `truncated_source` | the underlying set is bounded (ADR-0199); a total over it is not a total |
| `absent_contributor` | a contributing field is legitimately absent — e.g. an unpriced model call |
| `unpushable_filter` | a filter could not be pushed into the aggregation |
| `tenant_unsafe_store` | ADR-0229 declares a required store unable to answer per tenant |

**`GET /api/runs/cost-summary`** is the first consumer. Each run additionally reports
`unpriced_calls` and `cost_is_complete`: `CostInterceptor._estimate_cost` returns `0.0` for a model
with no catalog price, so without these a run on an unpriced model reported `$0.00` and read as
free. A selection in which *every* call is unpriced now refuses rather than reporting zero.

⚠ **Zero is still a legitimate value.** "No runs failed in this bucket" is a measured fact. The
rule is about *unmeasured* quantities, never about measured zeroes.

## Tenancy (ADR-0229, experimental)

`GET /api/doctor` includes a `tenancy_posture` check reporting, for each store behind
the `serve` and `server` routes, whether it is `aware`, `agnostic`, or `unsafe`, plus a `blocking` list. The unsafe
ones today include the runs index, the knowledge graph, the lineage store and the audit and events
logs ([full list](architecture/serve-request-path.md#the-tenancy-posture)), so **multi-tenant
mode is refused at startup** (`NOVAFABRIC_SERVE_TENANCY=multi` makes `nova serve` exit 2 rather
than serve cross-tenant reads). Every endpoint below therefore answers for a single tenant.
`nova server` (`api/openapi.yaml`) is multi-user, but it is single-tenant today too
([server admin guide §4](ops/server-admin-guide.md#4-tenancy-and-isolation)).

A route absent from the table is **denied to everyone**, including the server token and callers
that send no credential at all — a CI guard fails on the first unclassified route, so this should
never be reachable in a release.

> Generated by a maintainer script that is not published — re-run it after route changes rather than editing endpoints by hand.

> The TV-5 3D topology routes and the two WebSocket routes are conditional, so the generator
> does not emit them; they are listed in
> [Conditional routes](#conditional-routes-tv-5-and-websockets-experimental).


## Dashboards, saved views, filter bar, evidence cart and replay workspace (experimental)

*Status: **experimental**. Hand-maintained until the generator is re-run; the authority is the
route table in `src/novafabric/serve/authz.py`.* User-facing behaviour is in
[dashboard.md](dashboard.md).

| Method | Path | Scope | Summary |
|---|---|---|---|
| `GET` | `/api/filter/parse` | `read` | Parse a filter-bar string with the `nova query` DSL parser (ADR-0232). |
| `GET` | `/api/filter/runs` | `read` | Runs matching a filter, with `scope` node, root or tree (ADR-0233); reports "N of M" and truncation. A capsule that cannot be indexed is left out, named in the optional `unusable_capsules: {total, capsule_ids}`, and `complete` is then `false`. |
| `GET` | `/api/filter/suggest` | `read` | Observed values for one filterable dimension. `suggest` names skipped capsules in the same `unusable_capsules` field. On `runs` and `suggest`, a capsule store the index cannot read is a 500 whose `detail` is `indexing the capsule store failed (details in the server log, error ref …)`; the capsule paths go to the server log only. |
| `GET` | `/api/views` | `read` | List `nova view` files, each with its Runs-view form or the reason it has none (ADR-0232 D4). |
| `POST` | `/api/views` | `operate` | Save the Runs view state as a `nova view` file; audited. 409 (experimental) when `overwrite` would replace a file a legal hold or WORM lock keeps. |
| `DELETE` | `/api/views/{view_id}` | `operate` | Remove one saved view; audited. |
| `GET` | `/api/dashboards` | `read` | List dashboards and widgets under `$NOVAFABRIC_HOME/dashboards`; refused files are listed with the reason (ADR-0235). |
| `GET` | `/api/dashboards/{dashboard_id}` | `read` | One dashboard (422 with the reason if the stored file is refused). |
| `GET` | `/api/dashboards/{dashboard_id}/export` | `read` | The stored JSON, byte for byte; **403** for a `read` or `audit` token when the cleaning for credentials below `admin` would change it (experimental). |
| `GET` | `/api/dashboard-widgets/{widget_id}/data` | `read` | Run only the query stored in the widget file; the request carries no query text (ADR-0236 `ratio()` included). A capsule that cannot be indexed is left out and named in the optional `unusable_capsules` field. A capsule store the index cannot read is a 500 whose `detail` is `indexing the capsule store failed (details in the server log, error ref …)`. |
| `GET` | `/api/dashboard-widgets/{widget_id}/export` | `read` | The stored widget JSON, byte for byte; **403** as for a dashboard export (experimental). |
| `POST` | `/api/dashboards/validate` | `read` | Dry run: the verdict and diff inputs; writes nothing. Body over 256 KiB is a 413; a body or document that does not decode (including an integer over 4,300 digits or a document nested more than 512 levels deep) is `ok: false` with the reason. So is a document whose stored (indented) form is over 2 MiB; `apply` refuses it with 422. A stored file over 2 MiB is not returned in `existing` (a warning says so), and a long refusal reason keeps its head and tail. |
| `POST` | `/api/dashboards/apply` | `operate` | Validate then store atomically; 409 if the file changed since the preview digest; refuses `builtin`, symlinked targets, bad ids and undecodable JSON (422); audited as `dashboard_apply` whatever the outcome, an unexpected 500 included. |
| `POST` | `/api/evidence/cart/preview` | `admin` | What an export of the cart would do (**experimental**); writes nothing. `capsules[]`: `run_id`, the `capsule_hash` and the predicate types (`statements`) that would be signed, files `left_out` because the seal does not cover them, and the `problem` when the export would refuse the capsule. `signing_key`: `action` `use` with its `key_id`, or `create` with the paths the new pair gets. Also `creates`, `appends_to`, `bundle_statements`, `unresolved`, the legal holds, `not_checked` (the export policy is evaluated only at the export) and `exportable`. Send `expect` back with the export to have it refused if anything differs. One export or preview at a time (429). |
| `POST` | `/api/evidence/cart/export` | `admin` | Resolve a cart once and write one signed Evidence Bundle (ADR-0239); one export at a time (429). The bundle is `cart-<cart_id>-<UTC second>.zip`; an existing bundle is never replaced, so a second export of the same cart within that second is written as `…-2.zip`, `…-3.zip`. A cart holding a capsule whose `.seal/` fails verification is refused (409) and nothing is written; with `"require_seal": true` in the body, so is a capsule that has no `.seal` (**experimental**, off by default). With `expect` from a preview, a cart, a capsule or a signing key that is not the one previewed is refused (409, `error: "preview_outdated"`, `changed`) before anything is written. A capsule that changes while it is being exported is refused (409) and nothing is signed. |
| `GET` | `/api/runs/{run_id}/replayability` | `read` | What a strict `mocked` replay of the run would do — `current`, classified now with the same rules as `nova replay` (servable / not-servable model and tool calls, the refusal, the reasons), and `recorded`, the capsule's own `replayability.json` (`present` / `absent` / `invalid`) — plus `dashboard_modes`, the replay modes the dashboard may start (`mocked` and `intervention` are always `false`: they re-run the workload), and `mode_access`, per startable mode the scope its `POST` route requires and whether the calling credential holds it (a hint; the route still enforces it). Executes and writes nothing; each member read is bounded at 16 MiB, and a call stream above that is not classified (`current: null`, `current_over_limit` names the member, its size and the bound); a classification error is returned in `current_error`, not as a 500. Also `recorded_replays` (additive, optional): replay results already written for the run — `replay_result.yaml` files whose `replay_of_run_id` is the run, in the top-level directories of `$NOVAFABRIC_HOME/replays` and of the capsule's parent — newest first, up to 10 (`recorded_replays_not_listed` counts the rest; a listing failure is `recorded_replays_error`); only a result in a directory named after its `replay_id` is listed, at most the 2,000 newest directory names per root are examined, and `recorded_replays_dirs_not_scanned` counts the rest (non-zero: an older replay may exist and not be listed). A result over 16 KiB is first read from its end: one whose `replay_of_run_id` names another run is not read further. Each has `replay_id`, `replay_dir`, `mode`, `status`, times, `exit_code`, the recorded `fidelity` block (`null` when the result has none; verbatim for `admin` — below it, what comes from the run in `fidelity` and in `divergence_reason` reads `[REDACTED]`, as in the console read `jobs-status`, and verdicts and check names stay), `counts` (the recorded not-served / not-observed counters), `network_observation_coverage` and `network_observation_gaps` as recorded (additive; `null` and empty when the result has none: a `faithful` verdict beside `partial` was written before the coverage decided the verdict) and, for a mocked replay, `calls`: one row per call of the replay capsule with `provenance` `served` / `live` / `refused` / `unmatched` (`unknown` for a placeholder value this server does not know) and only its id, name, provider, surface and mutation class — never a request, response or argument. `calls_state` is `present`, `absent` (no mocked replay capsule), `invalid` or `over_limit` (a stream over 4 MiB: no row is listed); up to 200 rows, the rest counted in `calls_not_listed`, which also counts any stream line that is not a JSON object (a truncated write, say). `comparison` (additive) says whether `GET /api/diff` can compare the replay with the run: `state` is `available`, `no_capsule` (nothing to compare) or `not_openable` (`nova diff` with the capsule paths may still work), with a `reason` for the last two. |

## Console read operations (experimental)

*Status: **experimental**, off by default. Hand-maintained, like the section above.*

`nova serve --experimental --console-read` mounts one route for each command below. Without
the flag they are not mounted: the paths answer like any unknown one (**404**, or **405** from a
server that also serves the dashboard's pages) and are not in the capability list of
`GET /api/version`. With it, each is a capability named `console_read_<name>`. The dashboard's Commands
tab offers **Run on the server** in the form of a command whose capability is listed
([dashboard guide](dashboard.md#parity-classification-adr-0200-shipped-v0640), "Run on the server").

| Method | Path | Scope | Parameters | The same as |
|---|---|---|---|---|
| `POST` | `/api/console/read/label-get` | `read` | `asset`, `label` | `nova label get --json` |
| `POST` | `/api/console/read/label-list` | `read` | `asset` | `nova label list --json` |
| `POST` | `/api/console/read/label-history` | `read` | `asset`, optional `label` | `nova label history --json` |
| `POST` | `/api/console/read/label-status` | `read` | `asset`, optional `label` | `nova label status --json` |
| `POST` | `/api/console/read/prompt-get` | `read` | `ref` | `nova prompt get --json` |
| `POST` | `/api/console/read/prompt-history` | `read` | `prompt_id` | `nova prompt history --json` |
| `POST` | `/api/console/read/prompt-diff` | `read` | `ref_a`, `ref_b` | `nova prompt diff --output-format json` |
| `POST` | `/api/console/read/annotate-queue-list` | `read` | none | `nova annotate queue list --json` |
| `POST` | `/api/console/read/eval-score-config-list` | `read` | optional `all_versions` | `nova eval score config list --json` |
| `POST` | `/api/console/read/pricing-show` | `read` | `model_id`, optional `at` (`YYYY-MM-DD`) | `nova pricing show --json` |
| `POST` | `/api/console/read/session-list` | `read` | none | `nova session list --json` |
| `POST` | `/api/console/read/view-list` | `read` | none | `nova view list --json` |
| `POST` | `/api/console/read/consent-verify` | `read` | `run_id` | `nova consent verify --json` |
| `POST` | `/api/console/read/hitl-context-verify` | `read` | `run_id` | `nova hitl context verify --json` |
| `POST` | `/api/console/read/model-chain-verify` | `read` | `run_id` | `nova model chain verify --json` |
| `POST` | `/api/console/read/embodied-trajectory-verify` | `read` | `run_id` | `nova embodied trajectory verify --json` |
| `POST` | `/api/console/read/science-lab-verify` | `read` | `run_id` | `nova science lab verify --json` |
| `POST` | `/api/console/read/science-receipt-verify` | `read` | `run_id` | `nova science receipt verify --json` |
| `POST` | `/api/console/read/science-instrument-show` | `read` | `run_id` | `nova science instrument show --json` |
| `POST` | `/api/console/read/science-lab-show` | `read` | `run_id` | `nova science lab show --json` |
| `POST` | `/api/console/read/embodied-odd-show` | `read` | `run_id` | `nova embodied odd show --json` |
| `POST` | `/api/console/read/embodied-sim2real-show` | `read` | `run_id` | `nova embodied sim2real show --json` |
| `POST` | `/api/console/read/embodied-sim2real-verify` | `read` | `run_id` | `nova embodied sim2real verify --json` |
| `POST` | `/api/console/read/embodied-teleop-list` | `read` | `run_id`, `direction` (optional) | `nova embodied teleop list --json` |
| `POST` | `/api/console/read/embodied-timing-show` | `read` | `run_id` | `nova embodied timing show --json` |
| `POST` | `/api/console/read/safety-control-show` | `read` | `run_id`, `action` (optional) | `nova safety control show --json` |
| `POST` | `/api/console/read/safety-signal-list` | `read` | `run_id`, `type` (optional) | `nova safety signal list --json` |
| `POST` | `/api/console/read/safety-tripwire-list` | `read` | `run_id`, `framework` (optional) | `nova safety tripwire list --json` |
| `POST` | `/api/console/read/search` | `read` | `text`, optional `limit` (1–200), `since`, `until`, `status`, `stream` | `nova search --json` |
| `POST` | `/api/console/read/session-show` | `read` | `session_id` | `nova session show --json` |
| `POST` | `/api/console/read/view-show` | `read` | `name` (id or name) | `nova view show --json` |
| `POST` | `/api/console/read/trend` | `read` | `metric`, optional `group_by`, `since`, `until`, `stat`, `view` | `nova trend` |
| `POST` | `/api/console/read/mcp-card-show` | `read` | optional `base_url` (`http` or `https`) | `nova mcp card show --json` |
| `POST` | `/api/console/read/annotate-queue-show` | `read` | `queue_ref` (id or name) | `nova annotate queue show --json` |
| `POST` | `/api/console/read/comment-list` | `read` | `subject` (a run id, `asset://…`, or `sha256:…`), `run_id` with a digest, optional `all_records` | `nova comment list --json` |
| `POST` | `/api/console/read/eval-score-list` | `read` | `run_id`, optional `source` | `nova eval score list --json` |
| `POST` | `/api/console/read/experiment-list` | `read` | none | `nova experiment list --json` |
| `POST` | `/api/console/read/experiment-show` | `read` | `experiment_id` | `nova experiment show --json` |
| `POST` | `/api/console/read/experiment-compare` | `read` | `baseline`, `candidate`, optional `metric`, `p0`, `p1`, `alpha`, `beta` | `nova experiment compare --json` |
| `POST` | `/api/console/read/jobs-list` | `read` | optional `state`, `kind`, `tenant`, `limit` (1–1000, default 100) | `nova jobs list --json` |
| `POST` | `/api/console/read/jobs-status` | `read` | `job_id` | `nova jobs status --json` |
| `POST` | `/api/console/read/preservation-reseal-verify` | `read` | `run_id` | `nova preservation reseal verify --json` |
| `POST` | `/api/console/read/preservation-ltv-verify` | `read` | `run_id` | `nova preservation ltv verify --json` |
| `POST` | `/api/console/read/ledger-status` | `read` | `run_id` | `nova ledger status --format json` |
| `POST` | `/api/console/read/trust-path-verify` | `read` | `run_id`, `anchors`, optional `max_depth`, `revoked`, `strict_depth` | `nova trust-path verify --json` |
| `POST` | `/api/console/read/pii-status` | `admin` | `run_id` | `nova pii status --json` |
| `POST` | `/api/console/read/capture-ui-show` | `read` | `run_id` | `nova capture-ui show --json` |
| `POST` | `/api/console/read/capture-ui-verify` | `read` | `run_id` | `nova capture-ui verify --json` |
| `POST` | `/api/console/read/media-list` | `read` | `run_id` | `nova media list --json` |
| `POST` | `/api/console/read/provenance-show` | `read` | `run_id` | `nova provenance show --json` |
| `POST` | `/api/console/read/provenance-verify` | `read` | `run_id` | `nova provenance verify --json` |
| `POST` | `/api/console/read/provenance-watermark-show` | `read` | `run_id` | `nova provenance watermark show --json` |
| `POST` | `/api/console/read/memory-trace` | `read` | `run_id`, `key`, optional `also` (at most 32 run ids) | `nova memory trace -o json` |
| `POST` | `/api/console/read/aibom-validate` | `read` | `run_id` | `nova aibom validate --json` |
| `POST` | `/api/console/read/eval-card-show` | `read` | `ref` (`<card_id>@<version>`) | `nova eval card show` |
| `POST` | `/api/console/read/eval-card-verify` | `read` | `ref`, optional `trusted_key` (PEM text) | `nova eval card verify --json` |
| `POST` | `/api/console/read/eval-score-config-get` | `read` | `ref` (name, `name@version` or `sha256:…`) | `nova eval score config get` |
| `POST` | `/api/console/read/eval-score-config-show` | `read` | `name` | `nova eval score config show --json` |
| `POST` | `/api/console/read/prompt-list` | `read` | optional `prompt_id`, `status` | `nova prompt list --json` |
| `POST` | `/api/console/read/insights` | `read` | optional `top` (0–500, default 10) | `nova insights --output json` |
| `POST` | `/api/console/read/energy-verify` | `read` | `run_id` | `nova energy verify --json` |
| `POST` | `/api/console/read/ledger-verify` | `read` | `run_id`, optional `public_key`, `root_public_key` (PEM text), `observed_epoch` | `nova ledger verify --json` |
| `POST` | `/api/console/read/kg-query` | `read` | `agent_id` | `nova kg query` |
| `POST` | `/api/console/read/kg-audit` | `audit` | none | `nova kg audit --output json` |
| `POST` | `/api/console/read/retention-status` | `read` | `registry` | `nova retention status --json` |
| `POST` | `/api/console/read/retention-plan` | `read` | `registry`, optional `action` | `nova retention plan --json` |
| `POST` | `/api/console/read/retention-explain` | `read` | `registry`, `capsule_id` | `nova retention explain --json` |

The body is a JSON object with the parameters, `{}` when there are none, of at most 64 KiB. The answer is
`{"operation", "result", "truncated", "warnings"}`, where `result` is what the command prints.

`embodied-sim2real-verify` takes no file, so it re-hashes none; run the command with `--policy`, `--env` or
`--randomization` in a terminal for that.

- **Nothing is written.** A registry, a table or a directory that does not exist reads as empty and is not created.
- **No paths in, and none followed.** There is no option that names a file or directory; an unknown parameter, or a
  value that looks like a path, is **422**. The server reads its own stores, at the locations it had when it started. A
  session or view file that is a symbolic link is left out.
- **Search reads the index, it does not build it.** There is no `reindex`; a registry without a content index answers
  no runs. `nova serve` and `nova search --reindex` build the index. A search text that looks like a path is **422**
  too.
- **A session is read from the server's stores only.** A member is looked for by its run id in the capsule directory
  and in the session's own `capsules/`; the location that the session records is not followed, so a member elsewhere
  reads as `missing` with a warning, where `nova session show` reads it. A linked session, view file or capsule is not
  followed. A session or a view that is not there is **404**.
- **A trend reads every capsule** of the capsule directory, and **504** ends one that takes too long. Its warning about
  an unreadable capsule names the capsule and not the reason. A capsule whose manifest is over the server's read limit
  for your token is left out, with a warning; a session with such a member is **413**. A window that reaches the last
  day or week of the calendar is **422**.
- **The files of a run and of a session have a size limit** of 16 MiB (experimental). A trend leaves out a run whose
  `model-calls.jsonl`, `scores.jsonl` or stored scores are larger, with a warning. `session-show` answers **413** for a
  member with a larger `model-calls.jsonl` and for a larger `session.json`, and `session-list` counts such a session as
  one it cannot read. `nova trend` and `nova session` read files of any size.
- **A view is looked for by name in at most 500 view files**, in file-name order. One that is further on is **404**,
  and the answer says to ask by its file name.
- **Queues, comments, scores, experiments and jobs.** The server reads its own stores. `annotate next` claims an
  item, so it has no operation. A comment or score log over 16 MiB, or an experiment record over 16 MiB, is **413**;
  so is a comparison of experiments with more than 500 items, or one whose runs have more than 64 MiB of score logs
  together. A comparison reads the scores of each run once. To name a run's comments by its run id, or to check the
  seal of a sealed run, every file is read, so a run over 256 MiB is **413**. A job whose stored record
  is over 4 MiB is **413** on `jobs-status`, and is not loaded. `eval-score-list` and `comment-list`
  answer with a warning when the seal of the run does not verify. An experiment names its runs by location:
  `experiment-compare` reads a run only when that location is the run of the same name in the server's capsule
  directory, and is **422** otherwise. A linked experiment file is not followed.
- **The server card** describes the `server.yaml` of the server, with its authentication type and OIDC issuer.
- **A run is named by its id.** `run_id` is found in the server's capsule directory the way every run route finds it:
  **400** for a value that is not one path segment, **403** for a capsule that holds a symbolic link or a special file
  or that resolves outside the directories the server reads, **404** when there is no such run. A `capsule.yaml` that
  cannot be used is **422**; one over the server's read limit for your token is **413**. Seals are not checked, as
  these commands do not check them; `comment-list`, `eval-score-list` and the run records named below are the exception.
- **What three of them answer for a run.** `preservation reseal verify` and `preservation ltv verify` check the
  run's `facets.preservation`: a run without one is **404**, and a stored record that cannot be parsed is **422**
  (the command says what is wrong with it). `ledger status` lists the streams that have a sidecar chain, `[]` when
  there is none; it checks no signature. A run whose streams and chains are together over 64 MiB or 200,000 records
  is **413**, the limits of `ledger verify`, and the read stops at its time limit between streams. Below `admin`,
  stream file names are cleaned as in other console reads.
- **Trust path check** (**experimental**). `trust-path-verify` walks the path recorded in one run against anchors
  **you** send: `anchors` is a list of 1 to 32 `{"org", "public_key"}`, each key one Ed25519 or ECDSA P-256 public
  key as PEM text, where the command takes a key file. The capsule's own anchors are never used and no key of the
  server is read. `revoked` takes at most 256 org ids or key digests. A walk that fails, a run without a trust path
  and a malformed path are each a **200** with `path_walk_ok` `false`, as the command reports them; anything but a
  public key in `public_key` is **422**. It reads one run and writes nothing. The dashboard's form offers no
  **Run** for it: the form has no field that sends a key.
- **`pii status` needs `admin`.** It tells which subject HMACs of a run have a key, since when and in which tenant.
  It reads the server's `dek.db` and `NOVA_PII_PEPPER`. It makes no copy of the key store: when only a copy could
  read it (a write-ahead log left without its index) the answer is **503**.
- **Run records.** `capture-ui-show`, `capture-ui-verify`, `media-list`, `provenance-show`,
  `provenance-verify`, `provenance-watermark-show`, `memory-trace` and `aibom-validate` are **experimental** and
  read one run. A linked file in the run is not followed. A run that the command would not report on is **422**, and
  `aibom-validate` answers **404** for a run without `aibom.json`. `provenance-show`, `provenance-verify`,
  `provenance-watermark-show`, `media-list` and `memory-trace` warn when the seal of the run does not verify. A log or
  set of manifests over 16 MiB, a run over 256 MiB where stored bytes are re-hashed, or more than 500 observations
  or manifests to check, is **413**. `memory-trace` compares `key` with the recorded keys and nothing else, so it
  may look like a path; `also` names further runs, each resolved as `run_id` is. A `facets.media_provenance` or
  `facets.watermark_presence` that is there and is malformed is **422**, not `null`, and so is a `facets` that is not
  a mapping. Below `admin`, a key added to a
  media part that names a secret (`api_key`, `token`) shows no value. `aibom-validate` gives at most 100 errors and
  says how many more there are. One document is validated at a time; another `aibom-validate` call meanwhile is
  **429** with `Retry-After`.
- **Eval cards.** `eval-card-verify` is **experimental** and never reads a key of the server. With `trusted_key`,
  one PEM Ed25519 public key of at most 4 KiB, `signature_ok` says only whether the private half of that key signed
  the card, not who holds it. Without it, `key` is `none` and `signature_ok` and `ok` are `null`: nothing is
  checked. A private key is refused, and the **422** does not repeat it. The dashboard's form sends no key.
  `eval-card-show` is **experimental** too; a card or score config stored in over 4 MiB is **413**.
- **Score configs and prompts.** `eval-score-config-get`, `eval-score-config-show` and `prompt-list` are
  **experimental**. `prompt-list` holds no prompt text. A prompt whose stored record is over 4 MiB, or lacks its
  `content_hash`, `version` or `created_at`, is left out, with a warning.
- **Energy and ledger verdicts** (**experimental**). Both read one run, and a failed check is a **200** whose
  `verdict` says so, with the command's `exit_code`. `energy verify` answers `passed`, `failed`, `diverged` or
  `no_receipts` (nothing was checked); a line that is not a receipt is `failed` and named by its number only.
  `ledger verify` answers `verified` only when `public_key` or `root_public_key` confirmed the checkpoint,
  `structure_only` without a key, and `no_records`, `no_checkpoint` or `failed` otherwise. It takes no Merkle log
  (`--merkle-db` is for a terminal). A checkpoint over 4 MiB, more than 500 stream heads, streams and chains
  together over 64 MiB or 200,000 records, or with a root key an `attestations.jsonl` over 1 MiB or 500 lines, is
  **413**; so is a receipts file over 16 MiB. A `passed` or `diverged` receipts verdict for a run whose seal does
  not cover `energy-receipts.jsonl` carries a warning: only each receipt's own hash and consistency were checked,
  no seal or signature. A recorded text in either verdict is cleaned for a role below `admin`, then has its
  non-printable characters escaped and is cut after 300 characters, with a warning; one over 16 KiB is withheld
  from such a role whole. The texts that half of the time left for the read does not clean are withheld from
  such a role too, so the verdict still comes back. The commands print each text whole. A `checkpoint.json`
  that is there and cannot be read, or a link that leads nowhere, is `failed` (`exit` is
  `CHECKPOINT_UNREADABLE`, `exit_code` 10), not `no_checkpoint`; a ledger file that may not be read, and a
  stream name too long for a file, are `failed`.
- **Knowledge graph** (**experimental**). `kg query` and `kg audit` read the graph of this server, in the same
  worker process as the `/api/kg` routes, which opens it read-only and never for writing: a store that only a
  writer could open is **422**. With no graph yet the answer is empty (`store_health` is `absent`), with a warning.
  A graph path that is a link to nowhere, or lies under a file, is **422**, not an empty answer.
  An audit of a graph without a node warns that there was nothing to check. A busy, paused or missing graph
  worker is **503**. The audit leaves `db_path` out. `kg audit` needs `audit`, as `GET /v1/kg/audit` does.
- **Insights.** `insights` is **experimental**. It reports on the lineage graph in the server's registry, without
  the command's `--out` and `--cost-db`. A graph over 2,000 nodes, 8,000 edges or 16 MiB of records, or one whose
  centrality would take over 8 million steps (nodes times nodes plus edges), is **413**: run the command in a
  terminal. One report is built at a time; another `insights` call meanwhile is **429** with `Retry-After`.
- **Run records, eval cards, score configs and insights below `admin`.** Their text is cleaned as described below. A card that
  something was withheld from shows `[REDACTED]` for its `signature`, and its check for the `digest`; a score
  config for its `content_digest`; a graph node for its `node_id`, which is a digest of its ref.
- **Retention.** `retention-status`, `retention-plan` and `retention-explain` are **experimental**. They sweep the
  server's capsule directory and no other (no `--capsule-dir`, no `--worm-db`), and change nothing. For the registry
  asked for, a WORM database that cannot be read or an unusable policy is **422**. So is, in **any** registry, a
  ledger that is not a file or a WORM database in WAL mode. Ledgers over 16 MiB, a WORM database over 256 MiB, a
  capsule file over 16 MiB (or over the server's read limit), more than 10,000 entries or 256 MiB of capsule files
  are **413**. A ledger that cannot be parsed counts as an active hold, and `warnings` says so.
- **Retention and another registry.** A capsule belongs to no registry, so what stops a deletion is read in every
  one. When a policy or WORM database of **another** registry cannot be read, a preview is still **200**: a purge or
  crypto-shred is listed as held, with a code such as `retention_policy_unavailable` or `worm_state_unavailable`,
  and `retention-status` counts it in `due_now_refused`, as it does a crypto-shred that the
  [retention window](cli-reference.md#pii-erase-window) defers (experimental).
- **What `retention-explain` checks.** Whatever `--registry` and the matching bindings are, it reads in **every**
  registry: the legal holds (`active_legal_holds`), the WORM databases (`worm_locked_until`; one that cannot be read
  is **422**) and the bindings with `legal_hold: true` (`binding_holds`). It does not say whether a seal,
  `retention_days` or `deletion_mode` would refuse a deletion. `nova retention explain` reads the holds and WORM
  databases of the other registries only when a purge or crypto-shred binding matches.
- **Holds of retention bindings.** `active_legal_holds` lists registry holds only. `binding_holds` (`hold_id`,
  `registry`, `binding_id`) are the bindings with `legal_hold: true` that cover the capsule. `binding_holds_unknown`
  (`registry`, `binding_id`, `reason`) is every policy that cannot be read, with the first such binding in it; while
  it is not empty, an empty `binding_holds` does not mean that nothing holds the capsule. Each of the two lists stops
  at 500 rows, and `truncated` is then `true`. More than 500 registries with a policy is **413**.
- **`worm_locked_until`** of `retention-explain` is when the WORM lock that keeps the capsule ends. It is `null` when
  no WORM lock keeps it, also when one has ended.
- **What a retention answer says.** `warnings` says when capsules could not be read (no binding is judged for them)
  and when a binding with `legal_hold: true` holds the capsule of `retention-explain`. A reason in a preview is the
  code, without the text of an error: only the reasons made of ids keep their rest, and a capsule that cannot be
  read is named by its directory name. Below `admin`, `subject_in_retained_capsule` is the code alone, because
  which runs share a subject is for `admin`, as `pii-status` is.
- **Limits.** Each list in a result stops at 500 rows, and the lists together at about 4 MiB; `truncated` is then
  `true`. A result that is not a list and is over 4 MiB, or a prompt version that is stored in more, is **413**. One
  operation that takes over 10 seconds, or that waits 2 seconds for a locked registry, is **504**.
- **Four at a time.** Four operations run at a time, for all callers together, and the next is **429** with
  `Retry-After`. One that was answered **504** for its time keeps its place until it has ended, so four slow reads make
  every console read answer **429** until then.
- **A registry with changes that are not checkpointed** and that no process has open is read from a private copy.
  Over 64 MiB that is refused with **503**, and a copy stops when the 10 seconds are over. A copy left by a killed
  process is removed when the same user's next one is made, once it is an hour old.
- **Errors.** What does not exist is **404**. A stored record that cannot be used is **422**; the command says which.
  The text names no path; the server log has the details under the reference in it. For an experiment record the log
  has the class of the error and, for a damaged record, its file name, not what the record holds.
- **Members of a session.** `session-show` adds `from_session_folder: true` to a member read from the session's own
  `capsules/` folder, which `GET /api/runs/{run_id}` does not open; `nova session show --json` has no such field.
  A member reported `missing` was not read by this server: a location that the session records is not followed.
  That includes a member whose capsule under the same id in the server's folders does not match, while the
  recorded location names another place: it is not reported `tampered`, as that capsule may not be the one.
- **Server paths.** A credential below `admin` gets an absolute path shortened in `evidence_ref` and `policy_ref`
  (`label-status`) and `source` (`pricing-show`), and only the last component and the digest of a `capsule_ref`
  (`session-list`, `session-show`), and `capsule_dir` (`session-show`) and `path` (`view-show`) shortened like the
  other paths; a warning says so.
- **Evaluation, review and job records below `admin`.** In `annotate-queue-list`, `annotate-queue-show`,
  `comment-list`, `eval-score-list`, `eval-score-config-list`, `experiment-list`, `experiment-show`,
  `experiment-compare`, `hitl-context-verify`, `jobs-list`, `jobs-status`, `preservation-reseal-verify` and
  `preservation-ltv-verify`, every text of the record is cleaned in
  the same way as for sessions and saved views, below. No key is left out, and under `metadata`, `query`,
  `extensions`, `payload` and `result` a value under a key that names a secret is redacted too. A record that
  something was withheld from shows `[REDACTED]` for its own `content_hash` or `content_digest`. The `error` of a job
  reads `[REDACTED]`: it can be a traceback, which these rules do not clean reliably. In the report of a replay job
  (`result.report`), what comes from the run (errors, reasons, warnings, check details) reads `[REDACTED]` too; types,
  kinds, verdicts, counts and digests stay.
- **Sessions and saved views below `admin`.** In `session-list`, `session-show`, `view-list`, `view-show`, the
  `filters` of a `trend` of a saved view, and `GET /api/views`, text that a user wrote is cleaned for a credential below
  `admin`: a secret that the redaction rules know, and the value under a `metadata` or `query` key that names one, is
  redacted, an e-mail address reads `[MASKED:email]`, an absolute or Windows path is shortened, and a text over 16 KiB
  is withheld, as is a YAML value that is no text (`!!binary`). A console read warns when something was;
  `GET /api/views` offers no Runs-view form for a view whose filter was changed, and answers **504** when the cleaning
  takes longer than 10 seconds. A view's `view_hash` reads `[REDACTED]` when anything the hash covers was changed or
  left out (also in the display preferences, which the list does not show), so that it cannot confirm a guess. `admin` gets the record as it is stored. Invisible characters (zero-width, bidirectional and
   other format or control characters) do not hide a shape from the rules; a word that nothing is taken from keeps them. **Cleaning catches known shapes
   only**: a secret, a name or a location written in another way is shown, and so are session ids. A path with
  a space in it can keep what follows the space.
- **Dashboards and widgets below `admin`.** `GET /api/dashboards`, `/api/dashboards/{id}` and
  `/api/dashboard-widgets/{id}/data` clean their text in the same way, also the reason a file is
  refused with. A `cli_equivalent` of the widget data that the cleaning would change reads
  `[REDACTED]`. An export is the stored file and is never rewritten: a `read` or `audit` token
  is answered **403** when the cleaning would change the file, and
  `POST /api/dashboards/validate` then gives it no `existing` and no `current_sha256`, and
  `action` reads `update`, also when nothing would change. `operate`, which can store over the
  file, gets the export and the preview as stored. `POST /api/query` is not changed by this: it
  answers its rows as they are recorded. A text such as `Tokens: input` or `total_tokens = 0`
  reads as a named secret: it is masked, and a `read` token gets no export of that file.
- **Hold reasons below `admin`.** `GET /api/holds` cleans its text in the same way: what
  somebody wrote as the reason of a hold is not shown as stored. Registry names, hold ids,
  dates and counts stay unless they match one of the shapes. `admin` gets the record as it
  is stored. The same limits of the cleaning apply.
- **View ids below `admin`.** The id of a saved view is made from its name. Where the cleaning changes the name or the
  id, `view-list`, `view-show`, the `view` of a `trend` and `GET`/`POST /api/views` show a stand-in,
  `view-withheld-` and 16 hex digits, and `cli_equivalent` and the file `path` read `[REDACTED]`. `view-show`,
  `trend` and `DELETE /api/views/{view_id}` take the stand-in as well as the stored id, which keeps working. The
  stand-in changes when the server restarts, so list again after a restart; `nova view` does not know it. It is known
  to one server process: `nova serve` runs one, and `nova server` has none of these routes. Several `nova serve`
  processes behind one address would each give their own. Below `admin`, a `DELETE` of an id that does not exist names
  no other ids, both lists are ordered by the ids they show, and `GET /api/views` counts the view files that cannot be
  read without naming them.
- **Everything else is returned as it is stored.** That includes a prompt's `template`, `variables` and `config`, so a
  prompt matches its `content_hash`, and other texts that users write: the reason of a label move, and the notes and
  commit messages of labels and prompts. **A path that somebody wrote in one of them is shown to a `read` token.**
- **Not audited.** A read writes no audit record, and neither does a **401**. A credential without the
  scope is **403** and writes `authz.denied`, as on every route.

### Checks on uploaded files (experimental)

*Status: **experimental**, under the same flag, `--console-read`.* Fourteen commands that read a document you hold
answer for an uploaded copy of it. Ten name no run and read no store of the server. Four check the document against
one run of the server's capsule directory, which `run_id` names. The form of each of these commands in the dashboard's
[Commands tab](dashboard.md#checks-of-a-file-you-hold-experimental) takes the files, or call the route.

| Method | Path | Scope | Files (most bytes) and other parameters | The same as |
|---|---|---|---|---|
| `POST` | `/api/console/read/a2a-card-verify` | `read` | `facet` (64 KiB) | `nova a2a-card verify` |
| `POST` | `/api/console/read/assure-alarm-check` | `read` | `window` (64 KiB); optional `drift_flags`, `p0`, `p1` | `nova assure-alarm check` |
| `POST` | `/api/console/read/assure-impact-report` | `read` | `corpus` (1 MiB, at most 5,000 runs); optional `worst` (0–100) | `nova assure-impact report` |
| `POST` | `/api/console/read/assure-run-check` | `read` | `attestation` (64 KiB); `now` (RFC 3339) | `nova assure-run check` |
| `POST` | `/api/console/read/passport-verify` | `read` | `document` (64 KiB, at most 64 components) | `nova passport verify --json` |
| `POST` | `/api/console/read/mcp-card-validate` | `read` | `card` (64 KiB) | `nova mcp card validate --json` |
| `POST` | `/api/console/read/eval-dataset-version-verify` | `read` | `chain` (1 MiB, at most 10,000 entries); optional `ref`, `public_key` (PEM text, 4 KiB) | `nova eval dataset-version verify --json` |
| `POST` | `/api/console/read/replay-equivalence-check` | `read` | `baseline`, `replay` (64 KiB together, at most 1,000 calls each); optional `mode`, `tolerance`, `rule`, `commutable`, `idempotent` | `nova replay-equivalence check` |
| `POST` | `/api/console/read/insurance-sla-verify` | `read` | `sla` (64 KiB); `observed`; optional `evidence_ref` | `nova insurance sla verify --json` |
| `POST` | `/api/console/read/insurance-coverage-check` | `read` | `exclusions`, `facts` (64 KiB each); `event_kind` | `nova insurance coverage check --json` |
| `POST` | `/api/console/read/assure-baseline-verify` | `read` | `pin` (64 KiB); `run_id` | `nova assure-baseline verify` |
| `POST` | `/api/console/read/eval-suite-chain-verify` | `read` | `document` (1 MiB); `run_id` | `nova eval suite-chain verify --capsule --json`, without `--root` |
| `POST` | `/api/console/read/safety-case-verify` | `read` | `case` (1 MiB, at most 1,000 nodes and 10,000 references); `run_id` | `nova safety-case verify --json` |
| `POST` | `/api/console/read/evidence-runai-verify` | `read` | `statement`, `workloads`, `audit` (1 MiB each, at most 5,000 records in an export); `public_key` (PEM text, 4 KiB); optional `run_id` | `nova evidence runai verify --json`, without `--bundle` |

The body is `application/json`. Each file parameter is the **base64 of the file's bytes**; there is no multipart, no
archive and no `Content-Encoding` (**415**), and no parameter names a file, a URL or a private key. The answer
has the shape of a console read, and `result` is what the command prints; the two insurance results have no
`capsule_path`.

```bash
curl -s -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d "{\"document\": \"$(base64 -w0 agent-passport.json)\"}" \
  http://127.0.0.1:8765/api/console/read/passport-verify
```

- **Nothing of the file is kept.** It is held in memory, not written, logged or repeated in a refusal. Each call adds
  one record to the dashboard audit log: the operation, the actor, the size and SHA-256 of each file and the outcome.
  A log that cannot be written is **503** and nothing is checked.
- **Strict reading.** A file that is not UTF-8 JSON, repeats a key, holds `NaN`, is nested past 512 levels, or
  contains the text `PRIVATE KEY`, also spelled with JSON escapes, is **422** (a key that is itself encoded, as
  base64 for example, is not detected); so is one the command cannot use. The text does not say why: run the
  command for that. On every one of these routes a list or an object, of the request or of a file, holds at most
  10,000 items; the table names the lower limits. The signed payload inside the statement of
  `evidence-runai-verify` is held to the same rules: one that is not strict JSON is answered `invalid`, also where the
  command, which reads it less strictly, answers otherwise. A file, a list or a result over its limit is **413**, and a body
  that takes over 10 seconds to arrive is **408**.
- **No answer without a check.** Two empty trajectories, a tool call with a key other than `name` and `arguments`
  (the comparison reads no other), or coverage documents with nothing to compare, are **422**; the commands answer for
  them.
- **A file vouches for itself only.** `a2a-card-verify` compares the card with the fingerprint recorded in the same
  file, and `assure-run-check` takes the time of the last run from the attestation, which is not authenticated. Each
  answer says so in `warnings`.
- **A signature is checked only against the key you send.** `eval-dataset-version-verify` and
  `evidence-runai-verify` name that key by the SHA-256 of its raw bytes, say in `warnings` whether what was signed
  matches it, and say nothing about who holds it. Without `public_key` the status of a chain is `unverified`.
  `a2a-card-verify` checks no signature. At most 500 findings of a chain are listed (`truncated`).
- **A server card is checked from the upload only.** The server fetches no URL; validate one with the command.
- **Two at a time**, apart from the console reads; the next is **429** with `Retry-After`. A check that takes over 10
  seconds is **504**.

#### The four that also read a run

- **The run is named by id.** `run_id` is resolved as for every run route: an unknown run is **404**, and a run that
  is linked from outside the capsule directory or holds a link at its top level is **403**. A path is **422**. The
  refusals repeat neither the id nor a path of the server. The audit record also holds the run id.
- **Nothing is written** to the run or to a store. A run over 256 MiB, or of more than 10,000 files and folders, is
  **413**; so is a score log over 16 MiB or a replay attestation over 1 MiB. A safety case with an id over 256
  characters or an artifact path over 1,024 is **413** too.
- **A match is with what you sent.** A baseline pin is not authenticated, and the `case_hash` of a safety case is an
  unkeyed hash: neither says who wrote the file, and each answer says so in `warnings`.
- **`eval-suite-chain-verify` re-hashes no task or scorer file.** It walks the run's scores to the suite's scorers,
  so its verdict is `broken` or `incomplete`, never `intact`.
- **`evidence-runai-verify` checks the signature against `public_key` only**, and names that key by the SHA-256 of
  its raw bytes. `result.check` is `consistent`, `invalid` or `unknown`, with `reasons`. A statement that names a
  capsule is `unknown` without `run_id`. No export is kept.

## Conditional routes: TV-5 and WebSockets (experimental)

*Status: **experimental**. Hand-maintained, like the section above.*

The TV-5 router (`src/novafabric/serve/topology/router_tv5.py`) is mounted when `nova serve` is
started with `--tv5` or `--topology` (which implies it). `nova serve` builds the router and passes
it to `create_app(extra_routers=...)`, so it is registered before the WebSocket catch-all and the
static site; a bare `create_app()` call does not mount it. Its HTTP routes accept the server token
or an issued token, like every other route, and need `read`.

| Method | Path | Scope | Summary |
|---|---|---|---|
| `GET` | `/api/tv5/live` | `read` | The latest 3D layout `windowId`. `nodeCount`, `edgeCount` and `layoutAgeMs` are placeholders and are always `0`. |
| `GET` | `/api/tv5/windows` | `read` | Stored snapshot windows whose `timestamp` is within the optional `from`/`to` query bounds (Unix seconds). |
| `GET` | `/api/tv5/snapshot/{window_id}` | `read` | One snapshot, as JSON or msgpack (the store's content type). A `window_id` outside `[a-z0-9_-]+` is **400**; an unknown or expired one is **404**. |
| `WS` | `/api/tv5/ws` | — | Pushes `{"type": "snapshot", "windowId": …}` when a new layout is stored; answers `{"type": "subscribe"}` with `{"type": "subscribed", …}`. |
| `WS` | `/topology/stream` | — | Only with `--topology`. TDP v1 stream of topology delta events as binary Arrow IPC frames. The client must offer the `nova-tdp-v1` subprotocol (close code **4400** otherwise). `{"type": "resume_from", "checkpoint_id": N}` replays every event after `N` from the last 60 s (at most 60,000 events), or nothing when any of them has aged out or been evicted, in which case the client needs a full reset. A replay is never sent with a hole in it. |

WebSocket routes are outside the scope table (the app-level authorization dependency does not run
for WebSocket connections). Each checks, before it accepts the connection, that the `Host` header is
localhost or listed and that any `Origin` matches it (close code **4403**), and that it carries a [stream ticket](#live-streams-tickets-and-token-re-checks)
in `?ticket=` or a token as `Authorization: Bearer`: the server token (`.serve-token`) or an issued token.
Either way the token must be the server token or a token that holds `read` or more; anything else closes
with **4401**, and `POST /api/stream-ticket` answers a token without `read` with **403**.
Browsers cannot set headers on a WebSocket connect, so they use a ticket. A WebSocket to any other
path is closed with code
**1011**.

## Reads of a capsule whose seal does not verify (experimental)

*Status: **experimental**. Hand-maintained, like the section above.*

The routes below still answer for a capsule whose seal does not verify, and say so: the
response carries `seal_status` (`invalid` or `digest_mismatch`) and `seal_reason`. Both are
absent for a sound or never-sealed capsule (one exception: `emit-openlineage`, below). The check
uses the `novaseal.yaml` profile, so a pinned signer CA applies.

| Route | What else changes |
|---|---|
| `POST /api/runs/{run_id}/validate` | `valid` is `false` and `errors` names the seal |
| `GET /api/governance/classify` | `note` starts with a warning that the asset block cannot be trusted |
| `GET /api/runs/{run_id}/safety-case` | no claim is `SUPPORTED` (those are `CONTESTED`) |
| `GET /api/runs/{run_id}/diagnose` | the attribution's `note` starts with a warning |
| `GET /api/evidence/completeness/{run_id}` | the flag only |
| `GET /api/runs/{run_id}/replayability` | `current.replayable` is `none`, with `strict_mocked: refuse` and the refusal where `nova replay` refuses; `recorded` is withheld (`recorded_state: invalid`) |
| `GET /api/runs/{run_id}/forensics-timeline` | the flag only |
| `GET /api/runs/{run_id}/file/{path}` | the flag only |
| `GET /api/runs/{run_id}/energy` | the flag only |
| `GET /api/runs/{run_id}/ledger` | `ok` is `false` and `reasons` names the seal; a ledger that was OK reads `TAMPER` (`exit_code` 3) |
| `GET /api/runs/{run_id}/redaction-proof` | the flag only |
| `GET /api/runs/{run_id}/redaction-xray` | `coverage` is `null` |
| `GET /api/lineage/{run_id}/emit-openlineage` | the flag only; the events are unchanged. Also flagged, as `invalid` with `seal_reason: seal_config_unusable`: a run without a seal, or whose seal could not be checked, while the NovaSeal configuration of the server cannot be used. The command refuses these |

The run tree and lineage routes flag each run they list instead, with `seal_invalid: true` (the
field is absent otherwise); they refuse nothing. `GET /api/runs/{run_id}/tree` flags the nodes,
`GET /api/runs/{run_id}/children` flags the children and `GET /api/runs/{run_id}/run-lineage` the
edges read from such a capsule. The last two also carry `seal_status` and `seal_reason` for the
run asked about. `POST /api/lineage/import` still imports, and lists those capsules in
`seal_invalid_runs`.
`GET /api/runs/{run_id}/tree` takes the status of a sealed run from the signed manifest, not from
`capsule.json`. Each of its nodes also carries `membership_verified` (additive; always present),
about the node's parent and role, which are read from `capsule.json`: `true` when a valid seal names
that file and it still matches, `false` when the capsule is sealed and the seal does not cover it
(edited since sealing, added after it, or a seal that does not verify), `null` when the capsule is
not sealed or is a placeholder for a missing run, so nothing signed exists to check.

A `model_call_count` or `tool_call_count` in a `capsule.yaml` that is not a whole number from 0 to
2147483647 (text, a negative or larger number, `true`, a list, `.inf`, `null`) is added to no total.
The run stays in the run counts, its count reads as `null` in the run list and run history, and
`GET /api/reports/capsule-compare` answers it as `(not a count)`. `GET /api/reports/cost-burn` and
`GET /api/reports/executive-summary` then carry a `runs_missing_counts` column, and
`GET /api/analytics/summary` a `runs_missing_counts` in `aggregate.notes` and in each bucket it
applies to: how many runs have a count that is not in the totals. It also counts a run whose
`capsule.yaml` is over the index limit, which records no count. Absent when there is none.

The reports and the analytics summary refuse nothing for an invalid seal either. Each field below is present only when
it applies:

| Route | With an invalid seal |
|---|---|
| `GET /api/reports/run-history` | `seal_invalid: true` on the run's row; `seal_invalid_count` counts the rows of that page. The CSV always has a `seal_invalid` column |
| `GET /api/reports/capsule-compare` | a `seal_invalid` row (`true` or `false`; a run that is not found is a `404`) and `seal_invalid_count` |
| `GET /api/reports/executive-summary` | the runs stay in the totals; `seal_invalid_count` in the answer and a `seal_invalid_runs` column |
| `GET /api/reports/cost-burn`, `GET /api/reports/throughput` | the runs stay in the totals; `seal_invalid_count` in the answer and a `seal_invalid_runs` column that says which agent or window holds them |
| `GET /api/analytics/summary` | the runs stay in the totals; `seal_invalid_count` |

The last three rows of this table verify at most the newest 1,000 sealed runs in the window. When there are more,
`seal_unchecked_count` (column `seal_unchecked_runs`) says how many were not checked, so a missing
`seal_invalid_count` then does not mean that every seal verifies.

The same holds for these, where each field is present only when it applies:

| Route | With an invalid seal |
|---|---|
| `POST /api/runs/{run_id}/validate-distributed` | `seal_status` and `seal_reason` for the parent; the verdict is unchanged |
| `GET /api/runs/stream` | `seal_invalid: true` on the run's event |
| `POST /api/topology/seed`, `WS /topology/stream` | the answer names the runs in `seal_invalid_runs`, and the `add_node` event of each carries `seal_invalid: true`. At most the 1,000 most recently changed sealed capsules of one seed are verified; `seal_unchecked_count` counts the rest |

A node already in the topology is not checked again: its seal is read when it is first seeded,
and by a later `POST /api/topology/seed`, which names it in the answer but sends no new event.

Signing is different: `POST /api/seal/sigstore/sign` **refuses** such a capsule with **409**, as
the export routes do, and nothing is sent to Sigstore. A capsule with no seal is signed as before.

On `nova server`, `GET /v0/capsules`, `GET /v0/capsules/{run_id}` and `POST /v0/capsules` answer
`seal_invalid: true` (absent otherwise) for a capsule whose seal does not verify. The list
verifies only the returned page. An upload of such a capsule is still stored. This is the
filesystem capsule store: with the [S3 store](ops/server-deployment.md) (experimental) an upload
whose seal does not verify is refused (**422** `capsule_not_sealed`), a stored capsule that no
longer verifies is not served (**500** `capsule_integrity_failed`), and the list does not check
seals.

`GET /v0/capsules/{run_id}` answers **413** `capsule_file_too_large` for a run whose `capsule.yaml`
is over 16 MiB (works today). `GET /v0/capsules` lists a run whose `capsule.yaml` is over the index
limit (`NOVA_INDEX_MAX_MANIFEST_KB`, default 4 MiB) with the status `unreadable`, also when it is
paged with an old offset cursor. A `capsule.yaml` with a value the runs index cannot hold (a
mapping where text belongs, an exit code or duration past 64 bits, bytes (`!!binary`), a very
long number, a `run_id` with an unpaired surrogate or one that is a list or a mapping) is listed
the same way (under the name of its directory when that value is the `run_id`), and the server log
names the field. `POST /v0/capsules` answers **400** for a `run_id` that is not
a string, and, with the S3 capsule store, for a capsule that does not fit in one commit object,
before any file is uploaded *(experimental)*.

**Large runs on `nova server`** *(works today)*. `POST /v0/evidence`, `POST /v0/replays`,
`POST /v0/capsules/{run_id}/scores` and `GET /v0/runs/suggest-register` load capsule files whole, so
they answer **413** `capsule_file_too_large` for a run over the
[limits of a shared `nova serve`](#long-runs-paging-and-the-comparison-limits), and nothing is written.
A score submission also counts the stored scores of a sealed capsule, which are kept outside it. The
message names the environment variable to raise (`NOVA_SERVE_MAX_DIFF_BYTES`, for example);
`nova server` has no option for them. The `nova` command line has no such limit.

**Replays at once on `nova server`** *(experimental)*. One server process runs at most
`replays.max_concurrent` replays at a time (default 16, 1-256;
`NOVAFABRIC_SERVER_REPLAYS_MAX_CONCURRENT`). While that many are running, `POST /v0/replays` answers
**503** `server_busy` with `Retry-After`, and no job is created. A cancelled replay keeps its place
until its work ends.

**Unknown lineage refs** *(works today)*. `GET /v0/lineage/provenance` and `/blast-radius` take a
stored ref (`local:my-agent@1.0.0`) or a bare `name@version`, which finds the local asset. They and
`/replay-chain` answer 200 with an empty list for a ref without results, and `known` says how to read
it: `true`, the graph holds the ref; `false`, it does not; `null`, the server cannot tell this caller.
`null` comes only with an empty list, for a caller limited to a workspace or tenant (a
workspace-bound API key, or a user whose role is only a membership): lineage records neither.

**Rows left out** *(works today)*. `GET /v0/lineage/blast-radius` and `/provenance` return at most
10,000 nodes: over that `nodes_truncated` and `truncated` are true (`truncated` alone means the depth
limit). `GET /v0/lineage/replay-chain` returns at most 10,000 rows, then `truncated` is true. The lists
of organizations, workspaces, service accounts, roles, API keys and webhooks return
at most 10,000 rows and say so in `truncated`; `total`, where present, counts the rows returned.
`GET /v0/workspaces/{ws_id}` returns at most 10,000 `memberships` and says so in
`memberships_truncated`.

**Replay events** *(experimental)*. `GET /v0/replays/{replay_id}/events` numbers its progress events
with `id`. After a lost connection a standard event-stream client sends the last one in the
`Last-Event-ID` header and gets only what it missed. The query parameter of the same name does the
same, and wins when both are sent. An id the stream did not send (not a number, or past its last
event) starts it from the first event. The last event names the final state (`completed`, `failed` or
`cancelled`) and has the `id` `end`. A standard client reconnects whenever a stream ends; when the
replay has ended and the id is `end` (in the header or the query parameter) or that of its last
numbered event, the answer is **204**, which tells the client to stop. A client that did not get the
final state reads it from `GET /v0/replays/{replay_id}`. A server that does not hold the progress
events (after a restart, for an old replay, or in another worker process) cannot check a number: it
sends the final event, and answers **204** when the client comes back with `end`.

**Replay text below `admin`** *(experimental)*. A caller below the `admin` role gets a replay job, from
all four `/v0/replays` routes, as the console read `jobs-status` gives it below `admin`: its `error`
reads `[REDACTED]`, and in the report an event carries, what comes from the run (errors, reasons,
warnings, check details) reads `[REDACTED]` too, while types, verdicts, counts and digests stay.

**Webhook delivery** *(experimental)*. Past `webhooks.queue_max` sends or retries waiting for one
webhook, a further delivery ends `failed`; it can be redelivered.
`POST /v0/webhooks/{hook_id}/deliveries/{delivery_id}/redeliver` answers **409** `not_redeliverable`
for a delivery that is neither closed (`failed`, or `dropped` with its payload) nor left pending by a
stopped process for over an hour, and for one whose payload the delivery log holds only in part
(over 64 KiB); nothing is then sent.

**De-provisioned identities** *(experimental)*. A credential whose subject SCIM de-provisioned is
answered **401**. A subject that is no stored `userName` (the `sub` of an OIDC token, the owner of an
API key, the subject of an offline token) is also refused when every user with that `externalId` is
deactivated or deleted.

**SCIM lists** *(works today)*. `GET /scim/v2/Users` and `/scim/v2/Groups` are paged with `startIndex`
(from 1) and `count` (RFC 7644, section 3.4.2.4). One answer holds at most 200 resources, also when
`count` is larger or absent; `totalResults` is the whole number, and `count=0` returns only that. A
page of groups also ends early when its groups have over 100,000 members together, so ask for the next
page from `startIndex` + `itemsPerPage`. One group is always returned with all its members. A stored
email that holds a character no answer can encode is returned with U+FFFD in its place, and the server
log names the user's id; provision the user again to correct it.

## Writes into a sealed capsule (works today)

When a directory the server writes to (for example the evidence directory or
`NOVAFABRIC_HOME`) is inside a sealed capsule, a request refused for that reason answers
**409** and writes nothing there. The message names no server path; the log does. `nova serve`
answers `{"detail": "..."}`, and `nova server` answers its error envelope with code
`sealed_capsule`. `POST /api/otlp/v1/logs` is the exception: it stores nothing, logs a warning
and counts the records as rejected (`partialSuccess`).

## Health & meta  (10)

| Method | Path | Summary |
|---|---|---|
| `GET` | `/` | serve no dashboard |
| `GET` | `/api/adapters` | List registered Nova framework adapters with availability flags. |
| `GET` | `/api/docs` | Page without script that links to the OpenAPI document. |
| `GET` | `/api/doctor` | Run diagnostic checks on the NovaFabric installation (nova doctor). |
| `GET` | `/api/health` | health |
| `GET` | `/api/openapi.json` | openapi |
| `POST` | `/api/stream-ticket` | Mint a single-use ticket for one live stream (`read` scope). See [Live streams](#live-streams-tickets-and-token-re-checks). |
| `GET` | `/api/stats` | Aggregate counts for the HomeTab. `incomplete_run_count` (additive, experimental, #273): runs whose capsule still carries `metadata.capture_incomplete` (the run list's `capture_incomplete`), also counted by recorded status. It is `null` when the run counts are refused (the runs index is behind the disk, or there is no index and the store is over the [no-index limit](#reads-with-no-runs-index)), and while a large store is being checked: each refresh reads at most 2,000 manifests or 64 MiB, so a store of N capsules reaches a number after about N / 2,000 refreshes (the stats refresh every few seconds). Absent on older servers. |
| `POST` | `/api/validate-spec` | Validate an asset YAML spec without registering — mirrors `nova validate <spec>`. Specs are handled one at a time and parsed off the event loop, here and in the two registration routes, as in `nova server`'s `POST /v0/assets`; the registry write runs on the loop. |
| `GET` | `/api/version` | Server `version`, `build_sha` and `build_sha_source` (`stamp`: the commit a release build was stamped with, or `NOVA_BUILD_SHA`; `git`: a source checkout's commit, not a release build; `unknown`: an installed wheel without a stamp), dashboard API contract (`api_contract`, `MAJOR.MINOR`) and the `capabilities` it serves, read off the mounted routes (flag-dependent ones listed in `flag_dependent`), and an optional `identity` block ([what it carries](#the-identity-block-of-get-apiversion)) and an optional `access` block ([what the credential may not call](#the-access-block-of-get-apiversion)). `read` scope. Experimental (#263); see "Version diagnostics" in [dashboard.md](dashboard.md). |

## Runs & capsules  (34)

| Method | Path | Summary |
|---|---|---|
| `POST` | `/api/capsule-migrate` | Migrate a v0.1.x capsule directory to v1.0.0 format (ADR-0034 §6). `source` must be under a read root and `output` under a write root (see [Paths in requests](#paths-in-requests)). |
| `POST` | `/api/otlp/v1/traces` | Ingest OTLP OTel GenAI spans into a run capsule (NF-034, experimental). A body over 16 MiB is a 413; more than 100,000 spans, or 1,000,000 list items (attributes, events, links and the rest), is a 400, and nothing is written (experimental). The response lists the written capsules in `capsules`, and `spans_ingested` says how many spans were imported. An export with no GenAI span, guardrail record or agentic-run approval is a 200 that writes no capsule: `partialSuccess.rejectedSpans` counts its spans and the server logs a warning (experimental). With the server's `NOVA_OTLP_SPLIT_TRACES=1` (experimental) each trace gets its own capsule, up to 32 per request, and `capsule_id` is only the first written. A request sent again gets the capsules it already made, with `received_again` (experimental). `schema_urls_unknown` and `schema_url_missing_spans`, present only when there is something to say, name the `schemaUrl` values the mapping does not know and count the spans that state none (experimental). The route has no rate limit; [what bounds it](operator-guide.md#request-bodies-in-hand-nova-serve). See "One capsule per trace" and "A request that is sent again" in [user-guide.md](user-guide.md#seal-an-otlp-trace-export-as-evidence-experimental). |
| `POST` | `/api/otlp/v1/logs` | Ingest OTLP log records into the sidecar log store, never into a capsule (ADR-0293, experimental). The body is read bounded: over 16 MiB is a 413 before it is buffered. Both OTLP routes take `Content-Encoding: gzip` (one member; experimental): the cap applies to the decompressed bytes too, and another encoding is a 415 that names it. A resource, scope or log record entry that is not an object is a 400, and nothing is stored (works today). A JSON body of more than 1,250,000 objects and arrays, or a protobuf one of more than 1,000,000 list items, is a 400 before it is parsed or decoded; the trace route has the same JSON bound (experimental). |
| `GET` | `/api/runs` | list runs. With no runs index it can be partial: see [reads with no runs index](#reads-with-no-runs-index). |
| `GET` | `/api/runs/cost-summary` | Return per-run token and cost totals from ClickHouse. |
| `GET` | `/api/runs/search` | Cursor-based run listing. True keyset paging: the cursor seeks the index directly — O(page), no cursor-to-offset conversion (ADR-0199 B2). |
| `GET` | `/api/runs/stream` | Server-Sent Events stream of new run summaries. A client more than 64 runs behind gets `event: resync` and the stream ends: reconnect and reload the run list. While no run arrives it sends `event: heartbeat` (`data: {}`) every 15 seconds; the dashboard treats a stream that has sent one and then stays silent for 45 seconds as dropped, reconnects and reloads the list. |
| `GET` | `/api/runs/suggest-register` | Return asset registration suggestions derived from recent capsules. **422** when one is damaged, **413** when a file of one is over a [read limit](#long-runs-paging-and-the-comparison-limits). |
| `DELETE` | `/api/runs/{run_id}` | Delete a capsule directory, subject to legal holds, WORM locks, seals, and `deletion_mode: prohibited` and the retention window of any registry's retention policy (409; `force=true` skips the window only). Finishes a delete that was killed midway. Optional `not_erased` and `residue` say that [copies or leftover bytes remain](cli-reference.md#nova-capsule-delete-capsule-id). |
| `GET` | `/api/runs/{run_id}` | get run |
| `GET` | `/api/runs/{run_id}/children` | Return parent capsule metadata + list of child capsule summaries. A sealed capsule's `status` and `exit_code` come from its signed payload (`.seal/manifest.dsse`), never from an unsealed `capsule.yaml`/`capsule.json` beside it. |
| `GET` | `/api/runs/{run_id}/diagnose` | Attribute a failed run to its most likely responsible step. |
| `GET` | `/api/runs/{run_id}/energy` | Energy-Anchored Action Receipts + conservation for a run (ADR-0093). |
| `POST` | `/api/runs/{run_id}/export-system-card` | Generate and SEAL an auto-generated system/audit card. A signed answer holds `card`, the DSSE envelope `sealed`, and `public_key_pem`, the public key that [`nova verify-envelope`](./cli-reference.md#nova-verify-envelope-envelopejson---key-pem) checks it with; the server writes no card file. |
| `GET` | `/api/runs/{run_id}/file/{filepath:path}` | get run file |
| `GET` | `/api/runs/{run_id}/forensics-timeline` | Reconstruct a deterministic forensics timeline from a run's sealed capsule (ADR-0155 D1; see note below). |
| `GET` | `/api/runs/{run_id}/ledger` | Adversary-anchored ledger verification status (ADR-0094). Structural only: no signer key is checked, and `reasons` says so on an OK result and names `.jsonl` streams the checkpoint does not cover. `status` is `NO_CHECKPOINT` when the run was never anchored and `CHECKPOINT_UNREADABLE` when a checkpoint is there and cannot be read; `exit_code` is 10 for both. |
| `POST` | `/api/runs/{run_id}/redact` | redact endpoint |
| `GET` | `/api/runs/{run_id}/redaction-proof` | get redaction proof endpoint |
| `GET` | `/api/runs/{run_id}/redaction-xray` | Field-protection overlay for one capsule (ADR-0174). |
| `POST` | `/api/runs/{run_id}/replay/dry-run` | dry run replay endpoint |
| `POST` | `/api/runs/{run_id}/replay/exact` | exact replay endpoint |
| `POST` | `/api/runs/{run_id}/replay/forensic` | forensic replay endpoint |
| `POST` | `/api/runs/{run_id}/replay/semantic` | semantic replay endpoint |
| `GET` | `/api/runs/{run_id}/run-lineage` | List spool lineage edges for a distributed run — nova run lineage. `skipped_lines` counts lines left out; see [routes that look through every run](#long-runs-paging-and-the-comparison-limits). |
| `GET` | `/api/runs/{run_id}/safety-case` | Compile an evidence-grounded safety case for a run (ADR-0095). |
| `GET` | `/api/runs/{run_id}/scan-secrets` | Report secret/PII findings from the redaction log — nova scan-secrets. |
| `POST` | `/api/runs/{run_id}/scores` | Append one externally-computed score to the run (``scores.jsonl``, or the score store when sealed). 409 when the capsule's seal does not verify; the run detail routes then add a `seal_invalid` entry to `findings`. |
| `GET` | `/api/runs/{run_id}/tool-permission-events` | Return ToolPermissionEvent records for a capsule, at most 10,000; adds `events_total`/`events_truncated` (works today). |
| `GET` | `/api/runs/{run_id}/tree` | Show the parent/child capsule tree — nova run show --with-children. |
| `GET` | `/api/runs/{run_id}/trust-radar` | Trust guarantees for one capsule (ADR-0173). |
| `POST` | `/api/runs/{run_id}/validate` | Validate a capsule's schema and required files. 413 when `lineage.jsonl` is over 16,000,000 bytes (`nova validate` has no such limit). |
| `POST` | `/api/runs/{run_id}/validate-distributed` | Check a distributed parent capsule's own child counts; worker capsules are not opened (nova run validate-distributed). |
| `POST` | `/api/runs/{run_id}/verify` | Verify DSSE signature + RFC 3161 timestamp + Merkle log inclusion + the ADR-0251 capsule binding with the same function as `nova verify <capsule-dir>`. A [seal removed without a record](architecture/sealing-and-verification.md#a-removed-seal) answers `sealed: false, tampered: true`, and `seal_logged_and_gone: true` when the NovaSeal log holds that run's seal. A run whose `capsule.yaml` is gone but which still has something at `.seal` is `valid: false`, not **404**, also when `.seal` is a file or cannot be read; a link there is refused with **403**. Without a `novaseal.yaml` on the host it verifies from the capsule alone, as `nova verify` does, and returns every check with `configured: false` (up to v0.106.0 it returned only `configured: false` and verified nothing). An unusable `novaseal.yaml` is `valid: false`. Opens configured logs read-only; creates nothing. Additive per-check fields (#271), named as in `nova verify --json` where it has them: `capsule_id_ok`, `manifest_file`, `manifest_present`, `manifest_ok`, `unsealed_manifests`, `unsealed_refs`, `evidence_digests_present`, `evidence_digests_ok`, `binding_errors`, `ca_chain_checked`, `ca_chain_ok`, `ca_chain_reason`, `ca_chain_validated_at` (ADR-0327: the trusted timestamp the chain was validated at, `null` = now), `tsa_chain_checked`, `tsa_chain_ok`, `tsa_chain_reason`, `identity_statement`, `pae_encoding`, `signing_intent`, `signing_intent_status`, `timestamp_present`, `timestamp_strict`, `log_notes`, `capture_tampered`, `special_entries`, `not_covered_by_seal` (the capsule-relative paths of files added that the seal does not cover; they never fail `valid`; `[]` when every file is covered, `null` when that was not checked), `redaction_proof` (`present`, `usable`, `sha256`, `findings_total`, `unsafe_skips`), `recorded_inputs` (`input_files`, `asset_records`) and `capture_incomplete` (why the capture did not finish, or `null`; a capsule that did not finish is never `valid`, sealed or not) and `unreadable_lines` (how many lines of the capsule's JSONL streams are not valid JSON objects; `null` when a stream could not be checked or was not looked at (at most 64 are); it does not change `valid`): counts and one digest, never content. `*_present: false` means that half of the binding did not run (not a pass); `*_chain_ok` is `null` when no anchor was configured. Omitted for an unsealed capsule (except `not_covered_by_seal`, which is `null`), for an unusable `novaseal.yaml`, and when `verify_capsule` raises (the route then returns `valid: false`, and `errors` names the failure and a server-log reference, see [Error text in responses](#error-text-in-responses-works-today)). A capsule whose seal was removed with `nova redact --force-unseal` returns `sealed: false`, `unsealed: true` and `unseal` (the latest record entry); where no record explains a kept seal it returns `inconsistent: true`, `kept_seals` and `unseal: null`. Where `unseal-record.json` cannot be used it returns `sealed: false` and `unseal_record_unusable: true`: whether the seal was removed on purpose is then not known. **Experimental:** `sealed_manifest_digest` and `sealed_manifest_digest_status` name the signed manifest that was checked, or say why there is none, with the same values as [`nova verify --json`](cli-reference.md#nova-verify-capsule), also for a capsule without a seal. Quote the digest together with `valid`. `capsule_id` is not that value: it is copied from `log-entry.json`. The status `removal_not_checked` means that there is no seal and this host's NovaSeal log was not read, so a removed seal is not ruled out; it is not a finding. Both fields are absent when the check did not run: an unusable `novaseal.yaml`, or `verify_capsule` raises. |

### Runs whose capture stopped part way (works today)

A capsule left by a `nova capture` that was killed or hit a full disk keeps the
`status` its first manifest recorded (often `success`) and carries
`metadata.capture_incomplete` (see
[If a capture stops part way](architecture/run-capsule.md#if-a-capture-stops-part-way)).
`GET /api/runs` (`runs[]`), `GET /api/runs/search` (`items[]`) and `GET /api/runs/{run_id}`
add `"capture_incomplete": true` for such a run, so a client never shows it as a finished
success. The field is additive and optional: a finished run does not carry it, and the
`status` values are unchanged. On the runs-cache path each listed row's capsule is read
once, bounded, without following a link; a directory with no `capsule.yaml` is not a
listed run.
The content search scopes (`scope=content` or `all`) add neither this field nor the next one.

The same three answers add `capture_gaps` *(experimental)* for a run whose manifest says
something was not captured, so that a call count of 0 is not read as "no call was made". It is
an object of fixed words, never the recorded reason: `wire_capture` (`unavailable`,
`not-reported`, `none-active`, `skipped-concurrent`, `scoped-truncated` or `unrecognised`),
`in_pod_capsule_sync` (`failed` or `damaged`), `workload_output: "incomplete"`, `capture_health: "not-written"`
(capture lost records and could not write `capture-health.json`, and the counts it left in the manifest
do not show that the call records are whole) and, on a run list row whose
manifest could not be checked, `manifest: "not-checked"`. The field is additive and
optional: a run with nothing missing does not carry it. In the reports,
`GET /api/reports/run-history` adds a `capture_gaps` column (`wire_capture=unavailable`) for the
call records (its streamed CSV always has that column, last), and `executive-summary` and `cost-burn` add `runs_with_capture_gaps` (and
`capture_gaps_unchecked_runs` for runs beyond the 10,000 newest capsules or whose manifest
could not be read), only when not zero. `GET /api/analytics/summary` and `GET /api/cost/report`
carry the same two top-level fields under the same rule. The analytics answer counts the runs
its totals cover; the cost report counts the capsules whose manifest was written inside the
requested days (of the one run with `run_id`).

`GET /api/runs/{run_id}` skips a JSONL line it cannot parse (for example a record cut short
when the disk filled) instead of failing, and then adds `"unparsed_lines": {"<file>": <count>}`
naming each stream and how many non-blank lines were left out (**works today**, additive and
optional: absent when every line parsed).

### Reads with no runs index

*(Experimental.)* With an empty runs index, `GET /api/runs`, `GET /api/runs/search`,
`GET /api/stats` and the capsule fallback of `GET /api/cost/report` read the capsules on disk.
One request reads at most 2,000 of them.

| Route | Over the limit |
|---|---|
| `/api/runs`, `/api/runs/search` | the 2,000 last by directory name (for run ids, the newest) are read. The response adds `truncation: {read, on_disk, reason, remedy}`; `total` and `total_approx` count only what was read, and filters and search do not see the other runs |
| `/api/stats` | no manifest is read; the run counts are `null` and `aggregate.condition` is `truncated_source` |
| `/api/reports/run-history` and its export | the report covers only the capsules read and says so: the JSON adds `truncated: true`, `truncation` and `notes`, and the CSV is named `run-history-partial.csv`, with the headers below |
| `/api/reports/{cost-burn,throughput,executive-summary}` and their exports | no total is computed: `aggregate.condition` is `truncated_source` in JSON, and an export answers `409` |
| `/api/cost/report` | runs that ended before the `days` window are not read: `finished_at` in the manifest is before it, and `model-calls.jsonl` was not written later. A run without `finished_at` is read. If the rest is still over the limit, `totals` is `null`, `by_model` is empty and `aggregate.condition` is `truncated_source`. A `run_id` query reads that run only |

Rebuild the index (`POST /api/admin/reindex-runs`) to list and count every run.

*(Works today.)* A run whose `model-calls.jsonl` is present but is a link, is not a regular
file or cannot be read is left out of `/api/cost/report`'s capsule total. `totals` and
`aggregate.notes` then carry `unreadable_runs` (the number of runs left out),
`notes.cost_is_lower_bound` and `totals.tokens_are_lower_bound` are `true`, and the server log
names the runs. When no other call in the window has a cost, `cost_usd` is `null` and
`aggregate.condition` is `absent_contributor`. The ClickHouse branch reports the same from the
runs the `nova serve` ingest could not read (`nova.cost_unread_runs`), and adds
`notes.unreadable_runs_checked: false` when it cannot count them. A run that was ingested
before its file became unreadable is counted too.

*(Works today.)* A model call that names no model is in the calls and token counts of
`/api/cost/report`, in a `by_model` row named `(unknown)`. Unless it has a recorded USD
`nova.cost`, it is unpriced and `(unknown)` is listed in `unpriced_models`, so its `0.0` in
`cost_usd` does not read as a measured cost. A price catalog cannot price it.

*(Experimental.)* When the DuckDB evidence store answers `/api/cost/report`, the report is that of
the tenant in `NOVA_COLLECTOR_TENANT`, else `default`. `aggregate.notes.unknown_tenant_calls` is the number of model calls in the
window whose tenant is not known, and, when `NOVA_COLLECTOR_TENANT` names another tenant,
`default_tenant_calls` is the number stored under `default` (up to v0.122.0 every event without a
tenant was). They can belong to another tenant, so they are added to none of the totals. When they
are the only calls in the window, `cost_usd` is `null` and `aggregate.condition` is
`absent_contributor`. When the total comes from the capsules instead, those can be the same calls.
`/api/cost/report` does not use the runs index: choose a shorter window or one run, or use the
ClickHouse store.

### Long runs: paging and the comparison limits

**Paging** *(works today)*. `GET /api/runs/{run_id}` and `GET /api/diff` accept `limit` (1 to
10000) and `offset` (0 or more). Without them the response is unchanged.

- On a run, the record lists (`trace`, `model_calls`, `transport_model_calls`, `tool_calls`,
  `lineage`, `assets`) are sliced; everything else is sent in full.
- On a diff, `report.model_call_pairs`, `report.tool_call_pairs` and the `pairs` of
  `sections.model_calls` and `sections.tool_calls` are sliced. Every count and verdict is still
  that of the whole comparison, as is `report.first_divergence`.
- A paged response adds `"page": {"offset": …, "limit": …, "totals": {"<list>": <count>}}`.

On a diff, paging only changes what is sent. On a run it also changes what is read and what the
limits below count.

**Approximate alignment** *(works today)*. When the two runs are too long to align exactly,
`GET /api/diff` answers 200 with `approximate_alignment`, a list of the affected streams
(`model_calls`, `tool_calls`), beside `summary`, and `report.first_divergence` carries
`"approximate_alignment": true`. Which calls are paired, and the counts, may then differ from an exact
alignment. Every response also carries `complete`, a boolean: `has_changes: false` only means that no change
was found, and `complete` says whether that is conclusive. It is `false` exactly when
`nova diff --assert-no-regressions` would exit 2 because the comparison establishes no verdict. The top-level key is absent when the alignment is exact; the legacy
`report.approximate_alignment` is then an empty list. See
[`nova diff`](cli-reference.md#nova-diff-capsule-a-capsule-b).

**What was not compared** *(works today)*. `GET /api/diff` adds these keys only when they apply:
`records_not_captured` (per side `a` and `b`, the model and tool calls that `capture-health.json` says were
not recorded), `request_settings_not_compared` (settings one side did not record in comparable form) and
`request_settings_other_key` (digests made under different content-digest keys). The last two are notes: they
do not change `complete`.

**Seal and capture flags** *(works today)*. When either run's capsule fails its seal check, or
records `capture_incomplete` or `capture_tampered`, `GET /api/diff` still answers 200 and adds
`trust` (`a` and `b`, each with `seal_check`, `seal_reason`, `capture_incomplete` and
`capture_tampered`) and `trust_warnings`, one line per problem naming the run. Both keys are absent
otherwise, which does not mean a run is sealed. The dashboard does not show them yet.

**Comparison limits** *(works today)*. A shared server answers `GET /api/diff` with **413** when
the two runs exceed any of these limits:

| Limit | Counts | Default on a shared server | Default on a local server | Set with |
|---|---|---|---|---|
| Records | non-blank lines of `model-calls.jsonl` and `tool-calls.jsonl`, both runs | 100,000 | none | `nova serve --max-diff-calls`, `NOVA_SERVE_MAX_DIFF_CALLS` |
| Bytes | bytes of those files, both runs | 60,000,000 | none | `nova serve --max-diff-bytes`, `NOVA_SERVE_MAX_DIFF_BYTES` |
| Values | what is parsed: those files, `capsule.yaml` and `env.lock`, both runs | 2,400,000 | none | `nova serve --max-diff-values`, `NOVA_SERVE_MAX_DIFF_VALUES` |
| Depth | levels of nesting in any of those files | 100 | none | `nova serve --max-diff-depth`, `NOVA_SERVE_MAX_DIFF_DEPTH` |
| Manifest bytes | each `capsule.yaml` and `env.lock` | 4,000,000 | none | `nova serve --max-diff-manifest-bytes`, `NOVA_SERVE_MAX_DIFF_MANIFEST_BYTES` |

**How values are counted.** They are counted in the text, before it is parsed. In the `.jsonl` files
each `{` and `[` outside a string counts two and each `,` and `:` one. In `capsule.yaml` and
`env.lock` each value counts eight.

**Run detail** *(works today)*. `GET /api/runs/{run_id}` holds one run to the same limits, with the
same defaults and settings, and answers **413**:

| Limit | Counts, for one run |
|---|---|
| Records | non-blank lines of `model-calls.jsonl` and `tool-calls.jsonl` |
| Bytes | bytes of `trace.jsonl`, `model-calls.jsonl`, `tool-calls.jsonl`, `lineage.jsonl` and `assets.jsonl` |
| Values | those files and `capsule.yaml` |
| Depth | levels of nesting in any of them |
| Manifest bytes | `capsule.yaml` |

With `limit` or `offset` the files are read a line at a time, so a run above these limits can be
read in pages. The page is what is kept, with a fixed-size summary of each model call, which is
needed to tell model calls from transport records. Then **bytes** and **values** count the records of
the page (and each single record on its own), and **records** counts the run's model-call records.
A refusal says whether to ask for pages or for a smaller page.

A paged read takes record files of at most ten times the byte limit (600,000,000 bytes by default on
a shared server). A larger run is refused with 413 and is read with `nova diff`. A page is never cut
short to fit a limit: the request is refused. A paged read of a run that is still being captured
shows the model calls there were when the read began. One whose model-call file is rewritten or
replaced while it is read is answered **409**; ask again. A server reads one bounded or paged run
detail at a time, and other such requests wait.

**Routes that load a whole run** *(works today)*. These hold the run to the run-detail limits above,
with the same defaults and settings, before they load it:

- `GET /api/runs/{run_id}/diagnose`, `POST /api/runs/{run_id}/replay/{forensic,dry-run,semantic,exact}`
- `POST /api/runs/{run_id}/validate`, `POST /api/runs/{run_id}/export-system-card`
- `GET /api/assure/{run_id}`, `GET /api/evidence/completeness/{run_id}`, `POST /api/evidence/{run_id}`
- `POST /api/lineage/export-prov`, `POST /api/compliance/export/{aibom,rocrate,c2pa}`,
  `POST /api/aibom/generate`
- `GET /api/runs/{run_id}/forensics-timeline`

A run over a limit is answered **413**, naming the limit. These routes take no pages: raise the limit,
or use the `nova` command line, which has none. With `"all": true`, `POST /api/aibom/generate` counts
such a run as failed and goes on. The check reads the files as they stand, so records that a running
capture appends afterwards are not counted. It does not bound the size of `outputs/` or `inputs/`,
and other routes are not covered by it. `POST /api/compliance/export/rocrate` is the exception: it
packs every file of the run, `outputs/` and `inputs/` included, and answers **413** when they are
over the byte limit, because the crate is built and sent from memory.

**A redaction proof and model calls** *(works today)*. On a shared server, or a local one with any
`--max-diff-*` limit set, a `redaction-proof.json` over the byte or value limit is answered **413**
(422 when it is nested too deeply) by the routes that parse it: `GET /api/runs/{run_id}/redaction-proof`,
`/scan-secrets`, `/redaction-xray` and `/trust-radar`, `POST /api/runs/{run_id}/validate`,
`GET /api/assure/{run_id}`, `POST /api/evidence/{run_id}` and `POST /api/compliance/export/rocrate`.
`POST /api/runs/{run_id}/verify` reports that proof as unusable. `GET /api/cost/report` and
`POST /api/topology/seed` hold each run's `model-calls.jsonl` to the record limits: when it reads the
capsule files, the cost report then computes no total and says which limit, and the seed leaves out
that run's model calls and names it in `errors`.

**Compliance reports, energy, ledger and safety case** *(works today)*. On a shared server, or a
local one with any `--max-diff-*` limit set, each capsule file these routes load whole is held to the
limits on its own, before it is loaded: `capsule.yaml` to the manifest limit, a `.jsonl` file to the
record, byte, value and depth limits, any other file to the byte, value and depth limits. A file over
one is answered **413**, naming the file and the limit, and no report is built from part of it:

- `GET /api/runs/{run_id}/energy` (`energy-receipts.jsonl`), `/ledger` (the `.jsonl` streams and
  `.ledger/`) and `/safety-case` (`capsule.yaml` and the evidence files it reads)
- `GET /api/compliance/annex-iv` (also `scores.jsonl`, `human_approvals.jsonl` and the
  tool-permission event files), `GET /api/compliance/nis2`, `GET /api/governance/classify`
- `POST /api/compliance/export/{ropa,nist-rmf,hipaa-proof}`
- `POST /api/compliance/examiner/{bagit,pccp}`; `pccp` holds the baseline run too. `iso42001` reads
  every run's `capsule.yaml` and leaves out one over the manifest limit, named in `omitted_capsules`;
  it keeps the run id and asset name of each run in the period, and answers 413 when those are over
  the byte limit together
- `GET /api/runs/suggest-register` (`capsule.yaml`, `model-calls.jsonl` and `tool-calls.jsonl` of each
  recent run; the answer names the run), `POST /api/evidence/{run_id}/bind`
- `POST /api/runs/{run_id}/redact` (`capsule.yaml`, the `.jsonl` record streams it scans and the
  earlier `redaction-proof.json`). Any other file is scanned at most 64 MiB at a time
- `POST /api/runs/{run_id}/scores` (the top-level `.jsonl`, `.json`, `.yaml` and `.lock` files, and
  the stored scores of a sealed capsule)
- `POST /api/runs/{run_id}/validate-distributed` (the parent's `capsule.json`)
- `POST /api/kg/ingest` (`capsule.yaml` and the event files). `POST /api/kg/ingest-all` counts a run
  over a limit in `failed` and ingests the others

Two routes answer and say what they left out: `POST /api/topology/seed` names in `errors` a run whose
`capsule.yaml` is over the manifest limit (its status is then unknown), and
`POST /api/runs/{run_id}/replay/dry-run` gives `dry_run_report_omitted` in place of a report text over
the byte limit, or of one that is not UTF-8. The `nova` command line has no such limit.

**Lineage graph routes** *(works today)*. `GET /api/lineage/provenance/{ref}` and `/blast-radius/{ref}`
return at most 10,000 nodes: over that `nodes_truncated` and `truncated` are true (`truncated` alone
means the depth limit). `/api/lineage/replay-chain/{run_id}` and `GET /api/admin/roles` return at most
10,000 rows and say so in `truncated`.

**Query and filter routes** *(works today)*. `POST /api/query`, `GET /api/dashboard-widgets/{id}/data`,
`GET /api/filter/runs` and `GET /api/filter/suggest` read the runs through an index file
(`$NOVAFABRIC_HOME/query-index.db`), one run at a time. On a shared server, or a local one with any
`--max-diff-*` limit set, one request reads at most 10,000 runs and 200,000 model calls and scores,
and adds at most 2,000 new or changed runs, or the byte limit, to the index:

- a query or widget over the runs or rows limit is answered **422** with the limit and how to narrow
  the query in `detail`, and no total over part of the runs. Set a later `since`, or use `nova query`,
  which has no limit;
- while the index is still being filled, a query or widget is answered **503** with `Retry-After`
  (1 to 15 seconds) and `indexing: {"done": N, "total": M}` beside `detail`. The first such answer
  starts one background job that indexes the rest, so a client only has to ask again; the dashboard does
  so up to 24 times and shows "Indexing N of M runs, retrying…". A 503 *without* `Retry-After` means
  that the index could not be saved: check the disk and the permissions of the NovaFabric home;
- a query or widget whose rows are cut has `truncated: true` and the reasons in `truncated_reasons`;
- `runs` and `suggest` answer from the newest runs, with `truncated: true` and the reason in
  `incomplete_reasons` (`suggest` sends that field only then);
- a run with a capsule file over a read limit is left out and named in `unusable_capsules`. With a
  time window, so is a run whose manifest is not valid, whatever date it states.

**Other lists with a row limit** *(works today)*, on every server. `/api/reports/eval-regression`,
`/policy-audit` and `/seal-verification` list the newest 500 rows, and `/evidence-inventory` opens the
newest 10,000 bundles: when that leaves any out, the JSON has `truncated: true` and the reason in
`notes`, the export shows the note and the CSV is named `…-partial.csv`. `/alert-digest` (1,000 rows from the
last 8 MiB of each log) and `/dashboard-audit` (5,000 entries from the last 8 MiB) say it the same way.
The run-history HTML and PDF export lists the newest 10,000 matching runs, with a note when there are
more. `/api/reports/run-history` in JSON has a `next_cursor` for the rest; without the runs index there
is no next page, so it has `truncated: true` and a note when `limit` left runs out.
The answer that carries a cut CSV also has the headers `X-Nova-Report-Truncated: true` and
`X-Nova-Report-Rows: <number of rows in the file>`. The file holds the column line and rows only, so
every CSV reader can open it. A complete CSV has neither header.
`GET /api/views` and `GET /api/dashboards` list the first 500 files of a kind, with `truncated`, and
`GET /api/holds` answers **413** when the hold ledgers are over 16 MiB together. All limits are in one
table in the [server admin guide](ops/server-admin-guide.md#6b-limits-of-one-answer).
`GET /api/compliance/subject-proof`, `/api/policy/list`, `/api/kg/agents/{agent_id}/edges` and
`/v1/kg/query` return at most 10,000 rows per list and send `truncated: true` only when one is cut.
`GET /api/seal/{capsule_id}/proposals`, `/topology/{clusters,cluster-edges,cluster-list}` and
`/api/reports/release-comparison` answer **413** over 10,000 rows, as they cannot mark a cut answer.
`/api/reports/capsule-compare` answers **413** for a `capsule.yaml` over `NOVA_INDEX_MAX_MANIFEST_KB`.

**Lineage routes** *(works today)*. `POST /api/kg/{detect,attack-path,blast-radius}` and
`GET /api/lineage/{run_id}/emit-openlineage` load one run's `lineage.jsonl` whole. On a shared
server, or a local one with any `--max-diff-*` limit set, a file over the record-file limits is
answered **413** and no graph or event is built from part of it. `emit-openlineage` also holds
`capsule.yaml` to the manifest limit. The `nova` command line has no such limit.

**Audit routes** *(works today)*. `GET /api/compliance/audit/coverage` and
`POST /api/compliance/audit/{report,bundle}` read each record stream a line at a time. On a shared
server, or a local one with any `--max-diff-*` limit set, one record (or a
`redaction_manifest.json`) over the byte limit is answered **413**, naming the file. The bundle is
built and sent from memory, so it is also answered **413** when the run files it would carry are
over the byte limit together. `nova audit` has neither limit. The limit also covers
`scores.jsonl` records and `eval-results/*.json` files, and
`POST /api/evidence/{run_id}/bind` holds the records it reads to the same limit and answers 413
the same way. The answers of the
`/api/compliance/audit/*` routes carry `status_meaning`: `covered` means a supporting record
exists, not that the obligation is met
([rules](cli-reference.md#what-covered-means)).

**EU AI Act export** *(works today)*. `POST /api/compliance/euaiact/export` reads each run's record
files a piece or a line at a time, so large files are examined completely. A server with read limits
(see above) passes over a line of `model-calls.jsonl`, `tool-calls.jsonl` or `human_approvals.jsonl`, or an
`evidence.json`, that is over them: the run's record then carries `not_examined`, naming the file and
the limit, and its `logging_event_type` or `unverified_event_types` may lack an event type. A run whose `capsule.yaml` is over the manifest limit is
listed with `manifest_error` and is neither filtered by date nor seal-checked. A value of
`capsule.yaml` that JSON cannot write (bytes, an unpaired surrogate, a number of thousands of
digits) is replaced in the record, and its `manifest_error` names the field. When any record is
incomplete for one of these reasons the answer carries `incomplete_records`, their number. `nova euaiact
export` has no such limit. Directories with no `capsule.yaml` get no record: the answer counts and
names them (at most 20 names) in `skipped_directories`, with `damaged: {count, names}` for those
that may be damaged capsules. `human_review_event` comes only from a recorded approval; a tool name
or a sender's statement is listed in `unverified_event_types`
([rules](cli-reference.md#nova-euaiact-export)).

**Evidence bundles** *(works today)*. A bundle is verified by hashing its capsule copy a piece at a
time, so the size of the run's `outputs/` does not add to the server's memory. The redaction proof in
the copy is parsed whole, and `capsule.yaml` and `.seal/manifest.dsse` are loaded whole: over the
limits above (for `capsule.yaml` the manifest limit, for the envelope the byte limit),
`POST /api/evidence/{bundle_id}/verify` answers **413**, and `GET /api/evidence`, `/api/evidence/{bundle_id}` and the evidence inventory report show
the bundle as not verified. The list and detail verdicts use the server's own limits, not those a
proxied request gets. `nova verify` has no such limit.

**Routes that look through every run** *(works today)*. `GET /api/runs/{run_id}/children` and
`/run-lineage` read the `lineage.jsonl` of each run a line at a time. A line that is not a JSON object
is left out and counted in `skipped_lines`. A shared server (or a local one with any `--max-diff-*`
limit set) also leaves out and counts a line over 1,000,000 bytes, so `edges`, `children` and
`child_count` can be incomplete when `skipped_lines` is above 0, and it answers **413** when the
matching lines of one answer are over 8,000,000 bytes. Neither number has a setting;
`nova run lineage <run_id> --spool-dir <capsule_dir>` has no such limit. The manifests of child runs
are not covered by these two limits.

The manifest, value and depth limits also apply, on every route, when a run is looked up by the
`run_id` in its manifest and not by its directory name: a manifest over one of them is not read for
that lookup, so such a run is found by its directory name only.

A server is **local** when it binds `127.0.0.1`, `localhost` or `::1`, OIDC is not configured and
no host is listed: like `nova diff`, it then has only the limits you set, and each applies on its own. It is
**shared** when any of these holds, and then every limit is on:

- it binds any other address (`--host … --insecure`, which the container images use);
- `NOVA_OIDC_ISSUER` or `NOVA_OIDC_CLIENT_ID` is set;
- a host is listed ([`--allowed-host`](cli-reference.md#allowed-hosts) or
  `NOVAFABRIC_SERVE_ALLOWED_HOSTS`, **experimental**);
- the request carries a header a reverse proxy adds (`Forwarded`, `X-Forwarded-*`, `X-Real-IP` or
  `Via`), decided request by request.

The token plays no part: `nova serve` requires one either way. A reverse proxy on the same host
that adds none of those headers (nginx `proxy_pass` with its defaults) is **not detected**. If the
proxy runs on the same host, does not add a forwarding header and no host is listed, set the diff
caps explicitly
(the options or variables in the table), because the server then treats requests as local. An SSH tunnel to a loopback server counts as local.

The message names the limit that was exceeded, its value and the `nova diff` command. When one side is
a replay, the command names it by its path, which `nova diff` needs; only `admin` is shown the path, and
any other scope is told where to find it on the server. **`nova diff`
is not held to these limits** (only to the [per-stream record limit](cli-reference.md#environment-variables)). A pair over the record or byte limit is refused before it is loaded, and the same
limits hold on what is read afterwards, so a run that is still being written cannot grow past them. On a shared server,
comparing long agent runs therefore needs **the byte, record and value limits raised as the runs
need, with server memory sized from the
[measurements](ops/dashboard-scale.md#diff-of-two-long-runs-measured-not-a-latency-gate)**: about
10 MB of memory per MB of record files above the idle server is what the largest runs measured
took. For example, 100,000 model and 100,000 tool calls per run with very small records (400,000
records, about 8,800,000 values) needs
`--max-diff-calls 400000 --max-diff-bytes 80000000 --max-diff-values 9000000` and about 0.8 GB for
that one request.

**The value limit is the trade-off for records with more structure.** Values count structure, not
text: 100,000 very small records (a model call and a tool call of about 22 values each) use about
2,200,000 of the 2,400,000 default values. Runs whose records hold more fields or nested arguments
reach the value limit before the record limit and get 413; raise `--max-diff-values` with the
others, and size memory for it.

**Comparisons at once** *(works today)*. A shared server answers at most **2** `GET /api/diff`
requests at a time. A further one is answered **503** with `Retry-After: 5`, before either run is
read; it is not queued, so send it again. A request counts while its comparison is being built;
sending the response does not count. A local server has no default limit (local or shared is decided as above),
and `nova diff` has none. Set it with `nova serve --max-diff-concurrency` or
`NOVA_SERVE_MAX_DIFF_CONCURRENCY`, honoured on both. The memory figures above are measured for one
comparison. Two at once peaked at 811 MB on the worst text measured; a response still
being sent also holds memory until it is sent. The dashboard's comparison of several
runs sends one request at a time and, on this 503, asks again after the time `Retry-After` names.

Inside the defaults, one comparison stayed under 512 MB at every record size and text measured.
**The limits do not keep every request under 512 MB:** on ordinary large runs inside them, other
requests can need about 900 MB each. Size a shared server from the
[measurements](ops/dashboard-scale.md#diff-of-two-long-runs-measured-not-a-latency-gate).

### Content search on `GET /api/runs/search` — `scope` parameter (experimental, ADR-0204)

`GET /api/runs/search` accepts an additive `scope=meta|content|all` query
parameter (default `meta`):

- `scope=meta` (or omitted) — the existing behavior, unchanged: `q` matches
  `run_id` and command metadata only.
- `scope=content` — **experimental**: full-text search (SQLite FTS5) over the
  capsule text indexed at ingest (ADR-0204). The text is indexed as stored: NovaFabric
  capture redacts it before it is written, and indexing does not scan it again, also for a
  capsule that was uploaded or copied in. Requires a non-empty
  `q` (else `400`). Each item carries a `matches` array of
  `{stream, ref, line_no, snippet}` plus `matches_truncated` (max 8 matches
  per run); the response adds `snippet_markers` (`["«", "»"]`). Results are
  relevance-ranked (bm25); `next_cursor` is always `null` for content scopes
  in v0. User query input is quoted before it reaches the MATCH grammar —
  FTS5 operators (`OR`, `NEAR`, `-`, `:`) match literally.
- `scope=all` — **experimental**: content hits first (with `matches`), then
  metadata hits in the existing newest-first order, deduplicated by `run_id`.

Both content scopes also return `incomplete` and
`partly_indexed: {"total", "run_ids"}` (at most 20 ids). `incomplete` is `true`
when a run within the `since`, `until` and `status` filters is only partly in the
index, over a [limit on one run](user-guide.md#environment-variables), with a
record cut at the document limit or with one that could not be read, or when a
capsule could not be indexed at all (when its `capsule.yaml` could not be read,
its date and status are unknown, so no filter leaves it out): an empty
`items` then does not mean the text is absent. A run whose `capsule.yaml` is over
the byte limit has `status: "unreadable"` in the run lists and is reported under
any filter.

Both content scopes return `truncated`: `true` when more runs matched than
`limit`. They have no cursor, so raise `limit` (max 200) or narrow the search.

A content search has 10 seconds in the database *(experimental)*. Over that it is stopped
and answered `504` with `detail` `content search did not finish within 10 seconds; narrow
the search`, never with the matches found so far. The console read `search` stops its query
the same way, at its own 10-second limit. `nova search` has no time limit.

In every scope `q` is a literal, case-insensitive substring of the run id or of
the command (`%` and `_` match themselves). `total` and `total_approx` count
everything the filters match, on every page.

If the host SQLite lacks FTS5, content scopes return a `501` error envelope
(`{"error": {"code": "fts5_unavailable", …}}`); `scope=meta` is unaffected.
Postgres (`nova server`) parity is **planned** — no target version.

### `GET /api/runs/{run_id}/forensics-timeline` (ADR-0155 D1)

Reconstructs a deterministic forensics timeline from a run's own sealed
capsule via the pure `forensics/timeline.py::merge_timeline` core — the same
merge `nova forensics timeline` uses. **Honest scope:** it only reconstructs
what the capsule already carries (run start/finish, model-call and
tool-call events with a usable timestamp); a documented follow-on "incident →
session → lineage collector" does not exist yet, so lineage coverage is
always reported as a gap, never fabricated. A `capsule.yaml` timestamp may be
quoted or unquoted; one with no timezone offset is a gap (works today). Each source is capped
(`MAX_EVENTS_PER_SOURCE`); anything beyond the cap is a gap, not a silent drop.

## Assets & registry  (19)

An asset name may hold `/`. In a path, percent-encode the whole name (`org/search` is
`/api/assets/org%2Fsearch/1.0.0`), as `encodeURIComponent` does (works today). Behind a proxy,
`%2F` must reach the server unchanged or decoded, not rejected. A trailing `/` on a
`{name}/{version}` path is served directly, without a redirect.

| Method | Path | Summary |
|---|---|---|
| `GET` | `/api/assets` | One page of assets without specs; each carries `eval_results_total`, its number of recorded eval results. |
| `POST` | `/api/assets` | register asset endpoint |
| `POST` | `/api/assets/register-from-yaml` | Register an asset from a YAML spec string (used by suggest-register panel). |
| `GET` | `/api/assets/{asset_id}` | Asset detail with its recent eval history (bounded: `eval_limit` default 50, max 500; adds `eval_results_total`/`eval_results_truncated`). |
| `GET` | `/api/assets/{asset_id}/approvals` | Return approval records for an asset (by UUID): the 500 newest, oldest first; adds `approvals_total`/`approvals_truncated` (works today). |
| `POST` | `/api/assets/{asset_id}/approve` | Record an approval sign-off. **400** for a `note` over 4,000 characters. A refused call (**400** for the note, **404**, **409**) is written to the dashboard audit log too, with `result: error`. |
| `POST` | `/api/assets/{asset_id}/eval` | Eval by UUID — resolves name+version from the registry then delegates. |
| `GET` | `/api/assets/{asset_id}/eval-history` | eval history endpoint |
| `POST` | `/api/assets/{asset_id}/promote` | Promote by UUID — resolves name+version from the registry then delegates (same ADR-0312 gate). |
| `GET` | `/api/assets/{name}/diff` | Field diff of two registered specs (`from_version`, `to_version`). `true` and `1` differ; an added or removed empty object is listed (works today). `latest` means the newest registration; when the `latest` label names another version, or either is archived, `latest_notes` says so. |
| `POST` | `/api/assets/{name}/rollback` | Roll back to the most recent version the registry's status history shows was in production (ADR-0312 D1); never to a version without production history, nor to one an earlier rollback withdrew or an operator archived while it was in production. 409 when there is none, or when the history does not say whether the version was withdrawn; `versions` in that answer then lists the versions that can be named, each with `archived_by_operator` (`null`: the history does not say). `to_version` in the body names one, with the rules of `nova rollback --to` (experimental); a field the route does not know, such as `toVersion`, is refused with 422; 404 when it is not registered, 403 when it was never in production and has no `promote_direct` allow. Only one asset type is changed: the type of `to_version`, else the only type with a version of the name in production; with more than one, 409 asks for `asset_type` in the body (experimental, as `nova rollback --type`). |
| `DELETE` | `/api/assets/{name}/{version}` | Hard-delete an asset from the registry (nova unregister). A refused or failed call is written to the dashboard audit log too, with `result: error`. |
| `GET` | `/api/assets/{name}/{version}` | One asset with its newest eval results (bounded: `eval_limit` default and max 500; adds `eval_results_total`/`eval_results_truncated`). `latest` means the newest registration; when the `latest` label names another version, or either is archived, `latest_note` says so (works today). |
| `POST` | `/api/assets/{name}/{version}/eval` | eval asset endpoint |
| `POST` | `/api/assets/{name}/{version}/promote` | Single-actor promotion, gated exactly like `nova promote direct` (ADR-0312): `production` needs an explicit `promote_direct` policy allow (403 otherwise); `force` does not bypass it. |
| `GET` | `/api/diff` | diff two runs, or a run and one of its replays by `replay_id` (a mocked or intervention replay in `$NOVAFABRIC_HOME/replays` whose run is in this store; `GET /api/runs/{run_id}` reads such a replay too, no other route does); returns `summary` (changed/added/removed), `sections` (the `nova diff --output-format json` sections) and `has_changes` (the `--assert-no-regressions` property) beside the legacy `report`. Opt-in `limit`/`offset`; 413 above a comparison limit, 503 with `Retry-After` when the limit on comparisons at once is reached ([long runs](#long-runs-paging-and-the-comparison-limits)) |
| `POST` | `/api/eval/compare` | Compare two EvalResult JSON objects for regression — mirrors `nova eval compare`. |
| `POST` | `/api/eval/run` | Run a standard eval suite against a capsule — nova eval run. |
| `GET` | `/api/eval/suites` | List registered eval suite adapters — nova eval list. |

## Lineage  (8)

| Method | Path | Summary |
|---|---|---|
| `GET` | `/api/lineage/blast-radius/{ref:path}` | Nodes that depend on a ref. A bare `name@version` means the local asset. `known` is `false` when the ref is not in the graph, so an empty `descendants` list is not mistaken for "nothing depends on it". |
| `GET` | `/api/lineage/edges` | Return lineage edges (newest-first). Powers the dashboard's full-DAG view. Keyset `cursor`/`next_cursor` over `(created_at, edge_id)`, plus true `total` and `truncated` (ADR-0199 B2). |
| `POST` | `/api/lineage/export-prov` | Export W3C PROV-JSON lineage document for a capsule. `skipped_lines` counts the lines of `lineage.jsonl` that could not be read and are not in the document. |
| `POST` | `/api/lineage/import` | Import capsule lineage events into the store — mirrors `nova lineage import`. A capsule is indexed under the `run_id` of its `capsule.yaml`. One whose lineage cannot be imported gives `"ok": false` and is named, by its folder, in `invalid_runs`; the others are still imported. So does a folder that holds capsule records or a seal and no `capsule.yaml`, named in `folders_without_capsule_yaml` (a distributed capsule, with `capsule.json`, no seal and no capture streams, is not one), and one that cannot be read, named in `folders_unreadable`. A capture that still runs is named in `folders_with_running_capture` and does not make `ok` false. A byte of a folder name that is not UTF-8 is spelled, as `\xff`. |
| `GET` | `/api/lineage/provenance/{ref:path}` | What a ref was derived from. Bare refs and `known` as for blast radius. |
| `GET` | `/api/lineage/replay-chain/{run_id}` | The runs a run was replayed from. `known` is `false` when the run is not in the graph. |
| `GET` | `/api/lineage/time-travel/{ref:path}` | Lineage edges near a node as of `at`. A bare `name@version` means the local asset. `known` is `false` when the ref is not in the graph, so an empty `ancestors` list is not mistaken for "no edges". |
| `GET` | `/api/lineage/{run_id}/emit-openlineage` | Return OpenLineage events for a capsule as JSON (nova lineage emit-openlineage). A capsule that cannot be exported answers `ok: false` with the reason in `error`. `skipped_lines` counts the lines of `lineage.jsonl` that could not be read and are not in the events. |

## Evidence & audit  (9)

| Method | Path | Summary |
|---|---|---|
| `GET` | `/api/audit` | list audit; one page reads at most 8 MiB of the log, so with a rare `action` it can be short or empty while `next_cursor` goes on. An entry over that size is shown as a placeholder with `too_large: true`, `offset` and `size`. New records keep the first 10,000 characters of each request text and say when one is cut |
| `GET` | `/api/evidence` | List Evidence Bundles (`*.zip` in the evidence directory), newest first. Only regular files are listed: a symlink or other special file named `*.zip` is skipped and not counted in `total`. `verified` is the verdict of the same verifier as `POST …/verify` under the operator trust list, cached per archive SHA-256 (a file-identity key reused a stale verdict on filesystems with 1 s timestamps; review r8); `run_ids` are the runs its verified run statements sign, `run_id` the signed run when exactly one verifies (else the bundle id), `signer_trust` as in `…/verify`, `members_signed` as in `…/verify`. `timestamp` comes from the bytes that were verified. `manifest.json` is read with a 64 MiB bound. Before 2026-10-23 `verified` compared a bare hash with the prefixed `manifest_hash` and was always false, and `run_id` was the unsigned manifest label. |
| `GET` | `/api/evidence/completeness/{run_id}` | Compute the completeness assertion for a capsule. |
| `GET` | `/api/evidence/{bundle_id}` | Bundle detail: manifest, decoded run statement, member list — the bundle's own content, shown as data — plus `verified`, `run_ids`, `run_id`, `signer_trust`, `members_signed` and `unsigned_members` from the shared verifier (as in the list). The archive is copied once into a private snapshot and the verdict and everything shown come from that copy, so a bundle rewritten in place during the request never shows forged content beside `verified: true` (review r8). `signing_key_fingerprint` is the `sha256:` fingerprint (SHA-256 of the SubjectPublicKeyInfo DER, as in `…/verify`'s `signer_fingerprints`) of the key whose signatures verified, `null` when none did or several keys signed; `signer_fingerprints` lists them. Before review r8 it hashed a `signatures/run.intoto.json.cert` member no bundle has, so it was always `null`. `run_id` is never the manifest's unsigned label. Below `admin`, files hidden by their name (`.seal/` aside) are left out of `files`, `manifest.artifacts`, `dsse_statement.predicate.not_covered_by_seal` and `unsigned_members`, so no name, size or digest of theirs is shown; `withheld_files` (present only then) counts them, and `dsse_envelope` is `{}` when its signed payload names one. The shown `manifest` then no longer matches its `manifest_hash`; `verified` is still the verdict on the whole bundle. When the run statement cannot be read, it and the envelope are both `{}`. *(Experimental.)* The ZIP is opened without following a link; a symlink, FIFO or other non-regular file returns 422, a missing bundle 404, a `manifest.json` over 64 MiB (or a run envelope over 16 MiB, or an archive over 1 GiB) 413. A run envelope that is not a JSON object gives `verified: false` with an empty `dsse_envelope`; a damaged archive member returns 422. |
| `GET` | `/api/evidence/{bundle_id}/download` | Stream the bundle ZIP (`Content-Length` set, `Cache-Control: private, no-store`). Authenticated by the token (`Authorization: Bearer`; `?token=` is refused since v0.111.0) **or** by `?ticket=` from `POST …/download-ticket`: a used, expired or evicted ticket returns 401, as does one whose minting issued token was revoked or whose minting browser session has ended; a ticket minted for another bundle returns 403 (and is spent). Below `admin`, a bundle holding hidden files (`.seal/` aside), a run statement naming one, or a recorded `finalization_error`, or one that cannot be looked into, returns 403 and no bytes ([why](#server-paths-in-responses)); the check is made again when a ticket is redeemed. Read from a descriptor opened without following a link; a symlink, FIFO or other non-regular file returns 422 and no bytes, a missing bundle 404. |
| `POST` | `/api/evidence/{bundle_id}/download-ticket` | Mint a single-use download ticket (`read` scope; send the token as `Authorization: Bearer`). Returns `ticket`, `bundle_id`, `expires_in` (60) and `download_url` (server-relative, ticket included). The ticket is random (`secrets.token_urlsafe(32)`), bound to this bundle, accepted once within 60 s, stored and looked up only by its SHA-256 digest in memory, and lost on restart. Each minting credential holds at most 16 tickets (a 17th drops that credential's own oldest ticket), with a global cap of 256 as the backstop. Revoking the issued token that minted a ticket voids it; the server token has no record and cannot be revoked. A missing bundle returns 404 and an unsafe id 400, as on the download route, and a bundle that route refuses below `admin` returns 403 with no ticket; the response is `Cache-Control: private, no-store`. A `ticket=` value is redacted from `nova serve`'s logs and from support bundles like a `token=` value. |
| `POST` | `/api/evidence/{bundle_id}/verify` | Verify an evidence bundle with the same verifier as `nova verify <bundle>.zip`: every artifact digest, no missing, extra or duplicate member, `manifest_hash`, every attestation's DSSE signature, and each signed subject recomputed from the bundle's own content, plus the RFC 3161 token and the local NovaSeal log. The verifying key ships inside the bundle, so `valid: true` proves consistency, not origin. `signer_trust` is `anchored` only when every signer is in the operator's trust list (`NOVAFABRIC_EVIDENCE_TRUSTED_KEYS`, default `$NOVAFABRIC_HOME/evidence-trusted-keys.pem`); `unanchored` means no trust list is configured; `untrusted` (with `valid: false`) means a signer is not in it. A key in the request is never used. `run_ids` lists every run a verified run statement signs and `run_id` is that run when exactly one verified, else `null`; a manifest `subject`, label or top-level `run_id` that no verified statement signs fails the bundle. A bundle holding a capsule whose capture stopped part way (`metadata.capture_incomplete`) is `valid: false`, and `errors` names each such capsule copy, though its files and signatures check out (since v0.124.0; v0.122.0 and earlier releases pass it). `members_signed` is true when the bundle's members statement (`attestations/bundle.intoto.json`) covers every member and the manifest's fields; then a rewritten, added or removed member fails `valid`. A bundle exported before that statement existed can be `valid` with `members_signed: false`, and `unsigned_members` names what no signature covers (always `README.md`, `schemas/` and `manifest.json`) — signed content only, never fully verified ([details](architecture/sealing-and-verification.md#every-member-is-signed-works-today-review-r8)). The local NovaSeal log is checked only for signed runs; if `novaseal.yaml` cannot be loaded, or a signed run's local capsule is refused (403) or its check raises, then `log_integrity_ok` and `valid` are `false` and `errors` names the exception type. With no NovaSeal configuration, or no local sealed capsule, `log_integrity_ok` stays `null`. A token or run envelope that cannot be read (a corrupt compressed stream, say) gives `timestamp_ok: false` and `valid: false`, never an error status. An unusable configured trust list returns 500, a link or non-ZIP 422, a bundle over 1 GiB uncompressed (or a `manifest.json` over 64 MiB) 413. |
| `POST` | `/api/evidence/{run_id}` | export evidence endpoint. Without `output_path` the bundle is `<run_id>.zip` in the evidence folder (`$NOVAFABRIC_EVIDENCE_DIR`, else `$NOVAFABRIC_HOME/evidence`), as for a cart export. A repeated export replaces that file, under a legal hold too. An `output_path` in the evidence folder must have that same file name, else 409 ([paths in requests](#paths-in-requests)); 409, and no bundle, when the capsule's `.seal/` fails verification or was [removed](architecture/sealing-and-verification.md#a-removed-seal) from a run the log records, or, with `"require_seal": true` in the body (off by default), when the capsule has no `.seal` |
| `POST` | `/api/evidence/{run_id}/bind` | Build criterion-evidence bindings for a capsule against a profile. |

## Compliance & governance  (27)

| Method | Path | Summary |
|---|---|---|
| `POST` | `/api/aibom/generate` | Generate CycloneDX AI-BOM(s) for one or all capsules — nova aibom generate. A sealed capsule takes no new file: 409, or counted as failed with `"all": true`. The same answer (experimental) when `force` would replace the `aibom.json` of a capsule under a legal hold or WORM lock; a missing one is added. `skipped_lines` counts the lines and records of `model-calls.jsonl`, `tool-calls.jsonl`, `assets.jsonl` and `lineage.jsonl` that could not be read and are not in the files written. `datasets_left_out` and `components_left_out` (experimental) count, over the files written, datasets and other components left out to keep each file within 16 MiB. |
| `GET` | `/api/aibom/status` | Show CRA SBOM compliance status — nova aibom status. One check runs at a time (**429** otherwise) and has 10 seconds (**504**; `nova aibom status` has no limit). |
| `GET` | `/api/compliance/annex-iv` | Build and return an EU AI Act Annex IV document as JSON-LD. |
| `POST` | `/api/compliance/audit/bundle` | Export a compliance evidence bundle as base64-encoded ZIP (nova audit bundle). |
| `GET` | `/api/compliance/audit/coverage` | Per-control coverage analysis for the local capsule store (nova audit coverage). |
| `GET` | `/api/compliance/audit/map` | List evidence checkers for a compliance profile. |
| `POST` | `/api/compliance/audit/report` | Run compliance audit against a capsule and return a coverage report. `gate_passed` is the exit decision of `nova audit map`: no control is `missing` and no finding blocks. It is also `true` when no control could be scored (`not_captured_controls` equals `total_controls`), where nothing was checked. |
| `POST` | `/api/compliance/audit/verify` | Validate the structure of an audit report JSON-LD (nova audit verify). Schema check only (`checked: "schema"`): `valid` means well-formed; the report is not signed, and `overall_score` and `claimed_evidence_seal_verified` are the report's own claims (`note`). |
| `POST` | `/api/compliance/erasure/request` | **Experimental — works today (ADR-0210).** (Makes PII unreadable only in capsules captured with `--pii-subject`, ADR-0314.) Execute a GDPR Art.17 erasure request through the real DEK destruction machinery (`DEKStore.erase_subject`, same code path as `nova pii erase`). Safe-mutations gated: body must carry `confirmed: true` (400 otherwise, nothing mutated). Persists the request PENDING in `$NOVAFABRIC_HOME/erasure.db`, executes synchronously, returns the terminal state (`COMPLETED`/`DEFERRED`/`FAILED`/`HELD`) with a receipt + `receipt_sha256`. `DEFERRED` follows the server's retention window, [counted from the newest capsule of the key](cli-reference.md#pii-erase-window); `receipt.reason` says why. Optional `unreadable_keys`: the key was destroyed, and so many others whose subject cannot be read stay; each may be a further key of this subject. Optional `key_text_may_remain: true` (also in the receipt and the audit entry): the key was destroyed while another program was reading `dek.db`, so its text can stay in the files of the store until every program that uses the home is stopped. When the subject has no key, and a stored request that may be theirs cannot be read, the request ends `FAILED` with `error_class: "StoredRecordError"` (422): neither already erased nor unknown to this store. A key that cannot be read gives the same answer, as `POST /api/compliance/pii/erase` does. When `dek.db` cannot first be rewritten without its free space (the file is in use, the disk is full), the key is kept and the request ends `FAILED` with `error_class: "KeyCopiesRemainError"` (500): send it again afterwards. When the legal holds cannot be locked, the key is kept and the request ends `FAILED` with `error_class: "HoldLockError"` (500). **Legal holds win (GDPR Art.17(3)(e)):** while any legal hold is active, or a [retention binding with `legal_hold: true`](cli-reference.md#binding-legal-hold) covers the subject or may, the DEK is kept and the request ends `HELD` → 409 `{error: "legal_hold_active", erased: false}` with an `ErasureHeldReceipt` naming the holds and held capsules. Gated on crypto-shredding's own prerequisite: when the DEK store cannot be loaded → 409 `{error: "crypto_shred_unavailable", reason}`. `NOVA_CAP003_ENABLED` (cap-003, the dual-object split) does **not** gate it; `cap003_enabled` is reported for information only. |
| `GET` | `/api/compliance/erasure/status` | **Experimental — works today (ADR-0210).** List persisted GDPR erasure requests from `erasure.db`, newest first (`?subject_id=` exact filter, `?limit=`, default 200). Rows are hash-only at top level (`subject_sha256`); receipts appear as stored, except that a credential below `admin` gets the server paths in their texts shortened and the data subject's id replaced by its hash prefix, here and in the row's `reason`, which is also masked for addresses and credentials (`receipt_sha256` is always that of the stored receipt). Empty queue returns `requests: []` honestly. A request whose row cannot be read is listed with `state: "UNKNOWN"`, `null` for what is not known, and never a stored text: it may be in any state. `?subject_id=` leaves it out only when the row shows that it is of another subject. `unreadable` counts these rows, also those beyond `limit`. (An erasure concerns only PII captured with `--pii-subject`.) Optional `not_erased` when a listed request is `COMPLETED` and a [store that is not cleared](cli-reference.md#nova-capsule-delete-capsule-id) is configured or present. |
| `POST` | `/api/compliance/euaiact/export` | Export EU AI Act Art.12 structured log records (ADR-0076). |
| `GET` | `/api/compliance/euaiact/status` | Return EU AI Act Art.12 compliance configuration (ADR-0076). |
| `POST` | `/api/compliance/examiner/{format}` | Export a capsule in examiner format (bagit / pccp / iso42001). A capsule whose `.seal` fails verification is refused for all three formats (for `pccp`, in the baseline or the proposed capsule; for `iso42001`, among the capsules inside the audit period): HTTP 409, `detail` = `examiner export failed:` plus a message that names the run id and `nova verify`, never a server path (the path goes to the server log), and no document. An unsealed capsule still exports, unsigned. An `iso42001` period with no capsule is HTTP 422 and no document. Any other export failure is HTTP 500. An `iso42001` response carries `omitted_capsules` (`{capsule_id, reason}` for every capsule that could not be placed in the audit period) when there is any, and `note` gives the count. |
| `POST` | `/api/compliance/export/aibom` | Export CycloneDX 1.7 AI-SBOM (ML-BOM) — nova export-aibom. `skipped_lines` counts the lines and records of `model-calls.jsonl`, `tool-calls.jsonl`, `assets.jsonl` and `lineage.jsonl` that could not be read and are not in the AI-SBOM. `datasets_left_out` and `components_left_out` (experimental) count datasets and other components left out to keep the file within 16 MiB. |
| `POST` | `/api/compliance/export/c2pa` | Export C2PA v2.3 manifest for a capsule (ADR-0074 / EU AI Act Art.50). |
| `POST` | `/api/compliance/export/hipaa-proof` | Export HIPAA Safe Harbor de-identification proof — nova export-hipaa-proof. |
| `GET` | `/api/compliance/export/kinds` | The registry catalog the dynamic panel renders (ADR-0200 §2). |
| `POST` | `/api/compliance/export/nist-rmf` | Export NIST AI RMF 1.0 quantitative risk report — nova export-nist-rmf. |
| `POST` | `/api/compliance/export/rocrate` | Export a capsule as W3C RO-Crate v1.1 ZIP (base64-encoded). |
| `POST` | `/api/compliance/export/ropa` | Export GDPR Art.30 Records of Processing Activities (RoPA) — nova export-ropa. A capsule whose `.seal` fails verification is refused: HTTP 409, `detail` = a message that names the run id and `nova verify`, never a server path (the path goes to the server log), and no document; an unsealed capsule still exports, unsigned. |
| `POST` | `/api/compliance/export/{kind}` | Run one registry exporter — the same builder its CLI command calls. |
| `GET` | `/api/compliance/nis2` | Build and return a NIS2 incident report as JSON. |
| `POST` | `/api/compliance/pii/erase` | Destroy a data subject's DEK — nova pii erase (**experimental**: makes PII unreadable only in capsules captured with `--pii-subject`, ADR-0314). While any legal hold is active, or a [retention binding with `legal_hold: true`](cli-reference.md#binding-legal-hold) covers the subject or may, the DEK is kept: 409 `{error: "legal_hold_active", erased: false, receipt}` (GDPR Art.17(3)(e)). Optional `retention_months` must be an integer in `0..1200` (`0` = no Art.17(3)(b) window, as `nova pii erase --retention-months 0`). The window is [counted from the newest capsule of the key](cli-reference.md#pii-erase-window); a deferred answer has `erased: false` and says why in `receipt.reason`. For `retention_months`, a negative, non-integer, boolean or string value is **422** and no key is touched. Without it the server's `NOVA_AI_ACT_RETENTION_MONTHS` applies, else 6; a value of that variable that is not a whole number from 0 to 1200 is **500** and nothing is erased. Optional `unreadable_keys` and `key_text_may_remain` as for `POST /api/compliance/erasure/request`. The answer names the window as `retention_window: {months, source}`, where `source` is `request`, `NOVA_AI_ACT_RETENTION_MONTHS` or `default`. When `dek.db` cannot first be rewritten without its free space (the file is in use, the disk is full), the key is kept and the answer is **500**; `detail` says that the key was kept, and the server log has the reason. Send the request again afterwards. A hold placed while the key is being destroyed [waits until it is gone](cli-reference.md#hold-and-running-delete) (experimental); when the holds cannot be locked, the key is kept and the answer is **503**; `detail` names the lock file, relative to the data folder, and what to change. The erasures of a server, by either route, run one at a time, and other requests are answered meanwhile. |
| `GET` | `/api/compliance/subject-proof` | Return GDPR Art. 17 redaction proof for a data subject. |
| `GET` | `/api/governance/classify` | Classify the AI system declared in a Run Capsule's `asset` block, as `nova classify from-capsule` does. Without `asset.domain` and `asset.description` the answer is a **422** that names them, never a tier; `nova capture` does not write that block. All three bundled vocabularies (EU AI Act, NIST AI RMF, OMB M-24-10) are applied on every call, whichever `vocabulary` is named. A `capsule.yaml` that is not a YAML mapping is a **400**. |
| `POST` | `/api/governance/classify-manual` | Classify a manually described AI system — nova classify run. |
| `GET` | `/api/governance/vocabularies` | List vocabulary versions — nova classify list-vocabularies. |

### Generic compliance-export registry (works today, ADR-0200 §2)

`GET /api/compliance/export/kinds` returns the export-kind catalog (id, label,
required/optional fields) that the dashboard's dynamic export panel renders;
`POST /api/compliance/export/{kind}` runs the matching CLI-only exporter's own
builder function given a JSON body instead of CLI flags, and every call is
audit-logged with its `cli_equivalent` (a failed one with the error type, not its text,
which can quote the body). Since v0.124.0 each value in a `cli_equivalent` line is quoted
for a shell; records written by v0.122.0 and earlier releases are not rewritten. A body key that is neither `run_id` nor
one of the kind's catalog fields is refused with `400`, naming the key (the
whistleblower kind passes extra keys to its builder, which refuses any
source-identifying one). This complements — and does not
replace — the bespoke literal routes above (`/api/compliance/export/aibom`,
`c2pa`, `hipaa-proof`, `nist-rmf`, `rocrate`, `ropa`), which stay in place;
the generic `{kind}` route is registered last so it never shadows them
(Starlette matches in registration order).

## Policy & approval  (8)

| Method | Path | Summary |
|---|---|---|
| `GET` | `/api/policy/capture-level` | Return the current capture level, each tier's designed field allowlist (`tiers` — **not enforced**, `allowlist_enforced: false`), and per tier `enforcement.<level>.{enforced, effect}`: whether selecting it changes capture today (only `forensic` and `air_gapped`). DB-CAP-1, cap-004, ADR-0066 Am.1. |
| `POST` | `/api/policy/capture-level` | Validate a capture-level value and return restart instructions (DB-CAP-1). |
| `POST` | `/api/policy/check` | Evaluate a policy check interactively. Body: a `PolicyInput` plus optional `explain` and `policy_source`. `read` for the packaged policies; a non-blank `policy_source` needs `admin` (403 otherwise; 422 if it is not a string). `opa` runs sandboxed (see Authorization). |
| `GET` | `/api/policy/explain` | Look up a past policy decision from the audit log (nova policy explain). **`audit` scope.** `decision_id` is matched **exactly** against an entry's audit id or recorded decision id (no prefixes); an empty or wildcard id is **422**. Bounded O(page) tail read, **newest-first**; `limit` (default 100, max 1000) + byte-offset `cursor`; adds `next_cursor`/`truncated` (ADR-0199 B2). |
| `GET` | `/api/policy/list` | List Rego bundle files and signed promotion policies — nova policy list. |
| `GET` | `/api/policy/recent-decisions` | Return recent decision IDs from the audit log for autocomplete. Bounded O(page) tail read; byte-offset `cursor`; adds `next_cursor`/`truncated` (ADR-0199 B2). |
| `POST` | `/api/policy/sign` | Sign and store a new promotion policy — nova policy sign. 400, and nothing is stored, when the key does not match the certificate or the certificate is expired or not yet valid. |
| `POST` | `/api/policy/test` | Run the Rego test suite for the policy bundle (nova policy test). `read` for the packaged bundle; a `bundle_path` needs `admin` and is confined to the read roots. `opa test` runs sandboxed. |

## Sealing & trust  (10)

| Method | Path | Summary |
|---|---|---|
| `GET` | `/api/seal/log/verify` | Verify internal consistency of the local Merkle log (ADR-0041). The log (`NOVAFABRIC_SEAL_DB_PATH`, `merkle_db`, then `$NOVAFABRIC_HOME/novaseal-merkle.db`) is opened read-only: nothing is created or migrated. No file beside it is created or changed: an idle log is read in place, and a log with a `-wal` (a writer is connected) from a private copy of one committed state (review r8). 404 when no log exists, 501 for a Postgres log (use `nova seal log verify`; the DSN is shown without its password), 422 for a file that is not a NovaSeal log. `capsule_included` (with `capsule_id`, at most 256 characters) is an exact `capsule_id` match, never a pattern. |
| `GET` | `/api/seal/policy` | Return the latest promotion policy predicate, as it is stored: no signature is checked. A stored policy that is not a JSON object, or cannot be read, is **422** with a fixed text and an error reference; the reason is in the server log. |
| `POST` | `/api/seal/ratchet/init` | Provision epoch-0 ratchet state for a node. |
| `POST` | `/api/seal/ratchet/rotate` | Advance to the next signing epoch; erase the previous chain key. |
| `GET` | `/api/seal/ratchet/status` | Show a node's current signing epoch and registry history. |
| `POST` | `/api/seal/sigstore/sign` | Sign a capsule artifact using Sigstore keyless signing (ADR-0071). With `NOVA_CAPTURE_LEVEL=air_gapped` it is **503** and nothing is contacted. A capsule whose seal does not verify is **409** and is not signed. **It needs an ambient OIDC credential on the server** (a CI or workload identity) and never starts a browser sign-in: without one it answers **503**, naming the `nova seal sign` command, and nothing is sent to Sigstore. One signing runs at a time: until it ends, the same capsule is **409** and another one **503**. After 60 seconds the answer is **504**; the signing may still complete and its bundle is then stored, so check the capsule's seal status before retrying. The answer carries `seal_check` (`verified` or `absent`), `capture_incomplete` and `capture_tampered`. |
| `POST` | `/api/seal/sigstore/verify` | A verification answers `signature_valid`, `seal_check` (`verified`, `absent`, `invalid`), `capture_incomplete` and `capture_tampered`; `valid` is false for a failed seal or either flag even when the signature holds. Verify a stored Sigstore bundle for a capsule (ADR-0071), with the **cached** Sigstore trust root of the server's user; it fetches one only when there is none. That fetch is shared by all requests waiting for it, is logged as a warning with the host, and does not happen when the server runs with `NOVA_CAPTURE_LEVEL=air_gapped` (which also turns on content capture, as `forensic` does). With neither the answer is **503** and the signature has not been judged. A cached root is not refreshed by this route and does not see a rotation of Sigstore's keys: run `nova verify --backend sigstore` as that user, which refreshes it. One verification runs at a time (a further one is **503**, except those that waited for the fetch, which queue); a fetch or a verification that takes 30 seconds answers **504**, also not judged. A signature that does not verify answers a fixed `error` with an error reference; the Sigstore library's own text is in the server log, and `nova verify --backend sigstore` prints it. |
| `POST` | `/api/seal/{capsule_id}/bypass` | Create a time-limited SoD bypass, DSSE-signed and permanently logged (ADR-0059). |
| `GET` | `/api/seal/{capsule_id}/proposals` | List all proposals for a capsule with their approval status. `has_approval` is true only for a signed `approved` decision. `decision` is `approved`, `rejected`, `unreadable` (an approval is stored, but the file is damaged or its signature or signer is not accepted) or `null` (none is stored); the list does not run the verifier. A field of the proposal that was not signed as text is an empty string. |
| `POST` | `/api/seal/{capsule_id}/verify` | Run the five-check SoD verifier for a capsule's promote bundles. When the CA bundle set on the server or the capsule's `capsule.yaml` cannot be read, or a stored envelope or its signer is not accepted, `message` says so without the path or what the envelope holds and ends with an error reference; the full reason is in the server log. |

Both routes bind to the served capsule's content (review cli-b-01): a bypass signs the SHA-256 of its `capsule.yaml` (an unknown capsule answers **404**, nothing is signed), and verify recomputes it — a proposal or bypass signed for other content, or a capsule that no longer exists, fails with `exit_code: 10`; the response carries `content_checked: true` and `target_environment`, the environment that was signed for (reported, not checked; `null` unless `passed`). Under an active bypass the five checks do not run, so `check_results` is empty, `message` starts `bypass active until` and `bypass_used` is `true` (otherwise `false`). `passed` is `true` then, so a caller must read `bypass_used`; the dashboard shows a bypass, not a pass.

Verify also hashes again the files listed in that `capsule.yaml`'s `evidence_digests`: a changed or removed one fails with `exit_code: 10` and is named in `message`. When the manifest lists no files, a pass says `evidence files not checked` in `message`.

`POST /api/seal/{capsule_id}/bypass` answers **422**, and stores nothing, when `key_pem` does not match `cert_pem` or the certificate is expired or not yet valid ([the signing pair](cli-reference.md#the-signing-pair)).

`POST /api/seal/{capsule_id}/bypass` takes `duration_hours` from 1 to 168 (default 24). One longer than the latest promotion policy's `bypass_valid_duration_hours` is a **422** that names the limit, and nothing is stored; the policy is read from the store the verify route uses, and when none can be read the bypass is stored and verification decides.

`POST /api/seal/{capsule_id}/bypass` fails closed: the bypass is stored only after its `seal.bypass.create` entry (actor `serve:<token fingerprint>`) is in the hash-chained audit log. If that entry cannot be written, or the audit log does not verify, the route answers **503** and stores nothing; the detail then names the first damaged line ([recovery](novaseal-configuration.md#recover-from-a-damaged-audit-log)). If the entry was written but the bypass file then cannot be stored (disk full, I/O error), a compensating `seal.bypass.abort` entry for the same `bypass_uuid` withdraws it and the route answers **503** (review r8; it was a raw 500 with no dashboard record). Every attempt that reaches the store also writes a `seal_bypass` record to the dashboard audit log. A stored bypass counts in verification only while the audit log holds its `seal.bypass.create` entry and no `seal.bypass.abort` ([NovaSeal configuration §4.1](novaseal-configuration.md#41-maker-checker-bypass-notifications)). The response adds `notification_status` (`pending` or `not_configured`) and `notification_sent_to`, the channel configuration the signed predicate records; the delivery outcome is the `seal.bypass.notify` audit entry ([NovaSeal configuration §4.1](novaseal-configuration.md#41-maker-checker-bypass-notifications)).

## Knowledge graph  (18)

| Method | Path | Summary |
|---|---|---|
| `GET` | `/api/kg/agents/{agent_id}/edges` | Return models, tools, and MCP servers called by an agent (DB-KG-1). |
| `GET` | `/api/kg/aliases` | List all alias-table entries, optionally filtered by canonical entity id. **413** when more than 10,000 match: filter with `canonical`, or use `nova kg alias list` (works today). |
| `POST` | `/api/kg/aliases` | Register (upsert) an alias into the Tier-2 alias table. An `entity_type` other than `model`, `agent`, `tool`, `endpoint` or `mcp_server` answers `ok: false` and stores nothing. |
| `POST` | `/api/kg/attack-path` | Shortest attack path between two entities — mirrors `nova kg attack-path` (UC2). Dashboard: KG tab → **Analyse a run's lineage**. |
| `POST` | `/api/kg/blast-radius` | Impact/blast-radius of an entity — mirrors `nova kg blast-radius` (UC3). Dashboard: KG tab → **Analyse a run's lineage**. |
| `POST` | `/api/kg/detect` | Unsupervised SPKG anomaly scan of a capsule — mirrors `nova kg detect` (ADR-0111). Dashboard: KG tab → **Analyse a run's lineage**. |
| `GET` | `/api/kg/entity-queue` | Return pending ReviewItems from the Tier-3 human review queue (bounded: `limit` default 200, max 1000; adds true `total` + `truncated`). |
| `GET` | `/api/kg/entity-queue/stats` | Return pending/approved/rejected counts for the entity review queue. |
| `POST` | `/api/kg/entity-queue/{item_id}/approve` | Approve a review item.  Body: {canonical: str}. `resolved_by` is recorded as `serve:<token fingerprint>`; a value in the body is ignored. Answers **404** when no pending item has this id (unknown, or already resolved). |
| `POST` | `/api/kg/entity-queue/{item_id}/reject` | Reject a review item.  No body is needed. `resolved_by` is recorded as `serve:<token fingerprint>`; a value in the body is ignored. Answers **404** when no pending item has this id (unknown, or already resolved). |
| `POST` | `/api/kg/ingest` | Ingest a capsule directory into the KG — mirrors `nova kg ingest`. A capsule that ends the worker answers `ok: false` with the cause and is left out of the graph. |
| `POST` | `/api/kg/ingest-all` | Bulk-ingest all capsule directories into the KG. `seal_invalid_runs` names those whose seal does not verify, already ingested ones included; at most the 1,000 most recently changed sealed ones are checked, and `seal_unchecked_count` counts the rest. A capsule that ended the worker is counted under `failed` and named in `left_out`. |
| `POST` | `/api/kg/init` | Initialise the KG schema (idempotent) — mirrors `nova kg init`. |
| `GET` | `/api/kg/status` | Return Capsule KG store health + entity counts (DB-KG-1, ADR-0067). When capsules were [left out](cli-reference.md#the-graph-in-nova-serve-isolation-and-recovery) of the graph, `left_out_count` counts them and `left_out` names the first 100. |
| `GET` | `/api/kg/topology` | Return all KG nodes and edges for multi-layer topology visualization. |
| `GET` | `/v1/kg/audit` | KG health audit: node/edge counts, zero-call-count edges. |
| `GET` | `/v1/kg/query` | Query models and tools for an agent.  Mirrors `nova kg query`. |
| `GET` | `/v1/kg/status` | KG store health check (Tier 2+ aware).  Alias of /api/kg/status. **API only:** no dashboard panel. |

The routes that read or write the knowledge graph store run in a worker process and answer
`503` with `KG unavailable: <reason>` when it cannot be used ([details](cli-reference.md)).
`attack-path` and `blast-radius` query a temporary graph in a worker of their own: a job
that dies answers `503`, one that raises answers `500`, never an empty result. `max_depth` is
`1`–`30` (else `422`). `attack-path` returns `unknown_entities`; `blast-radius` returns
`entity_known` and `truncated`, so an empty or short answer says why (works today).

## Assurance & MCP  (3)

| Method | Path | Summary |
|---|---|---|
| `GET` | `/api/assure/{run_id}` | Run OWASP Top 10 for LLM evidence checks against a capsule. |
| `POST` | `/api/mcp/risk-report` | Generate a structured OWASP LLM risk report for an MCP manifest. |
| `POST` | `/api/mcp/scan` | Scan an MCP server manifest for OWASP LLM supply-chain risks. |

Both `/api/mcp/*` routes answer `422` when the JSON body repeats a key in one object, and scan
nothing (works today). A client that parses a manifest before sending it has already dropped
the repeat, which the dashboard's MCP panels do.

## Storage & infrastructure  (7)

| Method | Path | Summary |
|---|---|---|
| `POST` | `/api/db/upgrade` | Always **501**: migrations are not run over this API. Use `nova db upgrade` on the server host. |
| `GET` | `/api/infra/backups` | List backup archives in `NOVA_BACKUP_DIR` (manifest-claimed, not hash-verified — that's `nova backup verify`); an archive that cannot be read (truncated, corrupt, a manifest that is not UTF-8 JSON) is its own row with `ok: false` and an `error`, never a failed listing; `{detected: false}` when unconfigured (ADR-0201 P7). |
| `GET` | `/api/infra/collector` | Return collector health. Returns {detected: false} if no health file is found. **Nothing in NovaFabric writes the health file** and the collector binary exports no metrics endpoint: the response is what an external writer put in the file, and the server reads no metrics endpoint (a metrics fallback that read two metric names the collector never exported was removed). A health file older than 120 s (by write time or `last_heartbeat`) is returned with `stale: true` and its `age_seconds`; one whose age cannot be told (unreadable or zoneless heartbeat, or a time in the future) has `stale: null`. A value that was not reported is `null`. `events_processed_total` is **deprecated** (`deprecated: true` in the generated spec): it is always `null`, never read from anywhere, because the collector exports no such metric; it is removed in a future minor release. |
| `GET` | `/api/storage/inspect/{run_id}` | Show dual-object split for a run (DB-STG-1, cap-003). |
| `GET` | `/api/storage/manifest-chain` | The newest record of at most `limit` manifest chains (one chain per tenant and run; `limit` 1 to 100, default 20), newest first, read from the object store that `NOVA_OCS_BACKEND` names (`s3`, `minio` or `ceph_rgw`, with the `NOVA_S3_*` settings). Each entry has `tenant`, `run_id`, `version`, `operation` (`put` or `tombstone`), `timestamp`, `hash` (the start of the digest that the next record of the chain would name as its predecessor) and `size_bytes` (of the record, not of the capsule). A token with only the `read` scope sees the tenant, run id, operation and time of every chain under `_capsule_log/`, so deployments that share one bucket see each other's. The links between records are **not** checked here; [`nova rebuild-metadata-db`](cli-reference.md#nova-rebuild-metadata-db) checks them. `available: false` means this server has no chain it can read, with `unavailable_reason` and, where one exists, the `command` that reads it; that is not an empty chain. `error` means the store could not be read. `unreadable_entries`, when present, counts records that could not be shown (refused by the store, damaged, too large, naming another chain, or under a legacy nested key). `truncated: true` means the store holds more objects than one request lists (100,000), so newer entries may be missing. `timed_out: true` means the read stopped at its time limit (10 s for the listing, 20 s in all, checked between objects and inside an object's body), so entries are missing. A store that is slow to send headers or a listing cannot be cut off: the answer then comes about 2 s after the 20 s, with the entries read by then, and that read counts among the four until the store lets it go. Four chain reads run at a time, for all callers together; the next is **429** with `Retry-After` (works today). No `nova` command writes this chain: Python code that calls `ObjectCapsuleStore.put_capsule()` does (works today). |
| `GET` | `/api/storage/stats` | Return object capsule store statistics. `total_chunks` and `total_size_bytes` total chunk files in the local store folder, which NovaFabric does not write; they are `null` when none are found, and they are never a count of a bucket. `rebuild_source` says whether the server's settings name a store that `POST /api/admin/rebuild-metadata-db` can read: `configured` (true or false) and `backend` (the kind, or `null` for an unknown name). It holds no bucket, URL or path (works today). |
| `GET` | `/api/storage/validate` | Validate S3 backend supports Object Lock COMPLIANCE (DB-STG-1, cap-009). `bucket` defaults to `nova-capsules`; a bucket other than that or `NOVA_S3_BUCKET` needs `admin` (403 otherwise). |

## Cost & metrics  (7)

| Method | Path | Summary |
|---|---|---|
| `POST` | `/api/cost/attribute` | Compute productive-vs-wasted spend attribution over a request document — same core as `nova cost attribute` (ADR-0146 D3). |
| `POST` | `/api/cost/fairness` | Compute per-agent spend share + Gini fairness report — same core as `nova cost fairness` (ADR-0146 D5). |
| `GET` | `/api/cost/pricing` | Return the per-1k-token prices the cost reports charge (DB-COST-1). |
| `GET` | `/api/cost/report` | Return aggregated LLM cost (DB-COST-1 / cap-002). |
| `POST` | `/api/cost/usage-breakdown` | Compute token usage-type composition — same core as `nova cost usage-breakdown` (ADR-0132). `counted_tokens` sums reported categories that can overlap; it is [not a distinct or billable token count](cli-reference.md#nova-cost-usage-breakdown-experimental-adr-0132). |
| `GET` | `/metrics` | metrics endpoint |
| `GET` | `/metrics/stream` | SSE metrics stream (FR-21: Last-Event-ID reconnect support). Mounted only with `--topology`. |

The three `/api/cost/*` POST routes above are pure, deterministic, read-only
wraps of the same cost cores their `nova cost` CLI counterparts call (no
capsule I/O, no writes, not audit-logged — computing a bounded aggregate over
caller-supplied numbers isn't a mutating or boundary-crossing action).

## Reports  (17)

| Method | Path | Summary |
|---|---|---|
| `GET` | `/api/report` | Generate an asset inventory report — mirrors `nova report`. |
| `GET` | `/api/reports/alert-digest` | Registry-driven data route (R4) — `{columns, rows, count}` JSON or CSV. A missing alert log is empty; one that exists but cannot be read is a 503 (`alert audit log unreadable: …` / `events log unreadable: …`, with an error ref), on this route and on its export. With no `NOVA_ALERTS_*` endpoint configured on the server, built-in sources record no alert: the JSON body then carries an additive `notes` list saying an empty digest does not mean nothing failed, and the HTML/PDF export and the Reports tab show it (CSV carries no note). |
| `GET` | `/api/reports/api-key-inventory` | Registry-driven data route (R4) — `{columns, rows, count}` JSON or CSV. |
| `GET` | `/api/reports/capsule-compare` | report capsule compare |
| `GET` | `/api/reports/catalog` | Return the report registry (identity, filters, chart specs) — the single source of truth the dashboard ReportsTab reads for preview charts (ADR-0200/0201). |
| `GET` | `/api/reports/compliance-posture` | Registry-driven data route (R4) — `{columns, rows, count}` JSON or CSV. |
| `GET` | `/api/reports/cost-burn` | report cost burn |
| `GET` | `/api/reports/dashboard-audit` | Registry-driven data route (R4) — `{columns, rows, count}` JSON or CSV. |
| `GET` | `/api/reports/eval-regression` | report eval regression |
| `GET` | `/api/reports/evidence-inventory` | report evidence inventory |
| `GET` | `/api/reports/executive-summary` | report executive summary |
| `GET` | `/api/reports/policy-audit` | report policy audit |
| `GET` | `/api/reports/release-comparison` | report release comparison |
| `GET` | `/api/reports/run-history` | report run history |
| `GET` | `/api/reports/seal-verification` | report seal verification |
| `GET` | `/api/reports/throughput` | report throughput |
| `GET` | `/api/reports/{report_id}/export?format=html\|pdf` | Export a self-contained report artifact with an inline-SVG chart where the registry declares one (ADR-0201: server-side chart rendering). HTML needs nothing; PDF lazily imports the optional WeasyPrint extra and degrades to `501` + install hint when absent (`pip install 'novafabric[compliance]'`), and to `501` + a system-library hint (no loader text) when WeasyPrint is installed but Pango/GObject cannot be loaded. Scope is the exported report's own (`audit` for `dashboard-audit`/`policy-audit`, `admin` for `api-key-inventory` and unknown ids, otherwise `read`). |

## Legal holds  (3)

| Method | Path | Summary |
|---|---|---|
| `GET` | `/api/holds` | list holds; a reason over 4,000 characters is cut and says so; 413 when the ledgers are over 16 MiB together, long reasons cut. Holds of retention bindings are listed apart, in `binding_holds`, and what cannot be read in `binding_holds_unknown` (experimental) |
| `POST` | `/api/holds` | create hold; 400 for a `reason` over 4,000 characters; audited as `hold.create` with actor `serve-api:<credential fingerprint>`; 503 and no hold when the audit log takes no entry or the hold lock cannot be taken; `audit_recorded: false` when the hold was placed and its entry was lost |
| `POST` | `/api/holds/{hold_id}/release` | release hold; audited as `hold.release` with actor `serve-api:<credential fingerprint>`; 503 and nothing released when the audit log takes no entry or the hold lock cannot be taken; `audit_recorded: false` when released and the entry was lost |

## Schema  (1)

| Method | Path | Summary |
|---|---|---|
| `GET` | `/api/schema/list` | List the CapsuleEventType values + meta (DB-SCH-1, cap-001 / ADR-0066; extended span taxonomy ADR-0082). |

## Topology (live)  (6)

Mounted only when `nova serve` is started with `--topology`.

| Method | Path | Summary |
|---|---|---|
| `POST` | `/api/topology/seed` | Seed the live topology store from capsules already on disk. |
| `POST` | `/api/topology/credential` | *Experimental, since v0.121.0; needs `--topology`.* Mint a read-only token for a topology viewer on another origin. `admin` scope or the server token only: a token it minted cannot mint another. Returns `token` (once), `scope` (`read`), `expires_at` and `expires_in` (900 s); `Cache-Control: no-store`. Issuing it also removes from `tokens.jsonl` the tokens whose lifetime has ended, so the file does not grow with every mint. |
| `GET` | `/api/topology/snapshot` | Return current topology counts for the SPA status bar. |
| `GET` | `/topology/cluster-edges` | Return inter-cluster edge aggregates for drawing edges between super-nodes. |
| `GET` | `/topology/cluster-list` | Return clusters as plain JSON rows (largest first) for the Table/Treemap views. |
| `GET` | `/topology/clusters` | Return Arrow IPC cluster layer (ADS v1 cluster_layer schema). The response header `X-Nova-Topology-Problem` is absent when all is well; `layout` means stand-in positions, `grouping` means the clusters of an earlier pass. |

## Admin  (11)

| Method | Path | Summary |
|---|---|---|
| `GET` | `/api/admin/api-keys` | Read-only, secret-free API-key projection (ADR-0193). Bounded: `limit` (default 500, max 2000) pushed into SQL; `total` is a true `COUNT(*)`; adds `truncated` (ADR-0199 B2). Works on a `novafabric[serve]` install without the `server` extra (the read path needs no PyJWT): it lists the keys the registry holds. A missing store is `{"keys": [], "total": 0}`; a store that exists but cannot be read is still a 200 but answers `keys: null`, `total: null` and `error: "key store unreadable: … error ref …"`, never an empty list, and the Admin tab shows that error. |
| `POST` | `/api/admin/flush-jwks-cache` | Clears no keys: `nova serve` checks no OIDC tokens and holds no JWKS cache, and the answer says so. To flush a `nova server`, use `nova server flush-jwks-cache`. |
| `GET` | `/api/admin/new-run-id` | Generate a fresh ULID for use as NOVAFABRIC_GLOBAL_RUN_ID (cap-007 FR-27). `nova capture` puts that ID on its `--emit-spool` events, as in the answer's `cli_cmd`, and does not record it in the capsule. |
| `POST` | `/api/admin/rebuild-metadata-db` | Disaster-recovery rebuild of the metadata DB from the chain log. |
| `POST` | `/api/admin/reindex-runs` | Confirm-gated (`{"confirmed": true}`, else 400), idempotent INSERT-OR-REPLACE rebuild of the `runs_cache` index from the capsule filesystem, reading every manifest — never deletes a capsule or a row with a still-existing capsule (ADR-0201 P8). Optional `{"prune": true}` (default false) also drops rows whose capsule directory is gone; response gains `pruned`. |
| `GET` | `/api/admin/roles` | List role assignments (local mode). |
| `POST` | `/api/admin/roles` | Assign a role to a subject (idempotent). Local-mode admin shortcut. |
| `DELETE` | `/api/admin/roles/{subject}/{role}` | Revoke a role from a subject; send a `/` in the subject as `%2F`. 404 if not found, 409 if lockout would occur. |
| `GET` | `/api/admin/tokens` | List issued local tokens (stored in ~/.novafabric/tokens.jsonl), newest-first. Each row reports the scope it is enforced with: a record written before ADR-0228 has none and is enforced as `admin`; a record whose `scope` is not recognised is reported as `none` and holds no scope. Bounded: `limit` (default 200, max 2000) + byte-offset `cursor`; adds `next_cursor`/`truncated` (ADR-0199 B2). A token with a lifetime leaves this list once it has ended and another token has been issued. Requires `admin` scope. |
| `POST` | `/api/admin/tokens` | Issue a new local session token. The token is returned **once** and stored only as a `sha256:` digest (`0600`); it cannot be recovered from the file. It authenticates by `Authorization: Bearer`; `?token=` is refused with 401 ([since v0.111.0](#token-is-refused-on-plain-http-routes)), and it opens a WebSocket only if its scope holds `read` or more (*experimental*, since v0.121.0). Optional `scope` — `read`, `operate`, `admin` (default) or `audit` (ADR-0228) — bounds what it may reach; the response echoes the scope it minted. Omitting it reproduces the pre-ADR-0228 behaviour, **the same full access as the dashboard token**. The labels `dashboard-link` and `topology-viewer` are refused with 422, because `nova serve --end-sessions` revokes every token that has one (*experimental*). Requires `admin` scope. |
| `DELETE` | `/api/admin/tokens/{fingerprint}` | Revoke a token by fingerprint. Revocation takes effect immediately: the next request with that token gets 401. |

## alerts  (1)

| Method | Path | Summary |
|---|---|---|
| `GET` | `/api/alerts/recent` | recent alerts. A missing audit or events log is empty; one that exists but cannot be read is a 503 (`reading the alert audit log failed …` / `reading the events log failed …`, with an error ref), never an empty list. Reads at most the last 8 MiB of each log; `truncated: true` when that window ran out before the row cap, so older alerts may be unread. `unreadable_lines` counts the lines read and skipped because they could not be parsed; above `0`, an alert may be missing. The alert digest says the same in its `notes`. |

## analytics  (1)

| Method | Path | Summary |
|---|---|---|
| `GET` | `/api/analytics/summary` | analytics summary |

## incidents  (5)

| Method | Path | Summary |
|---|---|---|
| `GET` | `/api/incidents` | List the newest incidents with their nearest Art. 73 deadline. `open_access` (`required_scope`, `held_scope`, `permitted`) says whether this credential may open one; served with `Cache-Control: private, max-age=0` and a `Vary` that names the credential headers (the ETag still gives a 304). |
| `POST` | `/api/incidents` | Open a new incident (forward-only lifecycle; never deleted). Writes one dashboard audit record (`incident_open`: incident id, severity, run-id count, `current` status; never the title or classification), also for a body the handler refuses (a body FastAPI rejects before the handler, such as a non-object, writes none). |
| `GET` | `/api/incidents/{incident_id}` | Get one incident with computed Art. 73 deadlines. Dashboard: Incidents tab → **Record and reporting deadlines** of one incident (experimental). |
| `GET` | `/api/incidents/{incident_id}/export` | Export an incident as an OECD-AIM or NIS2 structured report. |
| `POST` | `/api/incidents/{incident_id}/transition` | Advance an incident's lifecycle (open → reported → closed). Writes one dashboard audit record (`incident_transition`: incident id, target status, `prior` → `current` status), also for a transition the handler refuses. Body: `to_status`, and optionally `from_status`, the status the caller saw: the change is then refused if the incident has moved. A refusal answers 4xx and writes nothing: **409** for a stale or disallowed move, **404** for an unknown incident, **422** for an unknown status value, **403** for a credential without the `operate` scope. **Without `from_status` the call is last-write-wins:** the move is applied to whatever status the incident has now, even if it changed after the caller read it. It stays forward-only, so a move to the current status or an earlier one is refused (409), as is a write that collides with another one in progress. The incident's `history` entry records the `actor` (the token fingerprint the audit record carries). |

## ingest-capsule  (1)

| Method | Path | Summary |
|---|---|---|
| `POST` | `/api/ingest-capsule` | Index capsule(s) into the runs metadata store — nova ingest-capsule. |

The route indexes without opening a file watcher. Before 2026-10-23 each request started an inotify instance and watcher threads that were never closed, so about 128 requests could exhaust the user's inotify instances.

## lineage-store  (1)

| Method | Path | Summary |
|---|---|---|
| `GET` | `/api/lineage-store/profile` | Generate a lineage-store deployment profile — nova lineage-store profile. |

## livez  (1)

| Method | Path | Summary |
|---|---|---|
| `GET` | `/livez` | livez |

## ops  (1)

| Method | Path | Summary |
|---|---|---|
| `GET` | `/api/ops/daemon-status` | Report whether the warm capture daemon socket is alive (read-only). |

## query  (1)

| Method | Path | Summary |
|---|---|---|
| `POST` | `/api/query` | Execute a Capsule Query DSL document (`{q, engine?}`) — the same JSON/YAML query object `nova query --query-file` accepts, not a free-text/SQL string (ADR-0129, no new grammar). Query documents are read one at a time, off the event loop. Read-only, capped at 5000 rows regardless of the plan's own `limit`; a 422 on any parse/allow-list failure or, on a shared server, a query over more runs than one request reads; a 503 with `Retry-After` and `indexing: {done, total}` while a shared server is still indexing new runs; a 500 only when the capsule store itself cannot be indexed, whose `detail` is `indexing the capsule store failed (details in the server log, error ref …)`. A single capsule that cannot be indexed is left out and named in the optional `unusable_capsules: {total, capsule_ids}`. |

## readyz  (1)

| Method | Path | Summary |
|---|---|---|
| `GET` | `/readyz` | readyz |

## Deprecation register (ADR-0188)

**Maturity:** mechanism, CI drift gate and CI removal gate work today (experimental);
the register is empty. Policy and machinery:
[ADR-0188](./decisions.md).

**Scope.** The lifecycle policy applies to the multi-user `nova server` API only
(`api/openapi.yaml`, `/v0` and later). The `nova serve` dashboard API documented in the
tables above remains **experimental/unversioned** — no lifecycle promises — until the
planned ADR-0183 consolidation.

**Breaking-change definition (normative).** Breaking: removing or renaming a path,
query parameter, or response field; narrowing a type or enum; tightening auth or
required scopes on an existing endpoint; changing error-envelope semantics (codes,
envelope shape). Non-breaking: adding optional fields, endpoints, enum values
documented as open, or response headers. If it is not on the breaking list, it may
ship in any release; if it is, the lifecycle below is mandatory.

**Lifecycle.** A deprecation is announced in `CHANGELOG.md`, the release notes, and
this register, all at once. From the deprecating release onward the endpoint emits
three headers on every response (implemented in
`src/novafabric/server/deprecation.py`):

| Header | Format | Meaning |
|---|---|---|
| `Deprecation:` | `@<unix-timestamp>` or `true` (RFC 9745) | The endpoint is deprecated (and since when, if known). |
| `Sunset:` | HTTP-date (RFC 8594) | Earliest date the endpoint may be removed. |
| `Link:` | `<url>; rel="deprecation"` | Points at this register's entry for the endpoint. |

**Minimum window.** A deprecated endpoint stays working for **at least two minor
releases**. Removal lands only in a **minor** version bump pre-1.0 and only in a
**major** bump post-1.0. No silent removals, ever. Every register row names the
deprecating release, an earliest-removal release at least two minors later, and a
replacement (or an explicit "none"); each row must match a `deprecated: true`
operation in `api/openapi.yaml` (drift gate, `tests/test_deprecation_drift_gate.py`).

**Removal gate (works today, experimental).** `tests/test_deprecation_removal_gate.py`
fails CI when this register breaks the lifecycle rules (pure checks in
`src/novafabric/server/deprecation_gate.py`):

- every row names a deprecation release, an earliest-removal release at least two
  minors later (`earliest ≥ major.(minor+2).0` of the deprecation release), and a
  replacement or `none`;
- a register-listed endpoint that is no longer served (neither mounted by the default
  `nova server` app nor declared in `api/openapi.yaml`) must keep its row and record
  the removing release in **Removed in**; that release must be ≥ the earliest-removal
  release, ≤ the current package version (`novafabric.__version__`), and a legal
  removal point — a minor `0.Y.0` pre-1.0, a major `X.0.0` post-1.0;
- a row that records **Removed in** while the endpoint is still served fails.

Removed rows stay in the table as the audit trail and are excluded from the drift
gate (they no longer carry `deprecated: true` in `api/openapi.yaml`).

### Register

*No endpoints are currently deprecated.*

| Endpoint | Deprecated in | Earliest removal | Sunset date | Replacement | Removed in |
|---|---|---|---|---|---|
| — | — | — | — | — | — |

## Dashboard API contract version

**Maturity:** the version and `GET /api/version` are experimental (#263); the CI guard below
works today. The contract version names a compatibility break in the `nova serve` dashboard
API. It is not a lifecycle promise: the deprecation windows above still apply only to the
`nova server` API.

`API_CONTRACT_VERSION` in `src/novafabric/serve/routers/version_contract.py` is a
`MAJOR.MINOR` string (`1.13` today; v0.128.0 has `1.12`). `GET /api/version` reports it as `api_contract`, and the
generator writes it into `api/openapi-dashboard.yaml` as `info.x-nova-api-contract`, next to
the capability-to-route map (`info.x-nova-capabilities`). The dashboard compares it with the
contract it was built for (`DASHBOARD_API_CONTRACT` in
`ui/dashboard/src/lib/versionContract.ts`); see "Version diagnostics" in
[dashboard.md](dashboard.md).

**Policy.**

| Change since the last release | Bump |
|---|---|
| An operation, a response field or a capability is **added** | **MINOR** (`1.0` → `1.1`) |
| A refusal moves from a `200` body to a `4xx` status, with a migration note in the changelog | **MINOR** |
| Anything the dashboard reads is **removed** (an operation, a response field, a capability, or the route a capability stands for), or a success response changes shape or meaning | **MAJOR** (`1.4` → `2.0`) |
| Nothing the dashboard reads changed | none |

`/api/version` keeps the `read` scope and keeps reporting `build_sha`; the capability list is
not added to the public `/api/health`.

### The identity block of `GET /api/version`

*(experimental; contract `1.8`)*

`identity` names the versions that move independently of the release and of `api_contract`. It is
optional: an older server does not send it, and a reader treats its absence as "not reported".

| Field | Meaning | Present |
|---|---|---|
| `identity.format_version` | Shape of this block, `1`. A reader that meets another number ignores `identity` and reads the rest. | always |
| `identity.artifact_schemas.run_capsule` | The Run Capsule `schema_version` the server's writers stamp. It says nothing about which older capsules can be read. | always |
| `identity.topology_protocols.tdp` | WebSocket subprotocols of the live topology stream (`nova-tdp-v1`). | only when `/topology/stream` is mounted (`--topology`) |
| `identity.topology_protocols.ads_schema_ids` | The Arrow schema IDs that stream and the topology views use. | with `tdp` |

The TV-5 messages carry no version, so none is reported for them. The block does not identify the
dashboard files the server serves and does not verify them. It grants nothing: the server authorizes
every request whatever a client reads here.

### The access block of `GET /api/version`

*(experimental; contract `1.9`)*

`access` tells the caller which writes its own credential does not hold the scope for, so a client can
say so before it sends one.

| Field | Meaning |
|---|---|
| `access.held_scope` | The scope of the credential that made this request. |
| `access.refused` | A map from `METHOD /path/{template}` to the scope that route needs, for each mounted route other than `GET`, `HEAD` and `OPTIONS` whose scope the credential does not hold. Empty for `admin`. |

It is a report, not a decision: the server authorizes every request with the same scope table. A
route that is not listed may still refuse, for example on the content of the body. When the block is
absent (an older server), nothing is known; that does not mean every write is allowed.

The whole response is described by
[`schemas/dashboard-version.schema.json`](../schemas/dashboard-version.schema.json). A later server
may add fields and capability names; ignore the ones you do not know.

**The guard** *(works today)*. `scripts/check_api_contract.py` runs in the `lint` job of
`ci.yml`. It compares `api/openapi-dashboard.yaml` with the copy at the previous release tag
and fails when:

- an operation (`METHOD /path`), a response field or a capability was removed, or a capability
  now points at a different route, and the MAJOR is not greater than the tag's;
- anything was added and the version is not greater than the tag's;
- the version is lower than the tag's.

There are two baselines, and the commit must pass against both *(works today)*: the newest
`v[0-9]*` tag reachable from the commit, and the highest such tag that does not contain the
commit. They differ on a branch that lacks the latest release, which would otherwise be compared
with an older one. Pre-release tags (any tag with a `-`, such as `v2.0.0-rc1`) and tags on the
commit itself are never baselines. On a release tag's own CI run, the release is therefore
compared with the release before it, not with itself. The comparison can only see tags that
exist in the clone: fetch them first.

A response field is a property path inside an operation's declared **2xx** response schema,
with `$ref` resolved (for example `GET /api/runs/{run_id}/replayability 200: recorded_replays`).
Error responses are not compared: the fields of FastAPI's 422 `HTTPValidationError` come and go
with request parameters. The message names each change and the version to bump to.

What it can see is limited by the generated document (counts as of 2026-12-03):

- **Response fields** are checked only for operations that declare a success-response schema:
  18 of the 212 operations. 192 are still `x-nova-contract: pending` (no declared response
  schema) and 2 are file downloads with no fields. For all of those, the guard checks only
  that the operation still exists.
- **WebSocket routes** are compared only as far as the generator lists them under
  `x-nova-websockets`. Today that is only the catch-all `/{ws_path:path}`. The flag-dependent
  `/api/tv5/ws` and `/topology/stream` are not listed, so the guard does not see them.
- **Not checked at all:** request bodies and parameters, and a field whose type or meaning
  changes while its path stays the same. Those still follow the policy; a reviewer has to
  catch them.

When the baseline tag has no `api/openapi-dashboard.yaml` or no `info.x-nova-api-contract`, or
there is no earlier release tag, there is nothing to compare: the guard passes with a notice,
and the first release that carries the file sets the baseline. A shallow clone fails instead of
passing, because no tag is visible there.

**How to bump.**

1. Set `API_CONTRACT_VERSION` in `src/novafabric/serve/routers/version_contract.py`.
2. Set `DASHBOARD_API_CONTRACT` in `ui/dashboard/src/lib/versionContract.ts` to the same value
   (a vitest and `tests/serve/test_version_contract_router.py` fail while they differ).
3. Regenerate the document: `uv run python scripts/gen_openapi_dashboard.py`.
4. Run the guard: `uv run python scripts/check_api_contract.py` (or `--baseline <ref>` to
   compare with another tag or commit).

Bump once per release, not once per pull request: two pull requests that each add a field in
the same release cycle both fit inside one MINOR bump over the tag.

## API docs

When the server is running, it describes the same routes:

- API docs page: `http://127.0.0.1:4321/api/docs`. It links to the OpenAPI document. There is no
  interactive browser (no Swagger UI): the page shares the dashboard's origin, so it runs no script
  and loads nothing. To browse or try the routes, load the OpenAPI document into a tool you run.
- OpenAPI JSON: `http://127.0.0.1:4321/api/openapi.json`

#### What a caller without a token gets

**works today.** `GET /api/health` answers anyone `{"ok": true, "version": "…"}`. The other
fields (database path, key store, OPA, NovaSeal) need a token that can read. `/api/docs` is always
open. `/api/openapi.json` is open only on a local server; on a shared one (a non-loopback
`--host`, a [listed host](cli-reference.md#allowed-hosts) or OIDC) it needs a token:

```bash
curl -H "Authorization: Bearer $TOKEN" https://nova.example.org:4321/api/openapi.json
```

The routes the document describes always need a token.

**works today.** Over TLS (`--tls-cert`, or a trusted proxy that reports `https`), every response
to a host name that is not loopback carries `Strict-Transport-Security: max-age=31536000`. A
browser then uses only HTTPS for that host name, on every port, for a year, so do not serve plain
HTTP on the same name. The OpenAPI
document omits `GET /livez`, `GET /readyz` and `GET /metrics` (registered with
`include_in_schema=False`), the documentation pages themselves, and the WebSocket routes.

## Audit records of `nova server` routes (experimental)

This section is about the multi-user `nova server`, not `nova serve`.

Every route that changes something writes one record per completed call, naming the caller, the
action and the object by identifier. No token, sign-in code, SAML assertion, capsule content or
request body is recorded. The caller is named by the whole authenticated subject, never a part
of it; in the dashboard audit log (`actor_token_fp`) it is masked and cut as `args` are. A SAML
sign-in is the exception: it names the subject only by a hash (below). A webhook
update that changes nothing writes none.

| Records written to | Actions |
|---|---|
| the dashboard audit log (`dashboard-audit.jsonl`) | `flush_jwks`, `register_asset`, `promote_asset`, `upload_capsule`, `export_evidence`, `schedule_replay`, `cancel_replay`, `score_submit`, `capsule_delete`, `revoke_offline_token`, `create_org`, `delete_org`, `create_workspace`, `delete_workspace`, `grant_membership`, `revoke_membership`, `create_service_account`, `disable_service_account`, `assign_role`, `revoke_role`; for the sign-in routes `start_device_sign_in`, `approve_sign_in`, `issue_token` (device sign-in demo) and `saml_sign_in` |
| the hash-chained audit log | `api_key.create`, `api_key.revoke`, `api_key.rotate`, `webhook.create`, `webhook.update`, `webhook.delete`, `webhook.ping`, `webhook.redeliver`; also `role.assign`, `role.revoke`, `membership.grant`, `membership.revoke`, `service_account.create`, `service_account.disable` and `offline_token.revoke` (see below) |
| the SCIM provisioning log | `user.create`, `user.update`, `user.deactivate`, `user.delete`, `group.create`, `group.update`, `group.delete`, `group-role-remap` |

**Changes to who has access** are in the hash-chained log as well as in the log that the table
names for their route (experimental). Each entry names the caller, and:

| Entry | Written for | `resource_id` and `details` |
|---|---|---|
| `role.assign`, `role.revoke` | `POST` and `DELETE /v0/admin/roles`; SCIM group mapping and de-provisioning | the subject; `role` |
| `membership.grant`, `membership.revoke` | the workspace membership routes; SCIM de-provisioning (revoke only) | the principal; `scope_type`, `scope_id`, `role` |
| `service_account.create`, `service_account.disable` | the service-account routes | the account id; `subject`, `token_id`, and `withdrawn: true` when a new account is removed again. `error` is added when its token could not be issued (see below) |
| `offline_token.revoke` | `POST /v0/admin/offline-tokens/{token_id}/revoke` | the token id; `already_revoked` |

For a change made by SCIM the caller is `scim-token:` and a fingerprint of the provisioning token.
Creating and deleting organizations and workspaces (only an empty one can be deleted) is recorded in
the dashboard log only. So are the demo device sign-in and the SAML sign-in. A role or membership
changed with the `nova` command line or in `nova serve` is not covered by this section.

**When a log cannot be written.**

- The route answers **503** with the error code `audit_unavailable` and does nothing.
- A record lost after the route acted does not turn the answer into an error: a JSON answer carries
  `audit_recorded: false`, and an answer without a body the header
  `X-NovaFabric-Audit-Recorded: false`. The server log names the action.
- A call that takes access away goes ahead: revoking an offline token, an API key, a role or a
  membership, disabling a service account, cancelling a replay, disabling or deleting a webhook and
  flushing the JWKS cache. A webhook update counts as disabling only when `disabled: true` is the
  whole change: with a new `url`, `description`, `event_types` or `workspace` in the same request it
  is refused like any other update, so send the disable on its own.
- A new API key or service-account token whose record was lost is **not handed out**, and the 503
  says what became of it. `error.details` holds the identifiers.

  | `error.code` | what is left |
  |---|---|
  | `credential_withdrawn` | Nothing to clean up. The new key is revoked (`key_id`); a rotation is undone and the old key (`rotated_from`) works as before; a new service account (`account_id`) is removed. |
  | `credential_not_withdrawn` | The withdrawal failed too, so the key or account is **live** although nobody got its secret. Revoke the key (`key_id`) or disable the account (`account_id`) as the message says. After a rotation the old key still expires at the end of the overlap window. |

- A new service account whose token could not be issued is removed, and the call fails with the
  error of the issue. The hash-chained log gets `service_account.disable` with `withdrawn: true` and
  `error` (the kind of failure, never its message; `token_id` is null when no token was made), and
  the dashboard audit log a `create_service_account` record with `result: error`. If the account
  cannot be removed either, the chain gets `service_account.create` with `error`, and the server
  log says to disable it. An API key rotation that fails changes neither key.
- A device token that cannot be recorded is refused with `audit_unavailable` before the approval is
  used up, so the same poll works once the log does.
- The SCIM routes are not refused: their log is a table of the database the change itself is written
  to, and an identity provider's de-provisioning must not wait for it. They are not refused for the
  hash-chained log either: a role or membership entry it does not take is reported as
  `audit_recorded: false`, and the change stands.
- `DELETE /v0/capsules/{run_id}` and the bulk delete keep their own answers for an unwritten entry
  (`audit_append_failed`, `audit_unavailable`). The single delete answers 503 `audit_unavailable`
  before doing anything when the log cannot be opened, and its 500 `audit_append_failed` names what
  the delete left in `error.details` (`run_id`, `not_erased`, `residue`).

**Refused and failed calls.** For asset, capsule upload, evidence and replay calls, a call that the
handler refuses is recorded with `result: error` and the error code, never the message. Score
submissions and role revocations record their refusals too. Not recorded:

- a call refused before the handler runs: authentication, role, step-up, rate limit, quota, or a
  body of the wrong shape;
- a refused call of a sign-in route, because anyone can send one and could fill the log. Rejected
  SAML assertions are recorded, but only up to a limit (below);
- a refused SCIM call, because the provisioning log holds changes and has no field for a refusal;
- a refused organization, workspace, membership, service-account, offline-token, role-assignment,
  API-key or webhook call: these routes record completed actions only, apart from the service account
  whose token could not be issued, above.

**SAML sign-in records** (`saml_sign_in`; SAML itself is experimental and off by default). `args`
holds `event` (`saml_assertion_accepted` or `saml_assertion_rejected`), `assertion_id`,
`idp_entity_id`, `sub_hash`, `mapped_roles`, `idp_initiated`, `received_at` and, for a rejection,
`reject_reason`. No NameID, attribute value or XML is recorded. `sub_hash`, also the
`actor_token_fp`, is `sha256:` and the SHA-256 of the subject. It is not keyed, so anyone who reads
the log and already has a candidate address can check whether it matches. An accepted assertion has
`result: error` with `saml_session_unavailable`, because no session is issued; a rejected one has
`saml_assertion_rejected`.

A rejected assertion whose signature did not verify takes nothing from the posted document: its
record has `event`, `idp_entity_id`, `reject_reason` and `received_at` only, and
`actor_token_fp: anonymous`. A verified assertion that names no subject
(`subject_unresolved`) or has a malformed time (`time_malformed`) is recorded the same way. The
`sub_hash` of another rejected assertion names the subject the assertion states, not the person who
posted it. Each server process writes at most 10 records for rejected assertions whose signature did
not verify, and at most 10 for rejected assertions that did (`time_malformed` among them), in each
hour. The next record it writes counts the ones left out, and those whose write failed, in
`rejections_not_recorded`; until then, and after a restart, that count is not in the log. A
request with no `SAMLResponse`, or one that is not base64, is not recorded.

`POST /v0/seal/{capsule_id}/verify` only verifies and writes no record.

## Summary & next steps

- This document covers the **local, experimental** `nova serve --experimental` HTTP surface —
  a read-first (Layer A) dashboard over capsules on your own machine. The separate
  multi-user `nova server` API is specified in `api/openapi.yaml`.
- **`api/openapi.yaml` is generated from the `nova server` routes** by
  `scripts/gen_openapi.py`; do not edit it by hand. It documents all 78 operations that are
  always mounted (the resource routers under `/v0` plus the `/scim/v2/*` surface). For each
  `/v0` operation it states the status codes, response bodies, error bodies, headers and
  accepted parameters, and `tests/server/test_openapi_matches_server.py` compares them with
  what the running app answers. The `/scim/v2/*` operations are described and compared the
  same way, with the SCIM error body and the `application/scim+json` media type. One group is
  absent: the RFC 8628 device-authorization-grant demo
  trio (`POST /v0/auth/device/code`, `POST /v0/auth/token`, `POST /v0/auth/approve`,
  `src/novafabric/server/routes/auth.py`) is absent from the spec. That's arguably correct
  scoping rather than drift — those three are unauthenticated demo scaffolding mounted only
  when an operator opts in (`config.demo_device_grant`, default `False`; the HS256 tokens
  they issue are never honored by the real verifier) — but flagging it here rather than
  silently dropping it from this note.
- **Usage chargeback export (experimental, ADR-0208 P3):** `GET /v0/usage/export?from=YYYY-MM&to=YYYY-MM&format=csv|ndjson`
  (optional `workspace=` / `org=`) on the `nova server` API streams the same rows as
  `nova server usage export` as an attachment — `text/csv; charset=utf-8; header=present`
  (RFC 4180, formula-injection-safe cells) or `application/x-ndjson`, filename
  `nova-usage-<from>_<to>.<ext>`. Admin/auditor see every workspace; any other principal only
  its membership workspaces (filtered, not 403); a workspace slug used by more than one
  organization is shown to admin/auditor only, on this route and on `GET /v0/usage`, because
  usage is counted by slug. Admin/auditor get one row per organization for such a slug. Bad period/format or a range wider than 120
  periods → `400` error envelope (`invalid_period` / `invalid_period_range` /
  `invalid_format`). Over 100,000 rows → `413` (`usage_too_large`), and nothing is exported. Read-only (registry opened `mode=ro`, membership lookup included); a
  locked/unreadable registry → `503` (`usage_store_unavailable`), never an empty 200; not
  audited.
- Requests to `/api/*` require the **session token** as an `Authorization: Bearer <token>`
  header. Since v0.111.0 the `?token=<token>` query parameter is **refused on plain HTTP
  routes** (see [`?token=` is refused on plain HTTP routes](#token-is-refused-on-plain-http-routes)),
  and on the SSE and WebSocket stream routes too, so the secret stays out of
  shell history, proxy logs, and `Referer`. The eight `public` routes are open: `POST` and `DELETE
  /api/session`, the probes `GET /api/health`, `GET /livez`
  and `GET /readyz`, the API docs (`GET /api/docs`, `GET /api/openapi.json`; see [what a caller without a token gets](#what-a-caller-without-a-token-gets)) and the no-dashboard placeholder `GET /` (`/metrics` requires
  the token). The server binds to `127.0.0.1` and rejects
  a `Host` header that is neither a loopback name nor a
  [listed host](cli-reference.md#allowed-hosts).
- Most endpoint tables are **generated** — after any route change a maintainer
  re-runs the generator so this file stays truthful. The generator is a
  maintainer script and is not published, so a contributor
  cannot regenerate this page; note the drift in a PR and it will be regenerated.
  The two experimental sections are hand-maintained. Either way,
  `tests/docs/test_api_reference_matches_routes.py` builds the app as `nova serve`
  does, across its flags, and fails when a `METHOD /path` row names a route that is not
  mounted, a mounted route has no row, a section's `(N)` count is wrong, or a `Scope`
  cell disagrees with `src/novafabric/serve/authz.py`.
- A route existing in the table is not by itself a claim that everything behind it is
  fully shipped — several endpoints are explicitly marked **experimental** inline above
  (e.g. the ADR-0204 content-search `scope` parameter, the ADR-0210 GDPR erasure pair,
  the OTLP ingest endpoint). Everything else is implemented and part of the same
  **experimental**, unversioned `nova serve` surface (see Status at the top), per this
  repo's docs-honesty convention (works today / experimental / planned / future design).

Where to go next:

- **CLI reference** (`docs/cli-reference.md`) — the canonical, offline interface; every
  dashboard view maps to a `nova` command.
- **Developer guide** (`docs/developer-guide.md`) — adding asset types, CLI commands, and
  report formats.
- **`nova serve --help`** — the authoritative, always-current list of server flags.
