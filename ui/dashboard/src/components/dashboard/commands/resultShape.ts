/**
 * The shape in which the result of a read command is shown.
 *
 * A read operation answers with what its command prints with `--json`: a list of
 * records, one record, or a verdict. The view picks a shape from the value alone,
 * so a new operation needs no code here. A value that fits no shape is shown as
 * JSON; nothing is dropped.
 */

export type Scalar = string | number | boolean | null;
type Entry = [key: string, value: unknown];

export type ResultShape =
  | { kind: 'table'; columns: string[]; rows: Record<string, unknown>[] }
  | { kind: 'list'; items: Scalar[] }
  | { kind: 'record'; entries: Entry[] }
  | { kind: 'verdict'; passed: boolean; reasons: string[]; entries: Entry[] }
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
    if (value.every(isRecord)) {
      const columns: string[] = [];
      for (const row of value) {
        for (const key of Object.keys(row)) {
          if (!columns.includes(key)) columns.push(key);
        }
      }
      return { kind: 'table', columns, rows: value };
    }
    if (value.every(isScalar)) return { kind: 'list', items: value };
    return { kind: 'json' };
  }
  if (isRecord(value)) {
    if (Object.keys(value).length === 0) return { kind: 'empty' };
    return verdictOf(value) ?? { kind: 'record', entries: Object.entries(value) };
  }
  return { kind: 'json' };
}

const counted = (count: number, one: string, many: string): string => `${count} ${count === 1 ? one : many}`;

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
      return shape.passed ? 'Passed' : 'Failed';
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
