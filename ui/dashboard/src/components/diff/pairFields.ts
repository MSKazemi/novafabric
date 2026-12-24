/**
 * Field-level view of one aligned pair (issue #270, third slice).
 *
 * The change verdict stays the server's (`DiffEngine`): this module only reads
 * the two records the pair names out of the capsules the Diff tab already
 * loaded (`GET /api/runs/{id}`, the same data the run explorer's Event
 * inspector shows) and lays their metadata side by side. The field table is
 * content-free: it shows ids, provider, models, sampling parameters, status,
 * token counts, durations and digests, and only the NUMBER of request messages
 * and response choices — never a prompt, response, argument or result.
 *
 * A record is looked up by its record id (`model_call_id` / `tool_call_id`).
 * When the capsule is missing, the id is missing, or the id names zero or
 * several records, the side says so instead of picking a record by position.
 */
import { measuredTokens } from '@/lib/traceUtils';
import type { StreamKey } from './alignedComparison';

type Obj = Record<string, unknown>;

const isObj = (v: unknown): v is Obj => !!v && typeof v === 'object' && !Array.isArray(v);

export type RecordLookup =
  | { kind: 'found'; record: Obj }
  /** The pair has no call on this side (added or removed in B). */
  | { kind: 'no_call' }
  /** There should be a record but it cannot be shown; `why` says why. */
  | { kind: 'unavailable'; why: string };

const ID_FIELD: Record<StreamKey, string> = { model_calls: 'model_call_id', tool_calls: 'tool_call_id' };

/**
 * The record a pair names on one side.
 *
 * `records` is the capsule's `model_calls` or `tool_calls` list, or null when
 * the capsule could not be loaded. `hasCall` is false for the empty side of an
 * added or removed pair.
 */
export function findRecord(
  records: readonly unknown[] | null | undefined,
  stream: StreamKey,
  id: string | null,
  hasCall: boolean,
  /** How many records the run has, when `records` is only the first part of them. */
  total: number = records?.length ?? 0,
): RecordLookup {
  if (!hasCall) return { kind: 'no_call' };
  if (records == null) return { kind: 'unavailable', why: 'The run could not be loaded, so its record is not shown.' };
  if (id === null) return { kind: 'unavailable', why: 'The server named no record id for this call, so its record cannot be matched.' };
  const field = ID_FIELD[stream];
  const hits = records.filter((r): r is Obj => isObj(r) && r[field] === id);
  if (hits.length === 1) return { kind: 'found', record: hits[0] };
  if (hits.length === 0 && total > records.length) {
    const name = stream === 'model_calls' ? 'model calls' : 'tool calls';
    return { kind: 'unavailable', why: `Record ${id} is not in the part of the run that is loaded (first ${records.length.toLocaleString('en-US')} of ${total.toLocaleString('en-US')} ${name}).` };
  }
  if (hits.length === 0) return { kind: 'unavailable', why: `Record ${id} is not in the loaded capsule.` };
  return { kind: 'unavailable', why: `${hits.length} records share the id ${id}, so the record cannot be identified.` };
}

export interface FieldRow {
  /** Stable key, the record attribute (or a derived name such as `messages.count`). */
  key: string;
  label: string;
  /** Display text; null when the record does not carry the field. */
  a: string | null;
  b: string | null;
  /** True when the two shown values differ (a field on one side only differs too). */
  differs: boolean;
}

interface FieldSpec {
  key: string;
  label: string;
  read: (r: Obj) => unknown;
}

const attr = (key: string) => (r: Obj) => r[key];
const ext = (key: string) => (r: Obj) => (isObj(r.extensions) ? r.extensions[key] : undefined);
const errorType = (r: Obj) => (isObj(r.error) ? r.error.type : undefined);
/** A list's length only — the list's content is not shown. */
const count = (key: string) => (r: Obj) => (Array.isArray(r[key]) ? (r[key] as unknown[]).length : undefined);

