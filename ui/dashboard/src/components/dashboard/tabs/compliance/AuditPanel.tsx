import { useState, useCallback } from 'react';
import { clsx } from 'clsx';
import { api } from '../../../../lib/api';
import { SuggestInput } from '../../../ui/SuggestInput';
import CopyButton from '../../../ui/CopyButton';
import { AUDIT_PROFILE_IDS, DEFAULT_AUDIT_PROFILE } from './auditProfiles';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import { novaCommand, orPlaceholder } from '../../../../lib/shell';
import { ErrorBox } from '../../helpers';
import OperationStatus, { BusyDots } from '@/components/ui/OperationStatus';
import { wholePercent } from '../../../../lib/chartFormat';

// ---------- Compliance Audit panel ----------


export default function AuditPanel({ runIds }: { runIds: string[] }) {
  const [runId, setRunId] = useState('');
  const [profile, setProfile] = useState<string>(DEFAULT_AUDIT_PROFILE);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [report, setReport] = useState<Record<string, unknown> | null>(null);
  // What the shown report or error was made for. It shows only while the run field still
  // names that run, and its label names the run and profile it was scored against.
  const [madeFor, setMadeFor] = useState<{ run: string; profile: string } | null>(null);
  const current = madeFor !== null && madeFor.run === runId.trim();

  const run = useCallback(async () => {
    const id = runId.trim();
    if (!id) return;
    setMadeFor({ run: id, profile });
    setLoading(true);
    setError(null);
    setReport(null);
    try {
      const res = await api.auditReport(id, profile);
      setReport(res);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [runId, profile]);

  const overallScore = typeof report?.overall_score === 'number' ? report.overall_score as number : null;
  const totalControls = typeof report?.total_controls === 'number' ? report.total_controls as number : null;
  const coveredControls = typeof report?.covered_controls === 'number' ? report.covered_controls as number : null;
  const partialControls = typeof report?.partial_controls === 'number' ? report.partial_controls as number : null;
  const missingControls = typeof report?.missing_controls === 'number' ? report.missing_controls as number : null;
  const statusMeaning = typeof report?.status_meaning === 'string' ? report.status_meaning : null;
  const coverages = Array.isArray(report?.coverages) ? report!.coverages as Array<Record<string, unknown>> : null;
  // The engine's `not_applicable`: evidence this version does not capture. Not in the score.
  const notCaptured = coverages?.filter((c) => c.status === 'not_applicable').length ?? 0;
  // The gate is the score against the threshold and no blocking finding. The score alone
  // is not a pass: a run whose seal fails verification can score in full.
  const gate = typeof report?.gate_passed === 'boolean' ? report.gate_passed : null;
  const thresholdMet = report?.threshold_met === true;
  const threshold = typeof report?.threshold === 'number' ? report.threshold as number : null;
  const findings = Array.isArray(report?.findings)
    ? report!.findings as Array<{ code: string; capsule_id: string; message: string }>
    : [];
  // Nothing to score is not a score of 0.
  const unscored = totalControls !== null && totalControls > 0 && notCaptured === totalControls;
  const tone = gate === true ? 'success'
    : gate === false && thresholdMet ? 'failure'
    : overallScore !== null && overallScore >= 0.5 ? 'pending' : 'failure';
  // `nova audit report` always covers every capsule; `map` is the one that takes a single run.
  const cliCmd = novaCommand('nova audit map', {
    options: [['--capsule', orPlaceholder(runId.trim(), 'run_id')], ['--profile', profile]],
  });

  return (
    <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
      <div className="flex items-center justify-between">
        <div>
          <h3 className="text-xs font-semibold text-[var(--color-text)]">Compliance Audit</h3>
          <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5">
            ADR-0061 · map capsule evidence to regulatory controls
          </p>
        </div>
        <span className="text-[9px] font-mono text-[var(--color-text-faint)] uppercase tracking-wider px-1.5 py-0.5 rounded border border-[var(--color-border)]">ADR-0061</span>
      </div>

      <div className="grid grid-cols-2 gap-2">
        <SuggestInput
          aria-label="Capsule run ID"
          value={runId}
          onChange={v => setRunId(v)}
          suggestions={runIds}
          onEnter={run}
          placeholder="capsule run_id"
          className={`${FIELD_EDGE} text-xs rounded bg-[var(--color-bg-sunken)] px-2.5 py-1.5 font-mono focus:outline-none`}
        />
        <select
          aria-label="Audit profile"
          value={profile}
          onChange={(e) => setProfile(e.target.value)}
          className={`${FIELD_EDGE} text-xs rounded bg-[var(--color-bg-sunken)] px-2.5 py-1.5 font-mono focus:outline-none`}
        >
          {AUDIT_PROFILE_IDS.map((p) => (
            <option key={p} value={p}>{p}</option>
          ))}
        </select>
      </div>

      <div className="flex gap-2 items-center">
        <div className="flex-1 font-mono text-[10px] text-[var(--color-text-faint)] px-2 py-1 bg-[var(--color-bg-sunken)] rounded border border-[var(--color-border)] truncate">
          $ {cliCmd}
        </div>
        <CopyButton text={cliCmd} label="CLI" />
        <button
          onClick={run}
          disabled={loading || !runId.trim()}
          className="px-3 py-1.5 text-xs rounded border border-[var(--color-accent)] text-[var(--color-accent-on-tint)] bg-[color-mix(in_oklab,var(--color-accent)_10%,transparent)] hover:bg-[color-mix(in_oklab,var(--color-accent)_20%,transparent)] disabled:opacity-40 disabled:cursor-not-allowed transition-colors shrink-0"
        >
          {loading ? <BusyDots label="Run Audit" /> : 'Run Audit'}
        </button>
        <OperationStatus busy={loading} name="Run audit" done={report != null} />
      </div>

      {error && current && (
        <ErrorBox size="compact" message={error} />
      )}

      {report && overallScore !== null && current && madeFor && (
        <div className="space-y-3">
          <p className="text-[10px] font-mono text-[var(--color-text-faint)]">
            for run {madeFor.run} · profile {madeFor.profile}
          </p>
          {/* Score bar */}
          <div className="space-y-1">
            <div className="flex items-center justify-between text-[10px] font-mono text-[var(--color-text-faint)]">
              <span>Overall coverage</span>
              <span className={clsx(
                'font-bold',
                unscored ? 'text-[var(--color-text-faint)]'
                  : tone === 'success' ? 'text-[var(--color-status-success)]'
                  : tone === 'pending' ? 'text-[var(--color-status-pending)]'
                  : 'text-[var(--color-status-failure)]',
              )}>
                {unscored ? 'not scored' : `${wholePercent(overallScore)}%`}
              </span>
            </div>
            <div className="h-2 rounded-full bg-[var(--color-bg-sunken)] overflow-hidden border border-[var(--color-border)]">
              <div
                className={clsx(
                  'h-full rounded-full transition-all',
                  tone === 'success' ? 'bg-[var(--color-status-success)]'
                    : tone === 'pending' ? 'bg-[var(--color-status-pending)]'
                    : 'bg-[var(--color-status-failure)]',
                )}
                style={{ width: `${unscored ? 0 : wholePercent(overallScore)}%` }}
              />
            </div>
            <div className="flex gap-3 text-[9px] font-mono text-[var(--color-text-faint)]">
              {coveredControls !== null && <span className="text-[var(--color-status-success)]">{coveredControls} covered</span>}
              {partialControls !== null && partialControls > 0 && <span className="text-[var(--color-status-pending)]">{partialControls} partial</span>}
              {missingControls !== null && missingControls > 0 && <span className="text-[var(--color-status-failure)]">{missingControls} missing</span>}
              {notCaptured > 0 && <span>{notCaptured} not captured</span>}
              {totalControls !== null && <span>{totalControls} total</span>}
            </div>
          </div>

          {gate !== null && !unscored && (
            <p
              data-testid="audit-gate"
              className={clsx('text-[10px] font-mono font-bold', gate ? 'text-[var(--color-status-success)]' : 'text-[var(--color-status-failure)]')}
            >
              {gate ? 'gate passed' : thresholdMet ? 'gate failed: see the findings' : 'gate failed: below the threshold'}
              {threshold !== null && ` (threshold ${wholePercent(threshold)}%)`}
            </p>
          )}

          {findings.length > 0 && (
            <ul className="space-y-1 text-[10px] font-mono" aria-label="Audit findings">
              {findings.map((f, i) => (
                <li
                  key={`${f.code}-${f.capsule_id}-${i}`}
                  className={f.code === 'seal_invalid' ? 'text-[var(--color-status-failure)]' : 'text-[var(--color-text-faint)]'}
                >
                  <span className="font-bold">{f.code}</span> · {f.capsule_id} — {f.message}
                </li>
              ))}
            </ul>
          )}

          {statusMeaning && (
            <p className="text-[10px] text-[var(--color-text-faint)]">{statusMeaning}</p>
          )}

          {/* Control checklist */}
          {coverages && coverages.length > 0 && (
            <div className="max-h-64 overflow-y-auto space-y-1 pr-1">
              {coverages.map((cov, i) => {
                const status = String(cov.status ?? '');
                const statusColor =
                  status === 'covered' ? 'text-[var(--color-status-success)]'
                  : status === 'partial' ? 'text-[var(--color-status-pending)]'
                  : status === 'not_applicable' ? 'text-[var(--color-text-faint)]'
                  : 'text-[var(--color-status-failure)]';
                const icon = status === 'covered' ? '✓' : status === 'partial' ? '◑' : status === 'not_applicable' ? '○' : '✗';
                return (
                  <div
                    key={i}
                    className="flex items-start gap-2 text-[10px] rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-2.5 py-1.5"
                  >
                    <span className={clsx('shrink-0 font-mono font-bold mt-px', statusColor)}>{icon}</span>
                    <div className="min-w-0 flex-1 space-y-0.5">
                      <div className="flex items-center gap-2">
                        <span className="font-mono text-[var(--color-text-faint)]">{String(cov.control_id)}</span>
                        <span className="text-[var(--color-text-muted)] truncate">{String(cov.control_title)}</span>
                      </div>
                      {status === 'not_applicable' && (
                        <p className="text-[var(--color-text-faint)] text-2xs">Not captured by this version.</p>
                      )}
                      {Array.isArray(cov.evidence_missing) && (cov.evidence_missing as unknown[]).length > 0 && (
                        <p className="text-[var(--color-status-failure)] text-[9px]">
                          Missing: {(cov.evidence_missing as string[]).join(', ')}
                        </p>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
