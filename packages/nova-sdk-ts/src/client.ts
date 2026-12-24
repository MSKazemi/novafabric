/**
 * NovaFabric TypeScript SDK — handwritten runtime client (ADR-0194).
 *
 * Thin typed wrapper over native `fetch` for the /v0 REST surface described
 * by api/openapi.yaml. Zero runtime dependencies. No default base URL, no
 * telemetry, no requests other than the ones the caller invokes.
 */
import type { components, operations } from "./types.gen.js";

// ---------------------------------------------------------------------------
// Re-exported contract types (generated from api/openapi.yaml)
// ---------------------------------------------------------------------------

export type ErrorDetail = components["schemas"]["ErrorDetail"];
export type ErrorEnvelope = components["schemas"]["ErrorEnvelope"];
/**
 * The cursor-pagination envelope every list response carries.
 *
 * Derived from a list response rather than named directly: the server's
 * pagination fields are inherited into each list schema, so they arrive on the
 * wire flat rather than as a referenced `PaginationMeta` component. Deriving it
 * keeps this type honest — it cannot drift from the shape the server actually
 * sends. `total` is optional because keyset pages omit it (ADR-0206).
 */
export type PaginationMeta = Omit<
  components["schemas"]["CapsuleListResponse"],
  "items"
>;
export type AssetType = components["schemas"]["AssetType"];
export type AssetStatus = components["schemas"]["AssetStatus"];
export type AssetSummary = components["schemas"]["AssetSummary"];
export type AssetDetail = components["schemas"]["AssetDetail"];
export type AssetListResponse = components["schemas"]["AssetListResponse"];
export type CapsuleSummary = components["schemas"]["CapsuleSummary"];
/** A problem the server found while reading a capsule, sent with `seal_invalid`. */
export type CapsuleFinding = components["schemas"]["CapsuleFinding"];
export type CapsuleDetail = components["schemas"]["CapsuleDetail"];
export type CapsuleListResponse = components["schemas"]["CapsuleListResponse"];
/**
 * Request body for `exportEvidence` — the capsule to seal into an Evidence
 * Bundle. Derived from the operation, matching `ScoreSubmission` below: request
 * bodies are described inline on the operation rather than as shared components,
 * because the routes validate them by hand and the schema documents the body
 * without receiving it (ADR-0227).
 */
export type EvidenceExportRequest =
  operations["exportEvidence"]["requestBody"]["content"]["application/json"];
/** Evidence-bundle metadata returned by `exportEvidence` / `getEvidenceBundle`. */
export type BundleSummary = components["schemas"]["BundleSummary"];

/**
 * Request body for `submitScore` — an externally-computed evaluation record
 * appended to a run capsule's `scores.jsonl` (ADR-0119). Generated from the
 * `submitCapsuleScore` operation in api/openapi.yaml.
 */
export type ScoreSubmission =
  operations["submitCapsuleScore"]["requestBody"]["content"]["application/json"];

/**
 * Body returned when a score is submitted — the stored record plus
 * idempotency/config-binding flags. A `201 Created` appended it; a `200` idempotent
 * replay returns the same shape with `idempotent_replay: true`.
 */
export type ScoreSubmissionResponse =
  operations["submitCapsuleScore"]["responses"][201]["content"]["application/json"];

// ---------------------------------------------------------------------------
// Client options and response metadata
// ---------------------------------------------------------------------------

/** Async token provider — the host application owns refresh (ADR-0194 D2). */
export type TokenProvider = () => Promise<string>;

export interface NovaFabricClientOptions {
  /**
   * Required — there is no default server URL (ADR-0194 D4; private
   * deployments are the norm). Include the versioned prefix, e.g.
   * `https://nova.example.com/v0` (api/openapi.yaml paths are relative to
   * the `/v0` server).
   */
  baseUrl: string;
  /**
   * Static bearer token (OIDC access token or ADR-0018 offline token), or a
   * callback returning one. Sent as `Authorization: Bearer <token>`. The SDK
   * performs no OIDC flows itself.
   */
  token?: string | TokenProvider;
  /** Injectable fetch implementation (tests, polyfills). Defaults to global fetch. */
  fetch?: typeof globalThis.fetch;
  /**
   * Most tries of a request the server turned away before running it (see
   * {@link ServerBusyError}): 3 by default and at most; `1` switches retrying off.
   */
  busyMaxAttempts?: number;
  /**
   * Default deadline of every call, in milliseconds; none when omitted. See
   * {@link RequestOptions.timeoutMs}.
   */
  timeoutMs?: number;
}

