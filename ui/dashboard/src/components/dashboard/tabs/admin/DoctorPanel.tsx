// System diagnostics (nova doctor). Extracted verbatim from AdminTab.tsx
// (dashboard-modernization split).
import { useCallback, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { api } from '../../../../lib/api';
import { Panel, SectionHeading } from './helpers';
import SupportHandoff from '../../SupportHandoff';
import {
  classifySupportFailure,
  doctorResultText,
  doctorSupportContext,
  missingOptionalExtras,
  type MissingExtra,
  type SupportFailureKind,
  isInformationalCheck,
} from '../../../../lib/supportFailure';
import LoadError from '../../../ui/LoadError';
import { DOCTOR_LIMIT } from '../../../../lib/metricLimits';
import { useOutage } from '../../../../lib/useOutage';
import { DataStateBadge } from '../../triage/StateBadge';

// Nothing is read again by itself: only a click on "nova doctor" runs the checks.
const noReload = () => {};

export default function DoctorPanel({ serverReachable = true }: { serverReachable?: boolean } = {}) {
  const [checks, setChecks] = useState<Array<{ name: string; ok: boolean; detail: string }> | null>(null);
  const [loading, setLoading] = useState(false);
  const [doctorOk, setDoctorOk] = useState<boolean | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [errKind, setErrKind] = useState<SupportFailureKind | null>(null);
  const [missingExtras, setMissingExtras] = useState<MissingExtra[]>([]);
  const triggerRef = useRef<HTMLButtonElement>(null);
  // A result from before an outage is not current: no green until a new run answers.
  const { outdated, answered } = useOutage(serverReachable, noReload);

  const run = useCallback(async () => {
    if (loading) return;
    setLoading(true);
    setErr(null);
    setErrKind(null);
    // Clear previous results so a stale failure is not shown as the new check runs.
    setChecks(null);
    setDoctorOk(null);
    setMissingExtras([]);
    try {
      const r = await api.doctor({ deadline: true });
      setDoctorOk(r.ok ?? null);
      setChecks(r.checks);
      setMissingExtras(missingOptionalExtras(r.extras));
      answered();
    } catch (e) {
      setErr((e as Error).message);
      setErrKind(classifySupportFailure(e));
    } finally {
      setLoading(false);
    }
  }, [loading, answered]);

  const supportContext = loading
    ? null
    : doctorSupportContext({ requestFailed: err !== null, errorKind: errKind, ok: doctorOk, checks, missingExtras });

  return (
    <Panel>
      <div className="flex items-center justify-between mb-3">
        <SectionHeading>System Diagnostics</SectionHeading>
        <button
          ref={triggerRef}
          type="button"
          onClick={run}
          // Not `disabled`: that drops the keyboard focus, and a healthy result does not move it anywhere.
          aria-disabled={loading || undefined}
          className="text-[10px] font-mono px-2.5 py-1 rounded border border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[color-mix(in_oklab,var(--color-accent)_10%,transparent)] aria-disabled:opacity-50 transition-colors"
        >
          {loading ? 'running…' : 'nova doctor'}
        </button>
      </div>
      <p className="text-xs text-[var(--color-text-muted)] mb-3">
        Check all NovaFabric subsystems: capsule dir, registry DB, lineage store, OPA binary, NovaSeal, KG store, and Python version.
      </p>
      {/* Always mounted, so a result that moves no focus is still announced. */}
      <p className="sr-only" aria-live="polite">
        {loading ? 'Running diagnostics.' : outdated ? '' : doctorResultText(checks)}
      </p>
      {checks !== null && outdated && (
        <p
          role="status"
          aria-label={serverReachable ? 'Read before an outage' : 'Server unreachable'}
          className="mb-2 flex flex-wrap items-center gap-2 text-xs text-[var(--color-status-failure)]"
        >
          <DataStateBadge state="stale" />
          {serverReachable ? 'Run nova doctor again.' : 'The server is unreachable.'}
          {' '}The checks below were read before and are not current.
        </p>
      )}
      {err && <LoadError what="the diagnostics" error={err} />}
      {doctorOk === false && (
        <p role="alert" className="text-xs text-[var(--color-status-failure)]">
          The overall diagnostic check reported a failure, even if no individual check is listed as failed.
        </p>
      )}
      {checks !== null && <p className="mb-2 text-[11px] text-[var(--color-text-faint)]">{DOCTOR_LIMIT}</p>}
      {checks !== null && (
        <div className="rounded border border-[var(--color-border)] overflow-hidden">
          <table className="w-full text-xs">
            <thead className="bg-[var(--color-bg-sunken)] border-b border-[var(--color-border)]">
              <tr>
                <th className="text-left px-3 py-1.5 text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] font-medium">Check</th>
                <th className="text-left px-3 py-1.5 text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] font-medium">Status</th>
                <th className="text-left px-3 py-1.5 text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] font-medium">Detail</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--color-border)]">
              {checks.map((c) => (
                <tr key={c.name} className="hover:bg-[var(--color-bg-sunken)] transition-colors">
                  <td className="px-3 py-2 font-mono text-[var(--color-text)] text-[10px]">{c.name}</td>
                  <td className="px-3 py-2">
                    <span className={clsx(
                      'text-2xs font-mono uppercase tracking-wider px-1.5 py-0.5 rounded',
                      outdated || isInformationalCheck(c)
                        ? 'text-[var(--color-text-faint)] bg-[var(--color-bg-sunken)]'
                        : c.ok
                        ? 'text-[var(--color-status-success)] bg-[color-mix(in_oklab,var(--color-status-success)_10%,transparent)]'
                        : 'text-[var(--color-status-failure)] bg-[color-mix(in_oklab,var(--color-status-failure)_10%,transparent)]',
                    )}>
                      {isInformationalCheck(c) ? 'info' : c.ok ? 'ok' : 'fail'}
                    </span>
                  </td>
                  <td className="px-3 py-2 text-[var(--color-text-muted)] text-[10px] font-mono break-all">{c.detail}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {supportContext !== null && (
        // Only a click on "nova doctor" produces a result here, so the panel takes
        // focus when it appears and Escape hands focus back to that button.
        <SupportHandoff
          context={supportContext}
          missingExtras={missingExtras}
          focusOnMount
          onDismiss={() => triggerRef.current?.focus()}
        />
      )}
    </Panel>
  );
}
