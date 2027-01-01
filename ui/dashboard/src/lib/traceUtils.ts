/**
 * Normalisation utilities for raw capsule JSONL data.
 *
 * Raw model-calls.jsonl and tool-calls.jsonl use OTel GenAI semconv key names
 * (e.g. "gen_ai.request.model", "parent_span_id").  These helpers map them to
 * clean typed interfaces consumed by the dashboard components.
 */

// ─── Agent colour palette ─────────────────────────────────────────────────────

const AGENT_PALETTE = [
  '#3b82f6', // blue
  '#10b981', // emerald
  '#f59e0b', // amber
  '#8b5cf6', // violet
  '#ef4444', // red
  '#06b6d4', // cyan
  '#ec4899', // pink
  '#84cc16', // lime
  '#f97316', // orange
  '#a855f7', // purple
];

export function buildAgentColors(agentNames: string[]): Map<string, string> {
  const sorted = [...new Set(agentNames)].sort();
  const map = new Map<string, string>();
  sorted.forEach((name, i) => map.set(name, AGENT_PALETTE[i % AGENT_PALETTE.length]));
  return map;
}

/**
 * An agent's colour for TEXT (its name, its initials). The palette above is one set
 * for both themes and is too pale for text on a light page (1.6:1 at worst), so text
 * takes the hue mixed toward the theme's body-text colour. Dots, borders and tints
 * keep the plain colour. Measured by tests/unit/design-token-contrast.test.ts.
 */
export function agentTextColor(color: string): string {
  return `color-mix(in srgb, ${color} 45%, var(--color-text))`;
}

export function agentInitial(name: string): string {
  const words = name.replace(/_/g, ' ').trim().split(/\s+/);
  if (words.length >= 2) return (words[0][0] + words[1][0]).toUpperCase();
  return (name[0] ?? '?').toUpperCase();
}

// ─── Timestamp helpers ────────────────────────────────────────────────────────

export function parseTs(s: string | undefined): number {
  if (!s) return 0;
  const d = new Date(s);
  return isNaN(d.getTime()) ? 0 : d.getTime();
}

/** A captured `content` as text: providers also send a list of parts or an object. */
function contentText(content: unknown): string {
  if (content === undefined || content === null) return '';
  if (typeof content === 'string') return content;
  const parts = Array.isArray(content) ? content.map(p => (p as { text?: unknown } | null)?.text) : [];
  return parts.length > 0 && parts.every(t => typeof t === 'string') ? parts.join('\n') : JSON.stringify(content) ?? '';
}

// ─── Agent inference from system prompt ──────────────────────────────────────

export function inferAgentFromMessages(
  messages: Array<{ role: string; content: string }>,
): string | undefined {
  const sys = contentText(messages.find(m => m?.role === 'system')?.content);
  if (!sys) return undefined;

  // "You are the Mission Commander for …" → "mission_commander"
  // "You are the Kubernetes Sentinel…"   → "kubernetes_sentinel"
  const m = sys.match(/[Yy]ou are(?: the)?\s+([\w][\w ]*?)(?:\s+for|\s+agent|\.|,|\n|$)/);
  if (m) {
    return m[1].trim().toLowerCase().replace(/\s+/g, '_');
  }
  return undefined;
}

// ─── Normalized types ─────────────────────────────────────────────────────────

export interface NormalizedModelCall {
  id: string;
  parentSpanId: string;
  startedAt: string;
  startedMs: number;        // parsed epoch ms
  durationMs: number;
  status: string;           // success | error | timeout | denied | partial

  system: string;           // gen_ai.system  (openai, anthropic, ollama, …)
  model: string;            // gen_ai.request.model
  operation: string;        // gen_ai.operation.name

  messages: Array<{ role: string; content: string }>;
  temperature?: number;
  maxTokens?: number;

  finishReason?: string;
  completionPreview?: string; // first 500 characters
  /** Length of the whole completion. */
  completionChars: number;

  inputTokens?: number;
  outputTokens?: number;

  cacheHit?: boolean;
  cacheKind?: string;

  agent?: string;           // nova.agent.id or inferred from system prompt
  phase?: string;           // nova.phase (if present)

  raw: Record<string, unknown>;
}

export interface NormalizedToolCall {
  id: string;
  parentSpanId: string;
  agentCallId?: string;     // links to model call that triggered this tool
  startedAt: string;
  startedMs: number;
  durationMs: number;
  status: string;           // success | error | timeout | denied

  toolName: string;
  toolVersion?: string;
  transport?: string;       // mcp | http | grpc | shell | python | filesystem

  /** undefined: the record does not say, which is unknown, not "no". */
  mutates: boolean | undefined;
  mutationClass?: string;

