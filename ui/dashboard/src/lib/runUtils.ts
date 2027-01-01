import type { RunSummary } from './api';
import { plainText } from './traceUtils';

/** A manifest's command as the console draws it: the record can hold any JSON value. */
export const commandWords = (command: unknown): string[] =>
  [command ?? []].flat().map(w => (typeof w === 'string' ? w : JSON.stringify(w)));

const oneValue = <T,>(v: T) => (typeof v === 'object' ? null : v) as T;

/** A run summary repeats the manifest; without an index the server passes it on as it is. */
export const drawableRun = (r: RunSummary): RunSummary => ({
  ...r,
  command: commandWords(r.command),
  status: plainText(r.status) ?? null,
  duration_ms: oneValue(r.duration_ms),
  exit_code: oneValue(r.exit_code),
});

export function runLabel(r: RunSummary): string {
  const pyArg = [...r.command].reverse().find(a => a.endsWith('.py')) ?? '';
  const parts = pyArg.split('/');
  const dir = parts.length >= 2 ? parts[parts.length - 2] : pyArg.replace('.py', '');
  const extra = [...r.command].reverse().find(a => /\.(err|csv|log|json)$/.test(a)) ?? '';
  const shortExtra = extra.split('/').pop()?.replace(/\.\w+$/, '') ?? '';
  return shortExtra ? `${dir}  ${shortExtra}` : (dir || r.run_id.slice(0, 10));
}

/** Start of a run with its day: a list of runs can span more than one. */
export function startedText(ts: string | null): string {
  if (!ts) return 'start time not recorded';
  const d = new Date(ts);
  return isNaN(d.getTime())
    ? ts
    : d.toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
}
