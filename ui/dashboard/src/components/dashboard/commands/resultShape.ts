/**
 * The shape in which the result of a read command is shown.
 *
 * A read operation answers with what its command prints with `--json`: a list of
 * records, one record, or a verdict. The view picks a shape from the value alone,
 * so a new operation needs no code here. A value that fits no shape is shown as
 * JSON; nothing is dropped.
 *
 * The verify commands answer with `status`, `verdicts` and `defects`, not with one
 * boolean. That record is a verdict too, and it passes only when every part of it
 * agrees: a status of `ok` beside a failed entry is a failure.
 */

export type Scalar = string | number | boolean | null;
type Entry = [key: string, value: unknown];

export interface Table {
  columns: string[];
  rows: Record<string, unknown>[];
}

export type ResultShape =
  | ({ kind: 'table' } & Table)
  | { kind: 'list'; items: Scalar[] }
  | { kind: 'record'; entries: Entry[] }
  // `passed` is null when there was nothing to check, which is neither.
  | { kind: 'verdict'; passed: boolean | null; reasons: string[]; entries: Entry[]; checked?: Table }
  | { kind: 'empty' }
  | { kind: 'json' };

/** A record says pass or fail with one of these keys, as a boolean. */
const VERDICT_KEYS = ['ok', 'valid', 'verified', 'passed'] as const;
/** And gives its reasons under one of these, as a list of text. */
const REASON_KEYS = ['reasons', 'errors', 'failures', 'problems'] as const;

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

const isScalar = (value: unknown): value is Scalar =>
  value === null || ['string', 'number', 'boolean'].includes(typeof value);

/** Every key of the rows, in first-seen order. */
function tableOf(rows: Record<string, unknown>[]): Table {
  return { columns: [...new Set(rows.flatMap((row) => Object.keys(row)))], rows };
}

/** The value of a check of one entry that means the check failed. */
const FAILED_WHEN: Readonly<Record<string, boolean>> = {
  digest_matches: false,
  turn_resolves: false,
  root_matches: false,
  shown_before_decision: false,
  decider_is_turn_author: false,
  duplicate_id: true,
  duplicate_for_turn: true,
};

const isRecords = (value: unknown): value is Record<string, unknown>[] => Array.isArray(value) && value.every(isRecord);
const isTexts = (value: unknown): value is string[] => Array.isArray(value) && value.every((v) => typeof v === 'string');

/** The record of `nova consent verify` and `nova hitl context verify`. */
function checkedRecordOf(record: Record<string, unknown>): ResultShape | null {
  const { status, verdicts, defects, duplicate_turn_ids: repeated = [], ...rest } = record;
  if (status !== 'ok' && status !== 'defective' && status !== 'empty') return null;
  if (!isRecords(verdicts) || !isRecords(defects) || !isTexts(repeated)) return null;
  // A defect that holds more than these two would lose the rest in a reason line.
  if (!defects.every((d) => typeof d.index === 'number' && typeof d.error === 'string' && Object.keys(d).length === 2)) {
    return null;
  }
  const failed = verdicts.filter((v) => v.ok !== true);
  const clean = failed.length + defects.length + repeated.length === 0;
  const nothing = clean && verdicts.length === 0 && status !== 'defective';
  return {
    kind: 'verdict',
    passed: nothing ? null : status === 'ok' && clean,
    reasons: [
      ...defects.map((d) => `${(d.index as number) < 0 ? 'list' : `entry ${d.index}`}: ${d.error}`),
      ...failed.map((v) => {
        const checks = Object.entries(FAILED_WHEN).filter(([key, bad]) => v[key] === bad);
        return `entry ${cellText(v.index)}: ${checks.map(([key, bad]) => `${key} is ${bad}`).join(', ') || 'not intact'}`;
      }),
      ...(repeated.length > 0 ? [`turn ids used more than once: ${repeated.join(', ')}`] : []),
    ],
    entries: [['status', status], ...Object.entries(rest)],
    checked: verdicts.length > 0 ? tableOf(verdicts) : undefined,
  };
}

function verdictOf(record: Record<string, unknown>): ResultShape | null {
  const verdictKey = VERDICT_KEYS.find((key) => typeof record[key] === 'boolean');
  if (!verdictKey) return null;
  const reasonKey = REASON_KEYS.find((key) => {
    const value = record[key];
    return Array.isArray(value) && value.every((item) => typeof item === 'string');
  });
  return {
    kind: 'verdict',
    passed: record[verdictKey] === true,
    reasons: reasonKey ? (record[reasonKey] as string[]) : [],
    entries: Object.entries(record).filter(([key]) => key !== verdictKey && key !== reasonKey),
  };
}

export function resultShape(value: unknown): ResultShape {
  if (value === null || value === undefined) return { kind: 'empty' };
  if (Array.isArray(value)) {
    if (value.length === 0) return { kind: 'empty' };
    if (value.every(isRecord)) return { kind: 'table', ...tableOf(value) };
    if (value.every(isScalar)) return { kind: 'list', items: value };
    return { kind: 'json' };
  }
  if (isRecord(value)) {
    if (Object.keys(value).length === 0) return { kind: 'empty' };
    return checkedRecordOf(value) ?? verdictOf(value) ?? { kind: 'record', entries: Object.entries(value) };
  }
  return { kind: 'json' };
}

const counted = (count: number, one: string, many: string): string => `${count} ${count === 1 ? one : many}`;

export const verdictWord = (passed: boolean | null): string =>
  passed === null ? 'Nothing to check' : passed ? 'Passed' : 'Failed';

/** A few words for the line above the result; empty when there is nothing to count. */
export function resultSummary(shape: ResultShape): string {
  switch (shape.kind) {
    case 'table':
      return counted(shape.rows.length, 'row', 'rows');
    case 'list':
      return counted(shape.items.length, 'item', 'items');
    case 'record':
      return counted(shape.entries.length, 'field', 'fields');
    case 'verdict':
      return verdictWord(shape.passed);
    case 'empty':
      return 'Nothing found';
    case 'json':
      return '';
  }
}

/** One value as the text of a cell. A nested value is written as compact JSON. */
export function cellText(value: unknown): string {
  if (value === null || value === undefined) return '';
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  return JSON.stringify(value);
}
