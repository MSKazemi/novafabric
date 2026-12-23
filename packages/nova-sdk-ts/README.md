# @novafabric/sdk

> **Status: experimental** — implemented and tested, but the API surface may
> change without notice before 1.0. Versioning tracks the NovaFabric repo and
> the `/v0` REST contract it is generated against (ADR-0194).

Official TypeScript client for the NovaFabric `/v0` REST API. A thin,
generated-plus-handwritten client: request/response **types are generated**
from `api/openapi.yaml` (the single source of truth), the **runtime is
handwritten** on native `fetch` — Node >= 18 and modern browsers.

**Zero runtime dependencies.** `package.json` `dependencies` is empty by
design and asserted by test.

## What it covers

- `getCapsule(runId)` / `listCapsules({limit, cursor})` — run capsule read + list
- `iterateCapsules({limit})` — async iterator that lazily walks `next_cursor` pages
- `getAsset(id)` / `listAssets({limit, cursor, asset_type, status})` — registry read + list
- `submitScore(runId, score)` — submit an externally-computed evaluation into
  the capsule's append-only `scores.jsonl` (`POST /capsules/{run_id}/scores`,
  ADR-0119). Typed request/response; a `200` idempotent replay returns the
  stored record with `idempotent_replay: true` (inspect `meta.status` or that
  flag to distinguish it from a `201`)
- `exportEvidence(request)` / `getEvidenceBundle(bundleId)` /
  `downloadEvidenceBundle(bundleId)` — build a signed Evidence Bundle ZIP
  (`POST /evidence`, `202`), poll its metadata (`GET /evidence/{bundle_id}`),
  and fetch the ZIP as a `Uint8Array` (`GET /evidence/{bundle_id}/download`).
  Typed against `EvidenceExportRequest` / `BundleSummary`
- `otlpTraceEndpoint()` — configuration helper (ADR-0177): returns
  `{ url, headers }` for pointing an existing OTel JS exporter at the OTLP ingest
  of `nova serve` (`/api/otlp/v1/traces`). `nova server`, which serves `/v0`, has
  no such route: pass `{ url, token }` of the `nova serve` instance (see *Usage*).
  It does NOT encode or send OTLP — **you bring your own exporter**
- Auth: static bearer token **or** an async token-provider callback
  (`() => Promise<string>`) so your app owns refresh against its IdP
- Typed `NovaFabricApiError` mapped from the standard error envelope
  (`{"error": {"code", "message", "details?"}}`). A `{"detail": ...}` answer (a
  `422` such as `limit` above 500, or an unknown route) has code `unknown_error`,
  with the reason in `message` and `details.detail`
- Retry of a request the server turned away before running it (see *Retries*)
- A redirect is never followed: it throws `NovaFabricApiError` (in a browser with
  `status` 0, which hides the real one)
- `iterateCapsules` throws code `pagination_loop` if the server repeats a cursor
- Optional deadline and `AbortSignal` (see *Timeouts and abort*)
- RFC 9745 `Deprecation` / RFC 8594 `Sunset` header surfacing (ADR-0188):
  exposed on every result's `meta` and warned via `console.warn` once per
  process per endpoint

## What it deliberately does NOT do

- **No agent framework** — no orchestration, prompt management, run wrappers,
  or capture; NovaFabric explicitly does not compete with agent frameworks
  (an internal non-goals record)
- **No OIDC flows** — identity acquisition belongs to the host application;
  the SDK only attaches the bearer token you give it
- **No telemetry** — no version checks, no analytics, no network calls other
  than the API requests you invoke (asserted by test)
- **No default base URL** — private deployments are the norm; the constructor
  requires `baseUrl` and omitting it is a compile-time and runtime error

The `/v0` surface the client covers is capsules, assets, scores, and evidence
bundles; further server surfaces are added as they stabilize.

## Retries

One answer is retried: a `503` with the header `X-Nova-Admission: busy`, which
`nova server` sets when it had no room for the request body and no handler saw
the request, so a `submitScore` or `exportEvidence` is safe to send again.

- At most 3 tries; `busyMaxAttempts` lowers that, and `1` switches it off.
- The wait is the `Retry-After` time (capped 30 s) plus jitter; without a usable
  value, a jittered backoff of up to 0.5 s, then up to 1 s.
- After the last try the client throws `ServerBusyError`, a
  `NovaFabricApiError` with `attempts`.

Every `NovaFabricApiError` has `retryAfter`: the answer's `Retry-After` in seconds,
or `undefined`. A `503` with code `stream_busy` (a score stream another writer
holds) carries it; the SDK does not retry that one, so the wait is yours.

Nothing else is retried: not an unmarked `503`, not a network failure, and not a
`429`. A browser calling a server on another origin sees the header only if that
origin's CORS setup lists `X-Nova-Admission` and `Retry-After` in
`Access-Control-Expose-Headers`; without it there is no retry and `retryAfter`
is `undefined`.

## Timeouts and abort

A call has no deadline unless you set one, for the client or per call:

```ts
const client = new NovaFabricClient({ baseUrl, timeoutMs: 10_000 });

const controller = new AbortController();
await client.getCapsule(runId, { signal: controller.signal, timeoutMs: 2_000 });
```