/** Per-call limits, the last argument of every method that sends a request. */
export interface RequestOptions {
  /** Aborting it rejects the call with the signal's `reason`. */
  signal?: AbortSignal;
  /**
   * Deadline for the whole call: token provider, every try, the waits between
   * them and the body. Past it the call rejects with a `TimeoutError`. A request
   * already sent may still take effect on the server.
   */
  timeoutMs?: number;
}

/** Per-response metadata surfaced alongside every decoded body. */
export interface ResponseMeta {
  /** HTTP status code. */
  status: number;
  /** RFC 9745 `Deprecation` header value, verbatim, when the server sent one (ADR-0188). */
  deprecation?: string;
  /** RFC 8594 `Sunset` header value, verbatim, when the server sent one (ADR-0188). */
  sunset?: string;
}

/** Decoded body plus response metadata (deprecation/sunset surfacing). */
export interface ApiResult<T> {
  data: T;
  meta: ResponseMeta;
}

/**
 * Coordinates for pointing an existing OTel JS trace exporter at the
 * deployment's OTLP ingest (ADR-0177 / ADR-0098). The SDK does NOT implement an
 * OTLP encoder — you bring your own exporter (`@opentelemetry/exporter-trace-otlp-http`)
 * and feed it these values. See `otlpTraceEndpoint`.
 */
export interface OtlpEndpoint {
  /** Absolute URL of the OTLP/HTTP traces endpoint (`.../api/otlp/v1/traces`). */
  url: string;
  /**
   * Headers to attach — carries `Authorization: Bearer <token>` when the client
   * was constructed with a token (empty object otherwise). The exporter sets its
   * own `Content-Type` (OTLP/JSON or OTLP/protobuf); the SDK does not.
   */
  headers: Record<string, string>;
}

/** Where an OTLP ingest runs when it is not the host behind `baseUrl`. */
export interface OtlpServeTarget {
  /** Root URL of the `nova serve` instance, without `/api` or `/v0`. */
  url: string;
  /** That instance's own token; the client's `/v0` token is never sent to it. */
  token?: string | TokenProvider;
}

// ---------------------------------------------------------------------------
// Error type
// ---------------------------------------------------------------------------

/**
 * Typed error thrown for every non-2xx response, mapped from the standard
 * error envelope (`{"error": {"code", "message", "details?"}}`). Falls back
 * to code `"unknown_error"` when the body is not a valid envelope; a
 * framework `{"detail": ...}` body still supplies the message and
 * `details.detail`.
 */
export class NovaFabricApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: Record<string, unknown> | undefined;
  readonly meta: ResponseMeta;
  /** Seconds the answer's `Retry-After` asked the caller to wait, when it did. */
  readonly retryAfter: number | undefined;

  constructor(args: {
    status: number;
    code: string;
    message: string;
    details?: Record<string, unknown> | undefined;
    meta: ResponseMeta;
    retryAfter?: number | undefined;
  }) {
    super(args.message);
    this.name = "NovaFabricApiError";
    this.status = args.status;
    this.code = args.code;
    this.details = args.details;
    this.meta = args.meta;
    this.retryAfter = args.retryAfter;
  }
}

/**
 * A `503` the server marked as given before any handler saw the request, so that
 * sending it again is safe. Thrown once the client has stopped retrying.
 */
export class ServerBusyError extends NovaFabricApiError {
  /** How often the client sent the request. */
  readonly attempts: number;

  constructor(refusal: NovaFabricApiError, attempts: number) {
    super(refusal);
    this.name = "ServerBusyError";
    this.attempts = attempts;
  }
}

/**
 * The `detail` of a body the web framework answered itself (a 422 for a query
 * parameter out of range, a 404 for an unknown route), which is not the error
 * envelope. A 422 item echoes the rejected input, so only the location, message
 * and type are kept: errors get logged.
 */