  arguments?: Record<string, unknown>;
  resultText?: string;      // extracted text preview (first 500 chars of the first part)
  /** Length of the whole first part, and how many parts the result has. */
  resultChars: number;
  resultParts: number;
  resultError: boolean;

  mcpServerName?: string;

  agent?: string;           // nova.agent.id

  raw: Record<string, unknown>;
}

/**
 * A model call's token count, or undefined when it was not reported.
 *
 * The rule of `measured_tokens` in `cost/pricing_catalog.py`: capture leaves out the
 * field of a count the provider did not send. Older versions wrote 0 there, and
 * `nova.usage` holds only the counts that were sent, so a 0 it does not state is unknown.
 * A record without the block is from an older version still and is shown as recorded.
 */
export function measuredTokens(
  raw: Record<string, unknown>,
  name: 'input_tokens' | 'output_tokens',
): number | undefined {
  const count = (v: unknown) => (typeof v === 'number' ? v : undefined);
  const recorded = count(raw[`gen_ai.usage.${name}`]);
  const usage = raw['nova.usage'];
  if (recorded || !usage || typeof usage !== 'object') return recorded;
  const block = usage as Record<string, unknown>;
  const stated = count(block[name]);
  if (stated !== undefined || name === 'input_tokens') return stated;
  // An embeddings reply has no output: its total is its input.
  const total = count(block.total_tokens);
  return total !== undefined && total === count(block.input_tokens) ? 0 : undefined;
}

// ─── Normalisers ──────────────────────────────────────────────────────────────

/**
 * A record is read from a file anyone can write, so a field may hold anything. Only a plain
 * value is taken: drawing an object throws and takes the whole view with it.
 */
export function plainText(v: unknown): string | undefined {
  return typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean' ? String(v) : undefined;
}

const plainNumber = (v: unknown) => (typeof v === 'number' ? v : undefined);

export function normalizeModelCall(raw: Record<string, unknown>): NormalizedModelCall {
  const g = (k: string) => raw[k];
  const s = (k: string) => plainText(raw[k]);

  const list = (k: string) => (Array.isArray(g(k)) ? (g(k) as unknown[]).filter(v => !!v && typeof v === 'object') : []);
  const messages = list('gen_ai.request.messages') as Array<{ role: string; content: string }>;
  const choices = list('gen_ai.response.choices') as Array<{
    finish_reason?: string;
    message?: { content?: unknown };
  }>;

  const finishReason = plainText(choices[0]?.finish_reason);
  const completionText = contentText(choices[0]?.message?.content);

  const cache = g('nova.cache') as { hit?: boolean; kind?: string } | undefined;

  const agentExplicit = s('nova.agent.id');
  const agent = agentExplicit ?? inferAgentFromMessages(messages);

  const startedAt = s('started_at') ?? '';

  return {
    id: s('model_call_id') ?? '',
    parentSpanId: s('parent_span_id') ?? '',
    startedAt,
    startedMs: parseTs(startedAt),
    durationMs: plainNumber(g('duration_ms')) ?? 0,
    status: s('status') ?? 'unknown',
    system: s('gen_ai.system') ?? '',
    model: s('gen_ai.request.model') ?? 'LLM call',
    operation: s('gen_ai.operation.name') ?? 'chat',
    messages,
    temperature: plainNumber(g('gen_ai.request.temperature')),
    maxTokens: plainNumber(g('gen_ai.request.max_tokens')),
    finishReason,
    completionPreview: completionText ? completionText.slice(0, 500) : undefined,
    completionChars: completionText.length,
    inputTokens: measuredTokens(raw, 'input_tokens'),
    outputTokens: measuredTokens(raw, 'output_tokens'),
    cacheHit: cache?.hit,
    cacheKind: plainText(cache?.kind),
    agent,
    phase: s('nova.phase'),
    raw,
  };
}

