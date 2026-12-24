/**
 * What a record says about its own content (request and response, or arguments
 * and result), without showing that content. Pure functions only.
 *
 * An empty list or a null in a record has more than one meaning, and only some
 * of them are "the call had none". The record says which, and this module reads
 * it: withheld by the run's content policy (`extensions["io.novafabric.content"]`,
 * `capture/_content_projection.py`), withheld by OTLP ingest
 * (`otlp.content_withheld`, `otel/content_gate.py`), left out with only a digest
 * kept (payload capture off), or over the recorder's size limit
 * (`io.novafabric.record_truncated`). Without any such marker the value is
 * "none recorded" — never presented as the answer to what the call sent or got.
 *
 * A record labelled "not stored" that still holds content is believed for the
 * content, as `nova diff` and the pair view do.
 */
import type { EventStream } from './eventModel';

type Obj = Record<string, unknown>;

export type ContentState = 'stored' | 'withheld' | 'digest-only' | 'over-limit' | 'none-recorded';

export interface ContentPart {
  label: 'Request' | 'Response' | 'Arguments' | 'Result';
  state: ContentState;
  /** One plain sentence fragment; never any of the content itself. */
  text: string;
}

const CONTENT_EXT = 'io.novafabric.content';
const TRUNCATED_EXT = 'io.novafabric.record_truncated';
const OTLP_WITHHELD = 'otlp.content_withheld';
/** `omitted` of a record that could not be reduced to what the policy keeps. */
const PROJECTION_FAILED = 'projection failed';
/** Written in place of a required text field whose value was withheld (`WITHHELD_TEXT`). */
const WITHHELD_TEXT = '(withheld)';
const REASON_MAX = 200;

const isObj = (v: unknown): v is Obj => !!v && typeof v === 'object' && !Array.isArray(v);
const count = (v: unknown): number | null => (typeof v === 'number' && Number.isInteger(v) && v >= 0 ? v : null);
const plural = (n: number, one: string) => `${n.toLocaleString('en-US')} ${one}${n === 1 ? '' : 's'}`;

/** True for the marker a content policy writes in place of a text it withheld. */
export function isWithheldText(v: unknown): boolean {
  return v === WITHHELD_TEXT;
}

function extensionsOf(record: Obj): Obj {
  return isObj(record.extensions) ? record.extensions : {};
}

/** The policy block of a record stored without its content, else null. */
function policyBlock(record: Obj): Obj | null {
  const block = extensionsOf(record)[CONTENT_EXT];
  return isObj(block) && block.content_stored === false ? block : null;
}

function namesWithheld(block: Obj | null, field: string): boolean {
  return Array.isArray(block?.withheld) && block.withheld.includes(field);
}

/** True when the record's zero `duration_ms` stands in for a value the policy withheld. */
export function durationWithheld(record: Obj): boolean {
  const block = policyBlock(record);
  if (!block || record.duration_ms !== 0) return false;
  return namesWithheld(block, 'duration_ms') || block.omitted === PROJECTION_FAILED;
}

function digestNote(kept: boolean, omitted: unknown): string {
  if (kept) return '; a keyed digest is kept';
  return typeof omitted === 'string' ? `; no digest (${omitted.slice(0, REASON_MAX)})` : '; no digest';
}

const BY_POLICY = "withheld by the run's content policy";
const BY_INGEST = 'withheld when the trace was ingested';

interface ListSpec {
  label: 'Request' | 'Response';
  unit: string;
  /** Where the value may be: as captured, then as OTLP ingest names it. */
  fields: string[];
  /** The block's own per-item summary. */
  summary: 'messages' | 'choices';
}

const MODEL_PARTS: ListSpec[] = [
  { label: 'Request', unit: 'message', fields: ['gen_ai.request.messages', 'gen_ai.input.messages'], summary: 'messages' },
  { label: 'Response', unit: 'choice', fields: ['gen_ai.response.choices', 'gen_ai.output.messages'], summary: 'choices' },
];

function otlpWithheld(record: Obj, fields: string[], unit: string): ContentPart['text'] | null {
  const all = record[OTLP_WITHHELD];
  if (!isObj(all)) return null;
  const name = fields.find(f => f in all);
  if (name === undefined) return null;
  const shape = isObj(all[name]) ? all[name] : {};
  const items = count(shape.count);
  const chars = count(shape.chars);
  const size = [
    ...(items === null ? [] : [plural(items, unit)]),
    ...(chars === null ? [] : [plural(chars, 'character')]),
  ];
  const digest = isObj(shape.digest) ? shape.digest : {};
  return `${BY_INGEST}${size.length > 0 ? `: ${size.join(', ')}` : ''}`
    + digestNote(typeof digest.digest === 'string', digest.omitted);
}