function frameworkDetail(
  body: unknown,
): { text: string; detail: unknown } | undefined {
  if (typeof body !== "object" || body === null || !("detail" in body)) {
    return undefined;
  }
  const { detail } = body as { detail: unknown };
  if (typeof detail === "string") return { text: detail, detail };
  if (!Array.isArray(detail)) return undefined;
  const items: { loc: unknown[]; msg: string; type: unknown }[] = [];
  for (const item of detail as unknown[]) {
    if (typeof item !== "object" || item === null) continue;
    const { loc, msg, type } = item as Record<string, unknown>;
    if (typeof msg !== "string") continue;
    items.push({ loc: Array.isArray(loc) ? loc : [], msg, type });
  }
  if (items.length === 0) return undefined;
  const text = items
    .map(({ loc, msg }) => (loc.length > 0 ? `${loc.join(".")}: ${msg}` : msg))
    .join("; ");
  return { text, detail: items };
}

// ---------------------------------------------------------------------------
// Retrying a refused request
// ---------------------------------------------------------------------------

const BUSY_MAX_ATTEMPTS = 3;
const BACKOFF_BASE_S = 0.5;
const RETRY_AFTER_CAP_S = 30;
/** The start and the clock time of an HTTP-date; `Date.parse` alone is lenient. */
const HTTP_DATE = /^[A-Za-z]{3,9},? .*\d\d:\d\d:\d\d/;

/** Whether the server says that no handler saw the request. */
function isAdmissionBusy(response: Response): boolean {
  return (
    response.status === 503 && response.headers.get("x-nova-admission") === "busy"
  );
}

/** `Retry-After` in seconds, not below 0; `undefined` when unusable. */
function parseRetryAfter(value: string | null): number | undefined {
  const text = value?.trim() ?? "";
  let seconds: number;
  if (/^-?\d+(\.\d+)?$/.test(text)) seconds = Number(text);
  else if (HTTP_DATE.test(text)) seconds = (Date.parse(text) - Date.now()) / 1000;
  else return undefined;
  if (!Number.isFinite(seconds)) return undefined;
  return Math.max(0, seconds);
}

/**
 * Wait before try `retry + 2`. `Retry-After` is the least the server asked for,
 * up to 30 s; full jitter adds to it, so that callers turned away together do
 * not all come back together.
 */
function busyDelayMs(retry: number, retryAfter: number | undefined): number {
  const jitter = Math.random() * BACKOFF_BASE_S * 2 ** retry;
  return (Math.min(RETRY_AFTER_CAP_S, retryAfter ?? 0) + jitter) * 1000;
}

// ---------------------------------------------------------------------------
// Deadline and abort
// ---------------------------------------------------------------------------

/** The longest delay `setTimeout` keeps; a longer one fires at once. */
const TIMEOUT_MAX_MS = 2_147_483_647;

function checkTimeout(timeoutMs: number | undefined): number | undefined {
  if (timeoutMs === undefined) return undefined;
  if (timeoutMs > 0 && timeoutMs <= TIMEOUT_MAX_MS) return timeoutMs;
  throw new TypeError(
    `timeoutMs must be above 0 and at most ${TIMEOUT_MAX_MS}, got ${timeoutMs}`,
  );
}

/** A wait that an abort ends, so that its timer does not outlive the call. */
function sleep(ms: number, signal: AbortSignal | undefined): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(signal.reason);
      return;
    }
    const onAbort = (): void => {
      clearTimeout(timer);
      reject(signal?.reason);
    };
    signal?.addEventListener("abort", onAbort, { once: true });
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
  });
}

/**
 * Run `work` under the caller's signal and deadline. It is raced against the
 * abort rather than left to `fetch`, which covers neither the token provider nor
 * an injected fetch that ignores the signal. `AbortSignal.any` needs Node 20.
 */
async function bounded<T>(
  signal: AbortSignal | undefined,
  timeoutMs: number | undefined,
  work: (signal: AbortSignal | undefined) => Promise<T>,
): Promise<T> {
  if (signal === undefined && timeoutMs === undefined) return work(undefined);
  signal?.throwIfAborted();
  const controller = new AbortController();
  const forward = (): void => controller.abort(signal?.reason);
  signal?.addEventListener("abort", forward, { once: true });
  const timer =
    timeoutMs === undefined
      ? undefined
      : setTimeout(() => {
          const text = `NovaFabric request timed out after ${timeoutMs} ms`;
          controller.abort(new DOMException(text, "TimeoutError"));
        }, timeoutMs);
  const aborted = new Promise<never>((_resolve, reject) => {
    controller.signal.addEventListener("abort", () => reject(controller.signal.reason), {
      once: true,
    });
  });
  try {
    return await Promise.race([work(controller.signal), aborted]);
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", forward);
  }
}

