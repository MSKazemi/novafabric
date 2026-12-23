/**
 * The stored text of one aligned pair, part by part, for a word-level view
 * (issue #270). Nothing here is a verdict: the row's verdict stays the server's.
 *
 * Content a record says it did not store is never compared or filled in, under
 * the engine's rule: when either record withholds, its text is not compared. A
 * value one record does not hold at all is said, not shown as added or removed.
 */
import { MAX_CELLS, diffWords, type WordSegment } from '../../lib/wordDiff';
import type { StreamKey } from './alignedComparison';
import { contentNotStored, nativeWithheld } from './pairFields';

type Obj = Record<string, unknown>;

/** Longest text compared, per part and side. */
export const MAX_PART_CHARS = 100_000;
/** Most parts listed with a difference or a note. */
export const MAX_PARTS = 50;

export type ContentPart =
  | { kind: 'diff'; label: string; segments: WordSegment[] }
  | { kind: 'note'; label: string; text: string };

export interface ContentComparison {
  /** Why no text is compared at all; null when parts were. */
  blocked: string[] | null;
  parts: ContentPart[];
  /** Parts whose stored text is the same in both records. */
  same: number;
  /** Differing parts past `MAX_PARTS`. */
  notShown: number;
}

const isObj = (v: unknown): v is Obj => !!v && typeof v === 'object' && !Array.isArray(v);
const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
const isEmpty = (v: unknown) => v === undefined || v === null || (isObj(v) && Object.keys(v).length === 0);

/** Indented JSON with object keys sorted, so key order alone is no difference. */
function pretty(value: unknown): string {
  return JSON.stringify(value, (_k, v: unknown) => (isObj(v) ? Object.fromEntries(Object.keys(v).sort().map(k => [k, v[k]])) : v), 2) ?? '';
}

/** A message's text: its content as written, then whatever else it carries. */
function messageText(message: unknown): string {
  if (!isObj(message)) return pretty(message);
  const { role: _role, content, ...rest } = message;
  const body = typeof content === 'string' ? content : content === undefined || content === null ? '' : pretty(content);
  return Object.keys(rest).length > 0 ? `${body}\n${pretty(rest)}` : body;
}

const roleOf = (message: unknown) => (isObj(message) && typeof message.role === 'string' ? message.role : null);

interface Pending {
  label: string;
  /** Null: that side has no such part. */
  a: string | null;
  b: string | null;
  note?: string;
}

/** Messages or choices paired by their position in the list. */
function listParts(noun: string, a: unknown[], b: unknown[], messageOf: (v: unknown) => unknown): Pending[] {
  if (a.length === 0 && b.length === 0) return [];
  const plural = `${noun.toLowerCase()}s`;
  if (a.length === 0 || b.length === 0) {
    return [{ label: `${noun}s`, a: null, b: null, note: `run ${a.length === 0 ? 'A' : 'B'}’s record holds no ${plural}, so there is nothing to compare word by word.` }];
  }
  return Array.from({ length: Math.max(a.length, b.length) }, (_, i) => {
    const ma = i < a.length ? messageOf(a[i]) : undefined;
    const mb = i < b.length ? messageOf(b[i]) : undefined;
    const roles = [...new Set([roleOf(ma), roleOf(mb)].filter(r => r !== null))];
    const label = `${noun} ${i + 1}${roles.length > 0 ? ` (${roles.join(' in A, ')}${roles.length > 1 ? ' in B' : ''})` : ''}`;
    return { label, a: ma === undefined ? null : messageText(ma), b: mb === undefined ? null : messageText(mb) };
  });
}

/** A tool's arguments or result, or why the two cannot be compared. */
function valuePart(label: string, key: 'arguments' | 'result', digestKey: string, a: Obj, b: Obj): Pending | null {
  const digestOnly = (r: Obj) => isEmpty(r[key]) && isObj(r.extensions) && r.extensions[digestKey] !== undefined;
  const [them, their] = key === 'arguments' ? ['them', 'their'] : ['it', 'its'];
  for (const [side, record] of [['A', a], ['B', b]] as const) {
    if (digestOnly(record)) return { label, a: null, b: null, note: `run ${side} did not store ${them}, only ${their} digest.` };
  }
  const absent = (v: unknown) => v === undefined || v === null;
  if (absent(a[key]) && absent(b[key])) return null;
  if (absent(a[key]) || absent(b[key])) {
    return { label, a: null, b: null, note: `run ${absent(a[key]) ? 'A' : 'B'}’s record holds none, so there is nothing to compare word by word.` };
  }
  return { label, a: pretty(a[key]), b: pretty(b[key]) };
}

function pendingParts(stream: StreamKey, a: Obj, b: Obj): Pending[] {
  if (stream === 'tool_calls') {
    return [
      valuePart('Tool arguments', 'arguments', 'io.novafabric.arguments_digest', a, b),
      valuePart('Tool result', 'result', 'io.novafabric.result_digest', a, b),
    ].filter(p => p !== null);
  }
  const choice = (v: unknown) => {
    if (!isObj(v)) return v;
    if (v.message !== undefined) return v.message;
    const { index: _index, finish_reason: _reason, ...rest } = v;
    return rest;
  };
  return [
    ...listParts('Request message', list(a['gen_ai.request.messages']), list(b['gen_ai.request.messages']), m => m),
    ...listParts('Response choice', list(a['gen_ai.response.choices']), list(b['gen_ai.response.choices']), choice),
  ];
}

export function compareContent(stream: StreamKey, a: Obj, b: Obj): ContentComparison {
  // A tool record with payloads off says so per value; a withheld record says so as a whole.
  const blocked = ([['A', a], ['B', b]] as const).flatMap(([side, record]) => {
    if (stream === 'tool_calls' && !isObj(record['otlp.content_withheld']) && nativeWithheld(stream, record) === null) return [];
    const what = contentNotStored(stream, record);
    return what ? [`Run ${side} did not store ${what}, so there is no word-by-word comparison.`] : [];
  });
  if (blocked.length > 0) return { blocked, parts: [], same: 0, notShown: 0 };

  let cells = MAX_CELLS;
  let same = 0;
  let notShown = 0;
  const parts: ContentPart[] = [];
  for (const part of pendingParts(stream, a, b)) {
    if (part.note === undefined && part.a !== null && part.a === part.b) { same++; continue; }
    if (parts.length >= MAX_PARTS) { notShown++; continue; }
    const note = (text: string) => parts.push({ kind: 'note', label: part.label, text });
    if (part.note !== undefined) { note(part.note); continue; }
    if (part.a === null || part.b === null) { note(`only in run ${part.a === null ? 'B' : 'A'}.`); continue; }
    // One budget for the whole pair, so many long messages cost no more than one.
    const result = part.a.length <= MAX_PART_CHARS && part.b.length <= MAX_PART_CHARS ? diffWords(part.a, part.b, cells) : null;
    if (result === null) {
      note(`too large to compare word by word (run A ${part.a.length.toLocaleString('en-US')} characters, run B ${part.b.length.toLocaleString('en-US')}). Open the records to read it.`);
      continue;
    }
    cells -= result.cells;
    parts.push({ kind: 'diff', label: part.label, segments: result.segments });
  }
  return { blocked: null, parts, same, notShown };
}
