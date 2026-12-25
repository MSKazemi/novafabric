/**
 * The embodied-agent records a run stored, as `facets.embodied` of its manifest holds them
 * (ADR-0162).
 *
 * Shows what `nova embodied odd show`, `sim2real show`, `teleop list` and `timing show` print
 * (`src/novafabric/cli/embodied.py`). Stored values only: nothing is checked or compared again,
 * so the two warnings those commands work out (a repeated handoff direction, a sensor clock
 * domain with no timing entry) are not here.
 *
 * The rules below mirror the models in `src/novafabric/embodied/`: an object or an entry they
 * would refuse is never printed, and only the declared fields are ever read out.
 */
import { ROW_LIMIT, clip, isObj } from './mediaProvenance';
import type { Records } from './frontierSafety';
import { shownText } from './shownText';

export const DIRECTIONS = ['autonomy_to_human', 'human_to_autonomy'] as const;
export type Direction = (typeof DIRECTIONS)[number];
const SOURCES = ['ptp', 'gps', 'monotonic', 'system', 'declared'];
const MAX_HANDOFFS = 10_000;
const MAX_CLOCK_DOMAINS = 256;
const DAY_MS = 86_400_000;
const MAX_DEPTH = 64;

// ── The raw-payload boundary (`_boundary.py`) ────────────────────────────

const PAYLOAD_KEY = /^(?:(?:raw|bytes|blob|payload|data|content|frame|frames|image|images|pixels|point_?cloud|pointcloud|pcd|scan|video|audio|samples|waveform|buffer)|raw_.*|.*_(?:bytes|blob|payload|buffer|pixels|data|frames|image|images|video|audio|samples|waveform|point_?cloud|pcd))$/s;
const BASE64 = /^[A-Za-z0-9+/_\r\n-]*={0,2}$/;
const DATA_URI = /^data:[^,;]*;base64,/i;
const DIGEST = /^sha256:[0-9a-f]{64}$/;

/** Without the underscores at both ends. A loop: `/_+$/` takes quadratic time on a long run inside. */
function bare(name: string): string {
  let start = 0;
  let end = name.length;
  while (start < end && name[start] === '_') start += 1;
  while (end > start && name[end - 1] === '_') end -= 1;
  return name.slice(start, end);
}

const keyName = (key: string) => bare(
  key.normalize('NFKC').trim().replace(/(?<=[a-z0-9])(?=[A-Z])/g, '_').replace(/[\s\-.]+/g, '_'),
).toLowerCase();

/** Whether a value holds, or plausibly encodes, sensor bytes, or is nested too deep to tell. */
function carriesPayload(value: unknown, depth = 0): boolean {
  if (typeof value === 'string') {
    return DATA_URI.test(value.trimStart()) || (value.length > 256 && BASE64.test(value.trimEnd()));
  }
  if (typeof value !== 'object' || value === null) return false;
  if (depth > MAX_DEPTH) return true;
  const named = !Array.isArray(value);
  return Object.entries(value).some(([k, v]) => (named && PAYLOAD_KEY.test(keyName(k))) || carriesPayload(v, depth + 1));
}

// ── Field rules ──────────────────────────────────────────────────────────

const ISO = /^(\d{4})(-?)(?:(\d\d)\2(\d\d)|W(\d\d)(?:\2([1-7]))?).(\d\d)(?:(:?)(\d\d)(?:\8(\d\d)(?:[.,](\d+))?)?)?(?:Z|([+-])(\d\d)(?::?(\d\d)(?::?(\d\d)(?:[.,]\d+)?)?)?)$/;

/** The instant of an ISO-8601 text with a UTC offset, in microseconds; `null` for any other value. */
export function instant(value: unknown): number | null {
  const m = typeof value === 'string' ? ISO.exec(value) : null;
  if (!m) return null;
  const n = (i: number) => Number(m[i] ?? 0);
  const date = new Date(0);
  if (m[5] === undefined) {
    date.setUTCFullYear(n(1), n(3) - 1, n(4));
    if (date.getUTCMonth() !== n(3) - 1 || date.getUTCDate() !== n(4)) return null;
  } else {
    // Week 1 holds 4 January; the Thursday of a week says which year it is in.
    date.setUTCFullYear(n(1), 0, 4);
    const monday = 4 - ((date.getUTCDay() + 6) % 7) + (n(5) - 1) * 7;
    date.setUTCFullYear(n(1), 0, monday + 3);
    if (n(5) < 1 || date.getUTCFullYear() !== n(1)) return null;
    date.setUTCFullYear(n(1), 0, monday + (n(6) || 1) - 1);
  }
  const offset = n(13) * 3600 + n(14) * 60 + n(15);
  if (n(1) < 1 || n(7) > 23 || n(9) > 59 || n(10) > 59 || offset >= 86_400) return null;
  const seconds = n(7) * 3600 + n(9) * 60 + n(10) - (m[12] === '-' ? -offset : offset);
  return (date.getTime() + seconds * 1000) * 1000 + Number((m[11] ?? '').padEnd(6, '0').slice(0, 6));
}