// ---------------------------------------------------------------------------
// Deprecation warn-once registry (per process, per endpoint)
// ---------------------------------------------------------------------------

const warnedEndpoints = new Set<string>();

/** Test helper: clear the process-wide deprecation warn-once registry. */
export function resetDeprecationWarnings(): void {
  warnedEndpoints.clear();
}

function surfaceDeprecation(endpoint: string, meta: ResponseMeta): void {
  if (meta.deprecation === undefined && meta.sunset === undefined) return;
  if (warnedEndpoints.has(endpoint)) return;
  warnedEndpoints.add(endpoint);
  const parts = [`NovaFabric SDK: endpoint ${endpoint} is deprecated`];
  if (meta.deprecation !== undefined) parts.push(`Deprecation: ${meta.deprecation}`);
  if (meta.sunset !== undefined) parts.push(`Sunset: ${meta.sunset}`);
  parts.push("See the API deprecation register (ADR-0188).");
  console.warn(parts.join(" — "));
}

// ---------------------------------------------------------------------------
// Parameter shapes
// ---------------------------------------------------------------------------

export interface ListCapsulesParams {
  /** Max items per page (server default 50, max 500). */
  limit?: number;
  /** Opaque cursor from a previous page's `next_cursor`. */
  cursor?: string;
}

export interface ListAssetsParams {
  limit?: number;
  cursor?: string;
  asset_type?: AssetType;
  status?: AssetStatus;
}

type QueryValue = string | number | undefined;

interface SendOptions {
  query?: Record<string, QueryValue>;
  body?: unknown;
  options?: RequestOptions | undefined;
}

// ---------------------------------------------------------------------------
// Client
// ---------------------------------------------------------------------------

/**
 * `url` without its trailing `/` characters. A loop rather than `/\/+$/`: that
 * regex retries from every `/` in a long run that is not at the end, which is
 * quadratic in the run's length.
 */
function stripTrailingSlashes(url: string): string {
  let end = url.length;
  while (end > 0 && url.charCodeAt(end - 1) === 0x2f) end -= 1;
  return url.slice(0, end);
}

export class NovaFabricClient {
  private readonly baseUrl: string;
  private readonly token: string | TokenProvider | undefined;
  private readonly fetchImpl: typeof globalThis.fetch;
  private readonly busyMaxAttempts: number;
  private readonly timeoutMs: number | undefined;

  constructor(options: NovaFabricClientOptions) {
    if (typeof options?.baseUrl !== "string" || options.baseUrl.length === 0) {
      throw new TypeError(
        "NovaFabricClient requires a baseUrl (there is no default server URL). " +
          'Example: new NovaFabricClient({ baseUrl: "https://nova.example.com/v0" })',
      );
    }
    this.baseUrl = stripTrailingSlashes(options.baseUrl);
    this.token = options.token;
    // Bind to preserve `this` for the global fetch in browsers.
    this.fetchImpl = options.fetch ?? globalThis.fetch.bind(globalThis);
    const attempts = options.busyMaxAttempts ?? BUSY_MAX_ATTEMPTS;
    // `>= 1` is false for NaN, which then means no retry.
    this.busyMaxAttempts =
      attempts >= 1 ? Math.min(Math.floor(attempts), BUSY_MAX_ATTEMPTS) : 1;
    this.timeoutMs = checkTimeout(options.timeoutMs);
  }

  // ------------------------------ capsules -------------------------------

  /** GET /capsules/{run_id} — capsule detail by run ID. */
  async getCapsule(
    runId: string,
    options?: RequestOptions,
  ): Promise<ApiResult<CapsuleDetail>> {
    return this.request<CapsuleDetail>(
      "GET",
      `/capsules/${encodeURIComponent(runId)}`,
      "GET /capsules/{run_id}",
      { options },
    );
  }