const MODEL_FIELDS: FieldSpec[] = [
  { key: 'gen_ai.system', label: 'Provider', read: attr('gen_ai.system') },
  { key: 'gen_ai.request.model', label: 'Requested model', read: attr('gen_ai.request.model') },
  { key: 'gen_ai.response.model', label: 'Served model', read: attr('gen_ai.response.model') },
  { key: 'gen_ai.operation.name', label: 'Operation', read: attr('gen_ai.operation.name') },
  { key: 'messages.count', label: 'Request messages (count)', read: count('gen_ai.request.messages') },
  { key: 'choices.count', label: 'Response choices (count)', read: count('gen_ai.response.choices') },
  { key: 'gen_ai.response.finish_reasons', label: 'Finish reasons', read: attr('gen_ai.response.finish_reasons') },
  { key: 'status', label: 'Status', read: attr('status') },
  { key: 'error.type', label: 'Error type', read: errorType },
  { key: 'gen_ai.usage.input_tokens', label: 'Input tokens', read: (r) => measuredTokens(r, 'input_tokens') },
  { key: 'gen_ai.usage.output_tokens', label: 'Output tokens', read: (r) => measuredTokens(r, 'output_tokens') },
  { key: 'duration_ms', label: 'Duration (ms)', read: attr('duration_ms') },
  { key: 'gen_ai.response.id', label: 'Provider response id', read: attr('gen_ai.response.id') },
  { key: 'request_artifact_ref', label: 'Request artifact', read: attr('request_artifact_ref') },
  { key: 'response_artifact_ref', label: 'Response artifact', read: attr('response_artifact_ref') },
];

const TOOL_FIELDS: FieldSpec[] = [
  { key: 'tool_name', label: 'Tool', read: attr('tool_name') },
  { key: 'tool_version', label: 'Tool version', read: attr('tool_version') },
  { key: 'tool_provider', label: 'Tool provider', read: attr('tool_provider') },
  { key: 'transport', label: 'Transport', read: attr('transport') },
  { key: 'status', label: 'Status', read: attr('status') },
  { key: 'error.type', label: 'Error type', read: errorType },
  { key: 'io.novafabric.arguments_digest', label: 'Arguments digest', read: ext('io.novafabric.arguments_digest') },
  { key: 'io.novafabric.result_digest', label: 'Result digest', read: ext('io.novafabric.result_digest') },
  { key: 'mutates', label: 'Mutates state', read: attr('mutates') },
  { key: 'mutation_class', label: 'Mutation class', read: attr('mutation_class') },
  { key: 'bytes_in', label: 'Arguments size (bytes)', read: attr('bytes_in') },
  { key: 'bytes_out', label: 'Result size (bytes)', read: attr('bytes_out') },
  { key: 'retries', label: 'Retries', read: attr('retries') },
  { key: 'cache_hit', label: 'Cache hit', read: attr('cache_hit') },
  { key: 'duration_ms', label: 'Duration (ms)', read: attr('duration_ms') },
];

/** `gen_ai.request.*` keys that are not sampling parameters (the engine's `_changed_params` rule). */
const NOT_PARAMS = new Set(['gen_ai.request.model', 'gen_ai.request.messages']);

/** Every recorded sampling parameter on either side, as its own row (a key on one side only differs). */
function paramFields(a: Obj | null, b: Obj | null): FieldSpec[] {
  const keys = new Set<string>();
  for (const r of [a, b]) {
    if (!r) continue;
    for (const k of Object.keys(r)) if (k.startsWith('gen_ai.request.') && !NOT_PARAMS.has(k)) keys.add(k);
  }
  return [...keys].sort().map(k => ({ key: k, label: `Param ${k.slice('gen_ai.request.'.length)}`, read: attr(k) }));
}

/** JSON with object keys sorted, so equal values compare equal whatever their key order. */
function canonical(v: unknown): string {
  if (Array.isArray(v)) return `[${v.map(canonical).join(',')}]`;
  if (isObj(v)) return `{${Object.keys(v).sort().map(k => `${JSON.stringify(k)}:${canonical(v[k])}`).join(',')}}`;
  return JSON.stringify(v) ?? 'undefined';
}

/** Longest value text the field table shows before truncating it. */
export const FIELD_VALUE_MAX = 120;

/** One value as table text: strings bare, everything else as compact JSON, truncated. */
export function formatFieldValue(v: unknown, max: number = FIELD_VALUE_MAX): string {
  const text = typeof v === 'string' ? v : JSON.stringify(v) ?? String(v);
  return truncateText(text, max);
}

/** `text`, cut to `max` characters with the number of characters left out. */
export function truncateText(text: string, max: number): string {
  if (text.length <= max) return text;
  const rest = text.length - max;
  return `${text.slice(0, max)}… (${rest.toLocaleString('en-US')} more character${rest !== 1 ? 's' : ''})`;
}

/**
 * The metadata of one pair, side by side. Fields neither record carries are
 * left out; a field on one side only is a difference. `differs` compares the
 * full values (before truncation), so two values that read alike when cut
 * short still count as different.
 */