`RequestOptions` is the last argument of every method that sends a request. The
deadline covers the whole call: the token provider, each try, the waits between
tries and reading the body. Past it the call rejects with a `DOMException` named
`TimeoutError`; an aborted `signal` rejects it with `signal.reason`. A `POST` that
was already sent may still take effect on the server.

## Module formats

The package ships **dual ESM + CommonJS** builds from one TypeScript source,
with per-condition type declarations so both resolution modes get
correctly-flavoured `.d.ts`:

| Consumer | Entry | Types |
|---|---|---|
| `import` (ESM) | `dist/index.js` | `dist/index.d.ts` |
| `require` (CJS) | `dist/cjs/index.js` | `dist/cjs/index.d.ts` |

Still zero runtime dependencies and no bundler: the CJS half is a second
`tsc` pass plus a nested `dist/cjs/package.json` declaring
`{"type":"commonjs"}`, which scopes the override away from the root
`"type": "module"`. A real `require()` of the built output is exercised by
`npm run test:cjs` and in CI — not merely asserted about the `exports` map,
since a test runner's own resolver can mask a genuine `require()` failure.

## Usage

```ts
import { NovaFabricClient, NovaFabricApiError } from "@novafabric/sdk";

const client = new NovaFabricClient({
  baseUrl: "https://nova.example.com/v0", // required — include the /v0 prefix
  token: async () => myIdp.getAccessToken(), // or a static string
});
```

Or from CommonJS:

```js
const { NovaFabricClient } = require("@novafabric/sdk");

const { data: capsule, meta } = await client.getCapsule("run-01H...");
if (meta.deprecation) {
  // RFC 9745 header, also console.warn'ed once per process per endpoint
}

for await (const summary of client.iterateCapsules({ limit: 100 })) {
  console.log(summary.run_id, summary.status);
}

try {
  await client.getAsset("00000000-0000-0000-0000-000000000000");
} catch (err) {
  if (err instanceof NovaFabricApiError) {
    console.error(err.status, err.code, err.message);
  }
}

// Submit an externally-computed score (append-only; ADR-0119).
const { data, meta } = await client.submitScore("run-01H...", {
  name: "faithfulness",
  value: 0.92,
  value_type: "numeric",
  source: "judge",
  evaluator_id: "eval-01H",
  subject: "sha256:...",
  subject_kind: "capsule",
  eval_card_digest: "sha256:...",
});
if (meta.status === 200) {
  // idempotent replay — identical body already present; data.idempotent_replay is true
}

// Build a signed Evidence Bundle, wait for it, then download the ZIP bytes.
const { data: bundle } = await client.exportEvidence({
  run_id: "run-01H...",
  allow_unsafe_skips: false,
});
const { data: zipBytes } = await client.downloadEvidenceBundle(bundle.bundle_id);
// zipBytes is a Uint8Array — write it to disk, or wrap it in a Blob in the browser.

// Point YOUR OWN OTel exporter at the OTLP ingest of `nova serve` (ADR-0177).
// The SDK returns the URL + auth headers; it does not encode/send OTLP.
// `serveToken` is that instance's token, not the /v0 one.
const { url, headers } = await client.otlpTraceEndpoint({
  url: "https://serve.example.com",
  token: serveToken,
});
// import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-http";
// const exporter = new OTLPTraceExporter({ url, headers });
```

## Development

```bash
npm install
npm run lint          # tsc --noEmit (strict)
npm test              # vitest, mocked fetch — no network
npm run generate:types  # regenerate src/types.gen.ts from ../../api/openapi.yaml
npm run check:drift   # fails if types.gen.ts is out of sync with the YAML
npm run build         # emit dist/ (ESM + d.ts)
```

`src/types.gen.ts` is committed; `npm run check:drift` regenerates to a temp
file and diffs, so any change to `api/openapi.yaml` without a matching
regeneration fails the gate. Generation runs through
`scripts/generate-types.mjs` rather than the bare `openapi-typescript` CLI so
the spec can be loaded and generated programmatically; the script no longer
patches the document on the way through.

`api/openapi.yaml` is itself generated from the server app
(`scripts/gen_openapi.py`), so the chain is **server → spec → types** and the
server is authoritative. Response schemas are *declared* on the routes rather
than bound to them, which is why the generated types name real shapes without
the server filtering any response body (`ADR-0227` — see the
[decision ledger](../../docs/decisions.md)).

Two types are derived from operations rather than from `components.schemas`:
`EvidenceExportRequest` and `ScoreSubmission` are request bodies, which the spec
describes inline on the operation, and `PaginationMeta`, whose fields the server
inherits into each list schema and therefore sends flat.

These gates run in CI as the `sdk-ts` job of `.github/workflows/ci.yml`, on every
pull request, and the required check `ci-ok` waits for it (so a contract change that
skips regeneration cannot merge). The job does **not** publish —
publication to npm is manual and happens from the public repo only, in lockstep
with the release tags (ADR-0194 D5).

## License

Apache-2.0 — see [LICENSE](./LICENSE).
