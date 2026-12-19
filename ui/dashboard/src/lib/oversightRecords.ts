/**
 * The HITL records of one run, as `facets.conversation` of its manifest holds them.
 *
 * Mirrors what `nova hitl thread show`, `override list` and `rationale show` list and flag:
 * broken parent refs, duplicate turn ids, dangling turn refs and entries that do not fit the
 * record shape (`src/novafabric/hitl/`). A defective entry is named by index only, never
 * printed: it may hold the inlined content the shape exists to keep out. Signature,
 * context-root and delegation checks are not done here.
 */

/** Rows kept per list, so a long thread does not build an unbounded table. */
export const ROW_LIMIT = 200;

export interface TurnRow {
  turnId: string;
  parent: string | null;
  role: string;
  author: string;
  at: string;
  digest: string;
  brokenParent: boolean;
}

export interface OverrideRow {
  index: number;
  turnRef: string;
  overrider: string;
  reason: string;
  at: string;
  overridden: string;
  replacement: string;
  dangling: boolean;
}

export interface RationaleRow {
  index: number;
  turnRef: string;
  modelRef: string;
  surfacedAt: string;
  digest: string;
  dangling: boolean;
}

export interface RecordList<T> {
  records: T[];
  total: number;
  defects: string[];
}

export type OversightView =
  | { kind: 'unavailable' }
  | { kind: 'absent' }
  | { kind: 'malformed' }
  | {
      kind: 'ok';
      turns: TurnRow[];
      turnTotal: number;
      duplicateTurnIds: string[];
      overrides: RecordList<OverrideRow>;
      rationales: RecordList<RationaleRow>;
    };

type Obj = Record<string, unknown>;

const DIGEST = /^sha256:[0-9a-f]{64}$/;
const IDENTITY = /^(human|agent|system):\S{3,}$/;
const CODE = /^[a-z0-9][a-z0-9_.:-]{0,127}$/;
const MODEL_REF = /^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,255}$/;

const isObj = (v: unknown): v is Obj => typeof v === 'object' && v !== null && !Array.isArray(v);
const isDigest = (v: unknown): v is string => typeof v === 'string' && DIGEST.test(v);
const isRef = (v: unknown): v is string =>
  typeof v === 'string' && v.length <= 512 && !v.includes('@') && IDENTITY.test(v);
const isTurnRef = (v: unknown): v is string =>
  typeof v === 'string' && v.length <= 256 && /^\S+$/.test(v);
const isTime = (v: unknown): v is string =>
  typeof v === 'string' && v.length <= 64 && !Number.isNaN(Date.parse(v));

function turnOf(raw: unknown): Omit<TurnRow, 'brokenParent'> | null {
  if (!isObj(raw)) return null;
  const { turn_id, parent_turn_id, role, author, at, content_digest } = raw;
  if (typeof turn_id !== 'string' || !turn_id.trim()) return null;
  const parent = parent_turn_id ?? null;
  if (parent !== null && (typeof parent !== 'string' || !parent.trim())) return null;
  if (role !== 'human' && role !== 'agent' && role !== 'system') return null;
  if (!isRef(author) || !author.startsWith(`${role}:`)) return null;
  if (!isDigest(content_digest) || !isTime(at)) return null;
  return { turnId: turn_id, parent, role, author, at, digest: content_digest };
}

function overrideOf(raw: unknown, index: number): Omit<OverrideRow, 'dangling'> | null {
  if (!isObj(raw)) return null;
  const { turn_ref, overrider, reason, at } = raw;
  const overridden = raw.overridden_action_digest;
  const replacement = raw.override_action_digest;
  if (!isTurnRef(turn_ref) || !isRef(overrider) || !overrider.startsWith('human:')) return null;
  if (!isDigest(overridden) || !isDigest(replacement) || overridden === replacement) return null;
  if (typeof reason !== 'string' || !(CODE.test(reason) || DIGEST.test(reason))) return null;
  if (!isTime(at)) return null;
  return { index, turnRef: turn_ref, overrider, reason, at, overridden, replacement };
}

function rationaleOf(raw: unknown, index: number): Omit<RationaleRow, 'dangling'> | null {
  if (!isObj(raw)) return null;
  const { turn_ref, model_ref, surfaced_at, stated_reason_digest } = raw;
  if (!isTurnRef(turn_ref) || !isDigest(stated_reason_digest) || !isTime(surfaced_at)) return null;
  if (typeof model_ref !== 'string' || !MODEL_REF.test(model_ref)) return null;
  return {
    index, turnRef: turn_ref, modelRef: model_ref, surfacedAt: surfaced_at,
    digest: stated_reason_digest,
  };
}

function recordList<T extends { turnRef: string }>(
  block: Obj,
  key: string,
  parse: (raw: unknown, index: number) => T | null,
  resolves: (ref: string) => boolean,
): RecordList<T & { dangling: boolean }> {
  const raw = block[key];
  if (raw === undefined) return { records: [], total: 0, defects: [] };
  if (!Array.isArray(raw)) return { records: [], total: 0, defects: [`${key} is not a list`] };
  const records: Array<T & { dangling: boolean }> = [];
  const defects: string[] = [];
  let total = 0;
  raw.forEach((item, index) => {
    const record = parse(item, index);
    if (record === null) {
      if (defects.length < ROW_LIMIT) defects.push(`entry ${index}: not a valid ${key} record`);
      return;
    }
    total += 1;
    if (records.length < ROW_LIMIT) records.push({ ...record, dangling: !resolves(record.turnRef) });
  });
  return { records, total, defects };
}

/** Read the records from a `GET /api/runs/{run_id}` answer. */
export function readOversightRecords(detail: unknown): OversightView {
  if (!isObj(detail) || detail.capsule_available === false) return { kind: 'unavailable' };
  const facets = isObj(detail.manifest) ? detail.manifest.facets : undefined;
  const block = isObj(facets) ? facets.conversation : undefined;
  if (!isObj(block)) return { kind: 'absent' };

  const rawTurns = block.turns ?? [];
  if (!Array.isArray(rawTurns)) return { kind: 'malformed' };
  const turns = rawTurns.map(turnOf);
  if (!turns.every((t) => t !== null)) return { kind: 'malformed' };

  const seen = new Map<string, number>();
  for (const t of turns) seen.set(t.turnId, (seen.get(t.turnId) ?? 0) + 1);
  // A ref to a duplicated id is ambiguous, so it does not resolve.
  const resolves = (ref: string) => seen.get(ref) === 1;

  return {
    kind: 'ok',
    turns: turns.slice(0, ROW_LIMIT).map((t) => ({
      ...t,
      brokenParent: t.parent !== null && (t.parent === t.turnId || !seen.has(t.parent)),
    })),
    turnTotal: turns.length,
    duplicateTurnIds: [...seen].filter(([, n]) => n > 1).map(([id]) => id).sort(),
    overrides: recordList(block, 'override', overrideOf, resolves),
    rationales: recordList(block, 'rationale', rationaleOf, resolves),
  };
}
