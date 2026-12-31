import { useState, useCallback } from 'react';
import { clsx } from 'clsx';
import { api } from '../../../../lib/api';
import { ASSURE_TONE_COLOR, assureCompleteness, assureIntegrity, assureSpoken, assureVerdict } from '../../../../lib/assureVerdict';
import { SuggestInput } from '../../../ui/SuggestInput';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import { ErrorBox } from '../../helpers';
import OperationStatus, { BusyDots } from '@/components/ui/OperationStatus';

// ---------- OWASP LLM Assurance panel (nova assure — E-10) ----------

export default function AssurancePanel({ runIds }: { runIds: string[] }) {
  const [runId, setRunId] = useState('');
  const [capsulePath, setCapsulePath] = useState('');
  const [result, setResult] = useState<Awaited<ReturnType<typeof api.assureRun>> | null>(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  // The run the shown result or error is for: it shows only while the field still names
  // that run, so one run's PASS never sits under another run's ID.
  const [resultFor, setResultFor] = useState('');
  const current = resultFor !== '' && resultFor === runId.trim();

  const run = useCallback(async () => {
    const id = runId.trim();
    if (!id) return;
    setResultFor(id);
    setLoading(true);
    setErr(null);
    setResult(null);
    try {
      const r = await api.assureRun(id, capsulePath.trim() || undefined);
      setResult(r);
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [runId, capsulePath]);

  const statusCls = (s: string) => {
    switch (s) {
      case 'PASS': return 'text-[var(--color-status-success)] bg-[color-mix(in_oklab,var(--color-status-success)_10%,transparent)]';
      case 'FAIL': return 'text-[var(--color-status-failure)] bg-[color-mix(in_oklab,var(--color-status-failure)_10%,transparent)]';
      case 'WARN': return 'text-[var(--color-status-warning)] bg-[color-mix(in_oklab,var(--color-status-warning)_10%,transparent)]';
      default: return 'text-[var(--color-text-faint)] bg-[var(--color-bg-sunken)]';
    }
  };

  const toneCls = { success: 'PASS', failure: 'FAIL', warning: 'WARN', muted: 'SKIP' } as const;
  const verdict = result?.overall_status ? assureVerdict(result) : null;
  const integrity = result ? assureIntegrity(result) : null;
  const completeness = result ? assureCompleteness(result) : null;
  const spoken = !result ? null
    : result.ok === false ? `Assurance checks: not run. ${result.error ?? result.reason ?? 'Capsule not found'}.`
    : assureSpoken(result);

  const statusIcon = (s: string) => {
    switch (s) {
      case 'PASS': return '✓';
      case 'FAIL': return '✗';
      case 'WARN': return '!';
      default: return '~';
    }
  };

  return (
    <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
      <div className="flex items-center justify-between">
        <div>
          <h3 className="text-xs font-semibold text-[var(--color-text)]">OWASP LLM Assurance Check</h3>
          <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5">
            Run 10 OWASP Top 10 for LLM (2025) evidence checks — <code className="font-mono">nova assure</code>
          </p>
        </div>
        <span className="text-[9px] font-mono text-[var(--color-text-faint)] uppercase tracking-wider px-1.5 py-0.5 rounded border border-[var(--color-border)]">E-10</span>
      </div>
      <div className="space-y-1.5">
        <SuggestInput
          aria-label="Run ID"
          value={runId}
          onChange={setRunId}
          suggestions={runIds}
          onEnter={run}
          placeholder="Run ID (e.g. 01ABC123…)"
          className={`${FIELD_EDGE} w-full text-xs rounded bg-[var(--color-bg-sunken)] px-2.5 py-1.5 font-mono focus:outline-none`}
        />
        <input
          aria-label="Capsule path (optional)"
          value={capsulePath}
          onChange={e => setCapsulePath(e.target.value)}
          placeholder="Capsule path (optional — auto-resolved from run ID if blank)"
          className={`${FIELD_EDGE} w-full text-xs rounded bg-[var(--color-bg-sunken)] px-2.5 py-1.5 font-mono focus:outline-none`}
        />
      </div>
      <button
        onClick={run}
        disabled={loading || !runId.trim()}
        className="px-3 py-1.5 text-xs rounded border border-[var(--color-accent)] text-[var(--color-accent-on-tint)] bg-[color-mix(in_oklab,var(--color-accent)_10%,transparent)] hover:bg-[color-mix(in_oklab,var(--color-accent)_20%,transparent)] disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
      >
        {loading ? <BusyDots label="Run Assurance Checks" /> : 'Run Assurance Checks'}
      </button>
      <OperationStatus busy={loading} name="Assurance checks" done={spoken} />
      {err && current && (
        <ErrorBox size="compact" message={err} />
      )}
      {result && current && result.ok === false && (
        <p className="text-xs text-[var(--color-text-faint)] font-mono">{result.error ?? result.reason ?? 'Capsule not found'}</p>
      )}
      {result && current && verdict && (
        <div className="space-y-2">
          <p className="text-[10px] font-mono text-[var(--color-text-faint)]">for run {resultFor}</p>
          <div className="flex items-center gap-2">
            <span
              data-testid="assure-verdict"
              data-tone={verdict.tone}
              className={clsx('text-[9px] font-mono uppercase tracking-wider px-1.5 py-0.5 rounded', statusCls(toneCls[verdict.tone]))}
            >
              {verdict.label}
            </span>
            <span className="text-[10px] font-mono text-[var(--color-text-faint)]">
              {result.pass_count}P / {result.warn_count}W / {result.fail_count}F / {result.skip_count}S
            </span>
          </div>
          {integrity && (
            <p data-testid="assure-integrity" className="text-[10px] font-mono break-words" style={{ color: ASSURE_TONE_COLOR[integrity.tone] }}>
              {integrity.text}
            </p>
          )}
          {completeness && (
            <p data-testid="assure-completeness" className="text-[10px] font-mono break-words" style={{ color: ASSURE_TONE_COLOR[completeness.tone] }}>
              {completeness.text}
            </p>
          )}
          {verdict.notAssessed.length > 0 && (
            <p data-testid="assure-not-assessed" className="text-[10px] font-mono text-[var(--color-status-warning)]">
              Not assessed: {verdict.notAssessed.join(', ')}
            </p>
          )}
          <div className="space-y-0.5 max-h-52 overflow-y-auto">
            {result.results?.map(r => (
              <div key={r.check_id} className="flex items-start gap-1.5 text-[10px]">
                <span className={clsx('font-mono shrink-0 w-4', statusCls(r.status).split(' ')[0])}>
                  {statusIcon(r.status)}
                </span>
                <span className="font-mono text-[var(--color-text-faint)] shrink-0 w-16">{r.check_id}</span>
                <span className="text-[var(--color-text)] leading-tight">{r.message}</span>
              </div>
            ))}
          </div>
        </div>
      )}
    </section>
  );
}