export function pairFieldRows(stream: StreamKey, a: Obj | null, b: Obj | null): FieldRow[] {
  const base = stream === 'model_calls' ? MODEL_FIELDS : TOOL_FIELDS;
  const specs = stream === 'model_calls'
    // Parameters sit after the operation, where a request's settings are read.
    ? [...base.slice(0, 4), ...paramFields(a, b), ...base.slice(4)]
    : base;
  const rows: FieldRow[] = [];
  for (const spec of specs) {
    const va = a ? spec.read(a) : undefined;
    const vb = b ? spec.read(b) : undefined;
    if (va === undefined && vb === undefined) continue;
    rows.push({
      key: spec.key,
      label: spec.label,
      a: va === undefined ? null : formatFieldValue(va),
      b: vb === undefined ? null : formatFieldValue(vb),
      differs: canonical(va) !== canonical(vb),
    });
  }
  return rows;
}

/** Extension of a natively captured record whose content was projected (`capture/_content_projection.py`). */
const NATIVE_CONTENT_EXT = 'io.novafabric.content';

const isEmptyList = (v: unknown) => Array.isArray(v) && v.length === 0;

/**
 * What a record's content policy kept out of it (`io.novafabric.content`), under the
 * engine's rule: a record labelled "not stored" that still holds content is believed
 * for the content.
 */
export function nativeWithheld(stream: StreamKey, record: Obj): string | null {
  const block = isObj(record.extensions) ? record.extensions[NATIVE_CONTENT_EXT] : undefined;
  if (!isObj(block) || block.content_stored !== false) return null;
  const empty = (v: unknown) => v === undefined || v === null || (isObj(v) && Object.keys(v).length === 0);
  const model = stream === 'model_calls';
  const holdsNone = model
    ? isEmptyList(record['gen_ai.request.messages']) && isEmptyList(record['gen_ai.response.choices'])
    : empty(record.arguments) && empty(record.result);
  if (!holdsNone) return null;
  const what = model ? 'its message content' : 'its arguments and result';
  // `omitted`: the run had no usable key, so there is no digest either.
  return typeof block.omitted === 'string'
    ? `${what} or digests of ${model ? 'it' : 'them'} (${truncateText(block.omitted, FIELD_VALUE_MAX)})`
    : what;
}

/**
 * What a record says it did not store, as the object of "did not store …", or
 * null. Read from the record's own markers, under the engine's rule: a record
 * labelled "not stored" that still holds the content is believed for the content.
 */
export function contentNotStored(stream: StreamKey, record: Obj): string | null {
  // OTLP ingest names every field it withheld.
  const withheld = record['otlp.content_withheld'];
  if (isObj(withheld) && Object.keys(withheld).length > 0) {
    return `the content of ${truncateText(Object.keys(withheld).sort().join(', '), FIELD_VALUE_MAX)}`;
  }
  const native = nativeWithheld(stream, record);
  if (native !== null || stream === 'model_calls') return native;
  // A tool record captured with payloads off holds the argument digest instead.
  const args = record.arguments;
  const noArguments = args === undefined || args === null || (isObj(args) && Object.keys(args).length === 0);
  return noArguments && ext('io.novafabric.arguments_digest')(record) !== undefined
    ? 'the arguments, only their digest'
    : null;
}

/** Content the server compares but the field table never shows, per stream. */
export const CONTENT_ASPECTS: Record<StreamKey, string[]> = {
  model_calls: ['request', 'response'],
  tool_calls: ['arguments', 'result'],
};

/** Longest string value the readable JSON shows in full. */
export const JSON_STRING_MAX = 200;
/** Most characters of readable JSON rendered at once. */
export const JSON_TEXT_MAX = 20_000;

export interface ReadableJson {
  text: string;
  /** String values shortened to `maxString` characters. */
  shortenedStrings: number;
  /** True when the whole text was cut at `maxChars`. */
  cut: boolean;
  /** Length of the indented text before the cut. */
  fullLength: number;
}

/**
 * A record as indented JSON for reading: long string values are shortened (the
 * shortened text says how many characters were left out), and the whole text is
 * cut at `maxChars`. For display only — the Copy action copies the record as
 * stored, unshortened, so a shortened value is never passed on as the source.
 */
export function readableJson(value: unknown, opts: { maxString?: number; maxChars?: number } = {}): ReadableJson {
  const maxString = opts.maxString ?? JSON_STRING_MAX;
  const maxChars = opts.maxChars ?? JSON_TEXT_MAX;
  let shortenedStrings = 0;
  const full = JSON.stringify(
    value,
    (_k, v: unknown) => {
      if (typeof v === 'string' && v.length > maxString) {
        shortenedStrings += 1;
        return truncateText(v, maxString);
      }
      return v;
    },
    2,
  ) ?? String(value);
  const cut = full.length > maxChars;
  return { text: cut ? full.slice(0, maxChars) : full, shortenedStrings, cut, fullLength: full.length };
}