const matches = (v: unknown, rule: RegExp): v is string => typeof v === 'string' && rule.test(v);
const digest = (v: unknown) => matches(v, DIGEST);
const optionalDigest = (v: unknown) => v === undefined || v === null || digest(v);
const short = (v: unknown) => typeof v === 'string' && v.length > 0 && Array.from(v).length <= 256;
const within = (v: unknown, low: number, high: number) =>
  typeof v === 'number' && Number.isFinite(v) && v >= low && v <= high;

const OPERATOR_REF = /^(?:(?:operator|human):[A-Za-z0-9][A-Za-z0-9._:-]{2,150}|did:[a-z0-9]{1,32}:[A-Za-z0-9._:%-]{3,120})$/;
const TRIGGER = /^[a-z0-9][a-z0-9_.:-]{0,63}$/;
const CLOCK_DOMAIN = /^[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}$/;
const RUN_ID = /^[A-Za-z0-9][A-Za-z0-9._:+-]{0,127}$/;

function operatorRef(v: unknown): v is string {
  if (!matches(v, OPERATOR_REF) || v.length > 160) return false;
  const body = v.slice(v.indexOf(':') + 1);
  // A bare run of seven or more digits is a phone or badge number.
  return /[A-Za-z]/.test(body) || !/\d(?:[._-]?\d){6,}/.test(body);
}

// ── What is shown ────────────────────────────────────────────────────────

export interface Excursion { index: number; ts: string; condition: string; observed: string }
export interface Odd { ref: string; excursions: Records<Excursion> }
export interface Sim2Real {
  policy: string | null; environment: string; randomization: string | null;
  deployment: string; unbound: boolean;
}
export interface Handoff {
  index: number; ts: string; direction: Direction; operator: string; trigger: string; latency: number;
}
export interface Clock { domain: string; source: string; offset: number | null; latency: number }

/** `null`: the run recorded none. `'unfit'`: it recorded one that is not shown. */
export type Held<T> = T | 'unfit' | null;

export type EmbodiedView =
  | { kind: 'absent' }
  | { kind: 'malformed' }
  | {
      kind: 'ok';
      /** The ODD record, the binding, the handoffs and the clock domains together. */
      total: number;
      odd: Held<Odd>;
      sim2real: Held<Sim2Real>;
      teleop: Held<Records<Handoff>>;
      timing: Held<Records<Clock>>;
    };

interface Parsed<T> { row: T; at: number }

const unfit = (index: number) => `Entry ${index + 1} does not fit the record shape and is not shown.`;

/**
 * Every entry is read. `carries` says what may not be in an entry at all. `refuse` names what is wrong with the list as a whole (its order, a
 * repeated domain, its size); then no row of it is shown.
 */
export function readList<T>(
  entries: unknown[],
  parse: (raw: Record<string, unknown>, index: number) => Parsed<T> | null,
  refuse: (fitting: Parsed<T>[]) => string | null,
  carries: (entry: unknown) => boolean = carriesPayload,
): Records<T> {
  const fitting: Parsed<T>[] = [];
  const defects: string[] = [];
  entries.forEach((entry, index) => {
    const parsed = isObj(entry) && !carries(entry) ? parse(entry, index) : null;
    if (parsed) fitting.push(parsed);
    else if (defects.length < ROW_LIMIT) defects.push(unfit(index));
  });
  const reason = refuse(fitting);
  return {
    rows: reason ? [] : fitting.map((p) => p.row),
    total: entries.length,
    defects: reason ? [reason, ...defects] : defects,
  };
}

const outOfOrder = (rows: { at: number }[]) => rows.some((p, i) => i > 0 && p.at < rows[i - 1].at);