function modelPart(record: Obj, spec: ListSpec): ContentPart {
  const { label, unit } = spec;
  for (const field of spec.fields) {
    const v = record[field];
    if (Array.isArray(v) && v.length > 0) return { label, state: 'stored', text: `${plural(v.length, unit)} stored` };
    if (typeof v === 'string' && v !== '') return { label, state: 'stored', text: `${plural(v.length, 'character')} stored` };
  }
  const ingest = otlpWithheld(record, spec.fields, unit);
  if (ingest !== null) return { label, state: 'withheld', text: ingest };

  const block = policyBlock(record);
  if (block) {
    const items = Array.isArray(block[spec.summary]) ? (block[spec.summary] as unknown[]).filter(isObj) : [];
    const total = count(block[`${spec.summary}_total`]) ?? items.length;
    if (total > 0) {
      // Past the block's own limit only the count is known, not the size.
      const chars = total === items.length ? items.map(i => count(i.chars)) : [null];
      const size = chars.includes(null) ? '' : `, ${plural((chars as number[]).reduce((a, b) => a + b, 0), 'character')}`;
      return {
        label,
        state: 'withheld',
        text: `${BY_POLICY}: ${plural(total, unit)}${size}`
          + digestNote(items.length > 0 && items.every(i => typeof i.digest === 'string'), block.omitted),
      };
    }
    // A record that could not be projected lists nothing, whatever the call held.
    if (block.omitted === PROJECTION_FAILED) {
      return { label, state: 'withheld', text: `${BY_POLICY}; how much there was is not recorded` };
    }
  }
  return { label, state: 'none-recorded', text: 'none recorded' };
}

interface ValueSpec {
  label: 'Arguments' | 'Result';
  field: 'arguments' | 'result';
  otlp: string;
  digestExt: string;
  /** How `io.novafabric.record_truncated` names the message that carried it. */
  message: 'request' | 'response';
}

const TOOL_PARTS: ValueSpec[] = [
  { label: 'Arguments', field: 'arguments', otlp: 'gen_ai.tool.call.arguments', digestExt: 'io.novafabric.arguments_digest', message: 'request' },
  { label: 'Result', field: 'result', otlp: 'gen_ai.tool.call.result', digestExt: 'io.novafabric.result_digest', message: 'response' },
];

function toolPart(record: Obj, spec: ValueSpec): ContentPart {
  const { label, field } = spec;
  const v = record[field];
  const empty = v === undefined || v === null || (isObj(v) && Object.keys(v).length === 0);
  if (!empty) {
    return { label, state: 'stored', text: isObj(v) ? `${plural(Object.keys(v).length, 'field')} stored` : 'stored' };
  }
  const ingest = otlpWithheld(record, [spec.otlp], 'item');
  if (ingest !== null) return { label, state: 'withheld', text: ingest };

  const ext = extensionsOf(record);
  const cut = ext[TRUNCATED_EXT];
  if (typeof cut === 'string' && cut.split(',').includes(spec.message)) {
    return { label, state: 'over-limit', text: `not stored: the ${spec.message} was over the recording size limit` };
  }
  const block = policyBlock(record);
  if (block && (namesWithheld(block, field) || block.omitted === PROJECTION_FAILED)) {
    return {
      label,
      state: 'withheld',
      text: BY_POLICY + digestNote(typeof block[`${field}_digest`] === 'string', block.omitted),
    };
  }
  if (ext[spec.digestExt] !== undefined && ext[spec.digestExt] !== null) {
    return { label, state: 'digest-only', text: 'not stored; a digest is kept' };
  }
  const envelope = field === 'result' && isObj(record.mcp) ? record.mcp.response_envelope : null;
  if (isObj(envelope) && Object.keys(envelope).length > 0) {
    return { label, state: 'none-recorded', text: 'none in the result field; the record holds the MCP response' };
  }
  // An empty object was recorded as such; a null or absent value was not recorded.
  return { label, state: 'none-recorded', text: isObj(v) ? 'recorded as empty' : 'none recorded' };
}

/** What the record holds of its content, one entry per side of the call. */
export function contentParts(stream: EventStream, record: Obj): ContentPart[] {
  return stream === 'tool'
    ? TOOL_PARTS.map(spec => toolPart(record, spec))
    : MODEL_PARTS.map(spec => modelPart(record, spec));
}

/** True when the record says some of its content exists but was not stored. */
export function contentNotStored(stream: EventStream, record: Obj): boolean {
  return contentParts(stream, record).some(p => p.state !== 'stored' && p.state !== 'none-recorded');
}