  /** GET /capsules — one page of capsule summaries (cursor pagination). */
  async listCapsules(
    params: ListCapsulesParams = {},
    options?: RequestOptions,
  ): Promise<ApiResult<CapsuleListResponse>> {
    return this.request<CapsuleListResponse>("GET", "/capsules", "GET /capsules", {
      query: { limit: params.limit, cursor: params.cursor },
      options,
    });
  }

  /**
   * Async iterator over ALL capsules, walking `next_cursor` pages lazily.
   * Each page is fetched only as iteration reaches it. `timeoutMs` limits each
   * page on its own; `signal` ends the walk.
   *
   * A server that repeats a cursor ends the walk with code `pagination_loop`,
   * after that page's items have been yielded.
   */
  async *iterateCapsules(
    params: ListCapsulesParams = {},
    options?: RequestOptions,
  ): AsyncGenerator<CapsuleSummary, void, undefined> {
    let cursor = params.cursor;
    const seen = new Set<string>();
    for (;;) {
      const pageParams: ListCapsulesParams = {};
      if (params.limit !== undefined) pageParams.limit = params.limit;
      if (cursor !== undefined) pageParams.cursor = cursor;
      const { data, meta } = await this.listCapsules(pageParams, options);
      for (const item of data.items) yield item;
      // An empty cursor is the end too: sending it would restart the listing.
      if (!data.next_cursor) return;
      cursor = data.next_cursor;
      if (seen.has(cursor)) {
        throw new NovaFabricApiError({
          status: meta.status,
          code: "pagination_loop",
          message: "the server repeated a pagination cursor; stopped iterating",
          meta,
        });
      }
      seen.add(cursor);
    }
  }

  // ------------------------------- assets --------------------------------

  /** GET /assets/{id} — asset detail by registry UUID. */
  async getAsset(
    id: string,
    options?: RequestOptions,
  ): Promise<ApiResult<AssetDetail>> {
    return this.request<AssetDetail>(
      "GET",
      `/assets/${encodeURIComponent(id)}`,
      "GET /assets/{id}",
      { options },
    );
  }

  /** GET /assets — one page of asset summaries (cursor pagination). */
  async listAssets(
    params: ListAssetsParams = {},
    options?: RequestOptions,
  ): Promise<ApiResult<AssetListResponse>> {
    return this.request<AssetListResponse>("GET", "/assets", "GET /assets", {
      query: {
        limit: params.limit,
        cursor: params.cursor,
        asset_type: params.asset_type,
        status: params.status,
      },
      options,
    });
  }

  // ------------------------------- scores --------------------------------

  /**
   * POST /capsules/{run_id}/scores — submit an externally-computed score into
   * the capsule's append-only `scores.jsonl` (ADR-0119; requires the
   * `scores:write` capability). Append-only and fail-closed: a correction is a
   * new record whose `supersedes` names a prior `score_id`.
   *
   * Returns the stored record (`ApiResult<ScoreSubmissionResponse>`) on a
   * `201 Created`. On a `200` idempotent replay (an identical body for a
   * `score_id` already present) the server appends no second line and returns
   * the same body with `idempotent_replay: true`; inspect `meta.status` or that
   * flag to distinguish. `data` is `null` only if a server sent an empty body.
   */
  async submitScore(
    runId: string,
    score: ScoreSubmission,
    options?: RequestOptions,
  ): Promise<ApiResult<ScoreSubmissionResponse | null>> {
    return this.send(
      "POST",
      `/capsules/${encodeURIComponent(runId)}/scores`,
      "POST /capsules/{run_id}/scores",
      { body: score, options },
      // 201 = the appended score record; 200 = an idempotent replay with the stored
      // record (review go-collector-ts-packages-12: the body was discarded and, under
      // undici, left unread, holding the connection). Read it either way.
      async (response) => {
        const text = await response.text();
        return text.trim() ? (JSON.parse(text) as ScoreSubmissionResponse) : null;
      },
    );
  }

  // ------------------------------ evidence -------------------------------

  /**
   * POST /evidence — build a signed Evidence Bundle ZIP from a capsule
   * (ADR-0004; requires the `writer` role). Returns `202 Accepted` with the
   * {@link BundleSummary}; poll {@link getEvidenceBundle} until the bundle is
   * ready, then {@link downloadEvidenceBundle} to fetch the ZIP.
   */
  async exportEvidence(
    request: EvidenceExportRequest,
    options?: RequestOptions,
  ): Promise<ApiResult<BundleSummary>> {
    return this.request<BundleSummary>("POST", "/evidence", "POST /evidence", {
      body: request,
      options,
    });
  }