function readOdd(raw: unknown): Odd | 'unfit' {
  if (!isObj(raw)) return 'unfit';
  const { excursions = [], ...own } = raw;
  if (!digest(own.odd_ref) || (own.verdict ?? null) !== null || !Array.isArray(excursions) || carriesPayload(own)) {
    return 'unfit';
  }
  return {
    ref: own.odd_ref as string,
    excursions: readList<Excursion>(
      excursions,
      (e, index) => {
        const at = instant(e.ts);
        // Anything but `false` is a ruling that the system was inside its domain.
        if (at === null || !short(e.condition) || !short(e.observed) || (e.in_odd !== undefined && e.in_odd !== false)) return null;
        return { at, row: { index, ts: clip(e.ts as string), condition: shownText(e.condition as string), observed: shownText(e.observed as string) } };
      },
      (rows) => (outOfOrder(rows) ? 'The excursions are not in time order, so none is shown.' : null),
    ),
  };
}

function readSim2Real(raw: unknown): Sim2Real | 'unfit' {
  if (
    !isObj(raw) || carriesPayload(raw) || !optionalDigest(raw.sim_policy_ref) || !digest(raw.sim_env_ref)
    || !optionalDigest(raw.randomization_ref) || !matches(raw.deployment_run_id, RUN_ID)
    || (raw.unbound !== undefined && typeof raw.unbound !== 'boolean')
  ) return 'unfit';
  const policy = (raw.sim_policy_ref ?? null) as string | null;
  return {
    policy,
    environment: raw.sim_env_ref as string,
    randomization: (raw.randomization_ref ?? null) as string | null,
    deployment: raw.deployment_run_id,
    // The model records a binding with no policy reference as unbound.
    unbound: policy === null || raw.unbound !== false,
  };
}

const readTeleop = (raw: unknown): Records<Handoff> | 'unfit' => (!Array.isArray(raw) ? 'unfit' : readList<Handoff>(
  raw,
  (h, index) => {
    const at = instant(h.ts);
    if (
      at === null || !DIRECTIONS.includes(h.direction as Direction) || !operatorRef(h.operator_ref)
      || !matches(h.trigger, TRIGGER) || !within(h.latency_ms, 0, DAY_MS)
    ) return null;
    return {
      at,
      row: {
        index, ts: clip(h.ts as string), direction: h.direction as Direction,
        operator: h.operator_ref, trigger: h.trigger, latency: h.latency_ms as number,
      },
    };
  },
  (rows) => {
    if (raw.length > MAX_HANDOFFS) return 'The run records more handoffs than a capsule may hold, so none is shown.';
    return outOfOrder(rows) ? 'The handoffs are not in time order, so none is shown.' : null;
  },
));

const readTiming = (raw: unknown): Records<Clock> | 'unfit' => (!Array.isArray(raw) ? 'unfit' : readList<Clock>(
  raw,
  (t) => {
    const offset = t.offset_ms ?? null;
    if (
      !matches(t.clock_domain, CLOCK_DOMAIN) || !SOURCES.includes(t.source as string)
      || (offset !== null && !within(offset, -DAY_MS, DAY_MS)) || !within(t.max_observed_latency_ms, 0, DAY_MS)
    ) return null;
    return {
      at: 0,
      row: {
        domain: t.clock_domain, source: t.source as string,
        offset: offset as number | null, latency: t.max_observed_latency_ms as number,
      },
    };
  },
  (rows) => {
    if (raw.length > MAX_CLOCK_DOMAINS) return 'The run records more clock domains than a capsule may hold, so none is shown.';
    return new Set(rows.map((p) => p.row.domain)).size < rows.length
      ? 'A clock domain is recorded twice, so no entry is shown.' : null;
  },
));

export function held<T>(raw: unknown, read: (v: unknown) => T): T | null {
  return raw === undefined || raw === null ? null : read(raw);
}

export const size = (list: Held<Records<unknown>>) => (list === null ? 0 : list === 'unfit' ? 1 : list.total);

export function readEmbodied(detail: { manifest?: Record<string, unknown> }): EmbodiedView {
  const facets = isObj(detail.manifest) && isObj(detail.manifest.facets) ? detail.manifest.facets : {};
  const block = facets.embodied;
  if (block === undefined || block === null) return { kind: 'absent' };
  if (!isObj(block)) return { kind: 'malformed' };
  const odd = held(block.odd, readOdd);
  const sim2real = held(block.sim2real, readSim2Real);
  const teleop = held(block.teleop, readTeleop);
  const timing = held(block.timing, readTiming);
  return {
    kind: 'ok',
    total: (odd === null ? 0 : 1) + (sim2real === null ? 0 : 1) + size(teleop) + size(timing),
    odd, sim2real, teleop, timing,
  };
}