export function normalizeToolCall(raw: Record<string, unknown>): NormalizedToolCall {
  const g = (k: string) => raw[k];
  const s = (k: string) => plainText(raw[k]);

  // MCP result shape: { content: [{type, text}], isError: bool }
  const result = g('result') as
    | { content?: Array<{ type: string; text: string }>; isError?: boolean }
    | string
    | undefined;

  let resultText: string | undefined;
  let resultChars = 0;
  let resultParts = 0;
  let resultError = false;

  if (result && typeof result === 'object') {
    const content = (result as { content?: Array<{ type: string; text: string }> }).content;
    if (Array.isArray(content) && content.length > 0) {
      const text = String(content[0]?.text ?? '');
      resultText = text.slice(0, 500);
      resultChars = text.length;
      resultParts = content.length;
    }
    resultError = (result as { isError?: boolean }).isError ?? false;
  } else if (typeof result === 'string') {
    resultText = result.slice(0, 500);
    resultChars = result.length;
    resultParts = 1;
  }

  const mcp = g('mcp') as { server_name?: string } | undefined;
  const agentCallId = s('agent_call_id');
  const startedAt = s('started_at') ?? '';

  return {
    id: s('tool_call_id') ?? '',
    parentSpanId: s('parent_span_id') ?? '',
    agentCallId,
    startedAt,
    startedMs: parseTs(startedAt),
    durationMs: plainNumber(g('duration_ms')) ?? 0,
    status: s('status') ?? 'unknown',
    toolName: s('tool_name') ?? 'tool',
    toolVersion: s('tool_version'),
    transport: s('transport'),
    mutates: typeof g('mutates') === 'boolean' ? (g('mutates') as boolean) : undefined,
    mutationClass: s('mutation_class'),
    arguments: g('arguments') as Record<string, unknown> | undefined,
    resultText,
    resultChars,
    resultParts,
    resultError,
    mcpServerName: plainText(mcp?.server_name),
    agent: s('nova.agent.id'),
    raw,
  };
}

// ─── Agent propagation from model calls to tool calls ────────────────────────

/**
 * For tool calls that have no nova.agent.id, propagate agent from the model
 * call that triggered them (via agent_call_id).
 */
export function propagateAgents(
  modelCalls: NormalizedModelCall[],
  toolCalls: NormalizedToolCall[],
): void {
  const modelById = new Map(modelCalls.map(m => [m.id, m]));
  for (const tc of toolCalls) {
    if (!tc.agent && tc.agentCallId) {
      const mc = modelById.get(tc.agentCallId);
      if (mc?.agent) tc.agent = mc.agent;
    }
  }
}

// ─── Span utilities ───────────────────────────────────────────────────────────

export interface RawSpan {
  span_id?: string;
  parent_span_id?: string;
  name?: string;
  duration_ms?: number;
  started_at?: string;
  finished_at?: string;
  kind?: string;
  status?: string | { code?: string; message?: string };
  attributes?: Record<string, unknown>;
}

/**
 * Returns a map span_id → agentName for every span in the tree.
 * Prefers nova.agent.id attribute; falls back to the name of the nearest
 * non-root ancestor.
 */
export function buildSpanAgentMap(spans: RawSpan[]): Map<string, string> {
  const root = spans.find(s => !s.parent_span_id);
  if (!root?.span_id) return new Map();
  const rootId = root.span_id;

  const parentOf = new Map<string, string>();
  const nameOf = new Map<string, string>();
  const agentAttr = new Map<string, string>();

  for (const s of spans) {
    if (!s.span_id) continue;
    if (s.parent_span_id) parentOf.set(s.span_id, s.parent_span_id);
    nameOf.set(s.span_id, plainText(s.name) ?? s.span_id.slice(0, 8));
    const aid = s.attributes?.['nova.agent.id'];
    if (aid) agentAttr.set(s.span_id, String(aid));
  }

  const agentOf = new Map<string, string>();

  // Iterative with a visited set (review frontend-dashboard-17): a parent cycle or a
  // very deep chain recursed until the stack overflowed and blanked the inspector.
  function findAgent(start: string): string {
    const chain: string[] = [];
    const visited = new Set<string>();
    let id = start;
    let agent: string;
    for (;;) {
      const known = agentOf.get(id);
      if (known !== undefined) { agent = known; break; }
      const attr = agentAttr.get(id);
      if (attr !== undefined) { agent = attr; chain.push(id); break; }
      const parent = parentOf.get(id);
      chain.push(id);
      if (!parent || parent === rootId || visited.has(parent)) {
        agent = nameOf.get(id) ?? id.slice(0, 8);
        break;
      }
      visited.add(id);
      id = parent;
    }
    for (const member of chain) agentOf.set(member, agent);
    return agent;
  }

  for (const s of spans) {
    if (s.span_id && s.span_id !== rootId) findAgent(s.span_id);
  }

  return agentOf;
}

/** Smallest of `values` (0 when empty) — `Math.min(...values)` throws RangeError on a huge array. */
export function minOf(values: readonly number[]): number {
  let lo = Infinity;
  for (const v of values) if (v < lo) lo = v;
  return lo === Infinity ? 0 : lo;
}

/** A span's recorded status. None, or an unset one, is unknown: never a success. */
export function spanOutcome(status: RawSpan['status']): 'ok' | 'failed' | 'unknown' {
  const code = typeof status === 'string' ? status : status?.code;
  if (!code || code === 'unset' || code === 'UNSET') return 'unknown';
  return code === 'ok' || code === 'OK' || code === 'success' ? 'ok' : 'failed';
}
