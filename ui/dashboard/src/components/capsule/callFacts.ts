/**
 * What the trace tabs may say about a call's duration, outcome and content,
 * when the record does not hold the value. A missing or withheld duration is
 * not "0ms", a missing status is not a failure (the Events view says the same),
 * and a text shown in part says so. Pure functions only.
 */
import type { TraceRowEvent } from './TraceWaterfall';
import { durationWithheld, isWithheldText } from '../dashboard/tabs/runs/eventContent';

type Obj = Record<string, unknown>;

/** The recorded `duration_ms`, or null when there is none or a content policy withheld it. */
export function recordedDuration(record: Obj): number | null {
  const v = record.duration_ms;
  return typeof v === 'number' && Number.isFinite(v) && !durationWithheld(record) ? v : null;
}

export function durationText(record: Obj): string {
  const ms = recordedDuration(record);
  if (ms === null) return durationWithheld(record) ? 'duration withheld' : 'duration not recorded';
  return ms >= 1000 ? `${(ms / 1000).toFixed(2)}s` : `${ms}ms`;
}

export function callOutcome(record: Obj, resultError = false): TraceRowEvent['outcome'] {
  if (resultError) return 'failed';
  const { status } = record;
  if (typeof status !== 'string' || status === '' || isWithheldText(status)) return 'unknown';
  return status === 'success' || status === 'ok' ? 'ok' : 'failed';
}

/** `name`, with how much of the text is shown when it is not all of it. */
export function cutLabel(name: string, shown: number, total: number, parts = 1): string {
  const notes = [
    ...(total > shown ? [`first ${shown.toLocaleString('en-US')} of ${total.toLocaleString('en-US')} characters`] : []),
    ...(parts > 1 ? [`part 1 of ${parts}`] : []),
  ];
  return notes.length > 0 ? `${name} (${notes.join(', ')})` : name;
}

/**
 * The Langfuse prompt an imported call carries, as the sender stated it, or null.
 * NovaFabric did not look it up, so the text says so. The name and version are
 * read as a pair: one spelling's version is not joined to the other's name. A name
 * that ingest withheld is said to be withheld.
 */
export function statedPrompt(record: Obj): string | null {
  const mapOf = (v: unknown): Obj => (typeof v === 'object' && v !== null ? (v as Obj) : {});
  const stated = mapOf(record['otlp.unmapped']);
  const withheld = mapOf(record['otlp.content_withheld']);
  for (const prefix of ['langfuse.observation.prompt', 'langfuse.prompt']) {
    const name = `${prefix}.name` in withheld ? '(name withheld when the trace was ingested)' : stated[`${prefix}.name`];
    if (typeof name !== 'string' || name === '') continue;
    const version = stated[`${prefix}.version`];
    const known = Number.isInteger(version) || (typeof version === 'string' && version !== '');
    return `Langfuse prompt ${name}, ${known ? `version ${version}` : 'version not stated'} (stated by the source, not checked)`;
  }
  return null;
}