  /**
   * GET /evidence/{bundle_id} — evidence-bundle metadata by id (requires the
   * `auditor` role). Poll this after {@link exportEvidence} to learn when the
   * bundle is on disk (`bundle_path` set, `size_bytes` > 0).
   */
  async getEvidenceBundle(
    bundleId: string,
    options?: RequestOptions,
  ): Promise<ApiResult<BundleSummary>> {
    return this.request<BundleSummary>(
      "GET",
      `/evidence/${encodeURIComponent(bundleId)}`,
      "GET /evidence/{bundle_id}",
      { options },
    );
  }

  /**
   * GET /evidence/{bundle_id}/download — fetch the Evidence Bundle ZIP as raw
   * bytes (requires the `auditor` role). The body is binary
   * (`application/zip`), so this returns a `Uint8Array` rather than JSON — write
   * it to a file, or re-wrap it in a `Blob` in the browser.
   */
  async downloadEvidenceBundle(
    bundleId: string,
    options?: RequestOptions,
  ): Promise<ApiResult<Uint8Array>> {
    return this.send(
      "GET",
      `/evidence/${encodeURIComponent(bundleId)}/download`,
      "GET /evidence/{bundle_id}/download",
      { options },
      async (response) => new Uint8Array(await response.arrayBuffer()),
    );
  }

  // -------------------------------- OTLP ---------------------------------

  /**
   * Coordinates for pointing an existing OTel JS trace exporter at this
   * deployment's OTLP ingest (ADR-0177 / ADR-0098). Configuration help only —
   * the SDK does NOT encode or send OTLP itself.
   *
   * The ingest is `POST /api/otlp/v1/traces` on `nova serve`, which checks its
   * own token. `nova server` (the `/v0` API) has no such route, so pass `serve`.
   * Without it the URL is `baseUrl` less a trailing `/v0`, with the client's
   * token: right only when that host is `nova serve` itself, or a proxy that
   * routes the path there. The exporter sets its own `Content-Type`.
   *
   * Example (bring your own exporter):
   * ```ts
   * const { url, headers } = await client.otlpTraceEndpoint({
   *   url: "https://serve.example.com",
   *   token: serveToken,
   * });
   * const exporter = new OTLPTraceExporter({ url, headers });
   * ```
   */
  async otlpTraceEndpoint(serve?: OtlpServeTarget): Promise<OtlpEndpoint> {
    const root =
      serve === undefined
        ? this.baseUrl.replace(/\/v0$/, "")
        : stripTrailingSlashes(serve.url);
    const url = `${root}/api/otlp/v1/traces`;
    const headers: Record<string, string> = {};
    const auth = await this.authHeader(
      serve === undefined ? this.token : serve.token,
    );
    if (auth !== undefined) headers["Authorization"] = auth;
    return { url, headers };
  }

  // ------------------------------ internals ------------------------------

  private async authHeader(
    token: string | TokenProvider | undefined,
  ): Promise<string | undefined> {
    if (token === undefined) return undefined;
    const raw = typeof token === "function" ? await token() : token;
    return `Bearer ${raw}`;
  }

  /**
   * Shared request core: builds the URL, applies auth + optional JSON body,
   * surfaces deprecation headers, and throws a typed error on any non-2xx.
   * `decode` reads the body as the caller's contract requires (a JSON page, or
   * an empty idempotent-replay 200), still under the call's deadline.
   *
   * The only retry is of a request the server says no handler saw. The body is
   * a string, so each try sends all of it.
   */
  private async send<T>(
    method: string,
    path: string,
    endpoint: string,
    opts: SendOptions,
    decode: (response: Response) => Promise<T>,
  ): Promise<ApiResult<T>> {
    const timeoutMs = checkTimeout(opts.options?.timeoutMs) ?? this.timeoutMs;
    return bounded(opts.options?.signal, timeoutMs, async (signal) => {
      const { response, meta } = await this.exchange(
        method,
        path,
        endpoint,
        opts,
        signal,
      );
      return { data: await decode(response), meta };
    });
  }

