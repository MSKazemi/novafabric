import type { RunSummary } from './api';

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