  private async exchange(
    method: string,
    path: string,
    endpoint: string,
    opts: SendOptions,
    signal: AbortSignal | undefined,
  ): Promise<{ response: Response; meta: ResponseMeta }> {
    const search = new URLSearchParams();
    if (opts.query !== undefined) {
      for (const [key, value] of Object.entries(opts.query)) {
        if (value !== undefined) search.set(key, String(value));
      }
    }
    const qs = search.toString();
    const url = `${this.baseUrl}${path}${qs.length > 0 ? `?${qs}` : ""}`;

    const headers = new Headers({ Accept: "application/json" });
    const auth = await this.authHeader(this.token);
    if (auth !== undefined) headers.set("Authorization", auth);

    // Never follow a redirect: a sign-in page would come back as the result
    // (the Python client refuses them too).
    const init: RequestInit = { method, headers, redirect: "manual" };
    if (opts.body !== undefined) {
      headers.set("Content-Type", "application/json");
      init.body = JSON.stringify(opts.body);
    }
    if (signal !== undefined) init.signal = signal;
    // A token that arrives after the call gave up must not still send the request.
    signal?.throwIfAborted();

    let response = await this.fetchImpl(url, init);
    let attempts = 1;
    while (isAdmissionBusy(response) && attempts < this.busyMaxAttempts) {
      const retryAfter = parseRetryAfter(response.headers.get("retry-after"));
      // Read the refusal, or it holds its connection.
      await response.arrayBuffer().catch(() => undefined);
      const delay = busyDelayMs(attempts - 1, retryAfter);
      await sleep(delay, signal);
      response = await this.fetchImpl(url, init);
      attempts += 1;
    }

    const meta: ResponseMeta = { status: response.status };
    const deprecation = response.headers.get("deprecation");
    if (deprecation !== null) meta.deprecation = deprecation;
    const sunset = response.headers.get("sunset");
    if (sunset !== null) meta.sunset = sunset;
    surfaceDeprecation(endpoint, meta);

    if (!response.ok) {
      const error = await this.toApiError(response, meta);
      if (!isAdmissionBusy(response)) throw error;
      throw new ServerBusyError(error, attempts);
    }
    return { response, meta };
  }

  private async request<T>(
    method: string,
    path: string,
    endpoint: string,
    opts: SendOptions = {},
  ): Promise<ApiResult<T>> {
    return this.send(
      method,
      path,
      endpoint,
      opts,
      async (response) => (await response.json()) as T,
    );
  }

  private async toApiError(
    response: Response,
    meta: ResponseMeta,
  ): Promise<NovaFabricApiError> {
    let envelope: ErrorEnvelope | undefined;
    let framework: ReturnType<typeof frameworkDetail>;
    try {
      const body: unknown = await response.json();
      if (
        typeof body === "object" &&
        body !== null &&
        "error" in body &&
        typeof (body as ErrorEnvelope).error === "object" &&
        (body as ErrorEnvelope).error !== null &&
        typeof (body as ErrorEnvelope).error.code === "string" &&
        typeof (body as ErrorEnvelope).error.message === "string"
      ) {
        envelope = body as ErrorEnvelope;
      } else {
        framework = frameworkDetail(body);
      }
    } catch {
      // Non-JSON error body — fall through to the generic error below.
    }
    const retryAfter = parseRetryAfter(response.headers.get("retry-after"));
    if (envelope !== undefined) {
      return new NovaFabricApiError({
        status: response.status,
        code: envelope.error.code,
        message: envelope.error.message,
        details: envelope.error.details,
        meta,
        retryAfter,
      });
    }
    let status = `HTTP ${response.status} ${response.statusText || ""}`.trim();
    // A browser hides a redirect's status and target (`opaqueredirect`, 0).
    const location = response.headers.get("location");
    if (response.type === "opaqueredirect") {
      status = "redirect not followed; check baseUrl";
    } else if (response.status >= 300 && response.status < 400 && location) {
      status += ` (redirect to ${location} not followed; check baseUrl)`;
    }
    return new NovaFabricApiError({
      status: response.status,
      code: "unknown_error",
      message: framework === undefined ? status : `${status}: ${framework.text}`,
      details: framework && { detail: framework.detail },
      meta,
      retryAfter,
    });
  }
}
