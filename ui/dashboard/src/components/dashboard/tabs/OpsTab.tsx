/**
 * Operations — installation health and runtime control:
 *   nova doctor          → diagnostic checks
 *   nova daemon status   → warm capture daemon liveness (read-only)
 *   nova server flush-jwks-cache → OIDC cache flush
 */
import { useEffect, useRef, useState } from 'react';
import { api } from '../../../lib/api';
import { useMutation } from '../../../lib/useMutation';
import TabShell from './TabShell';
import ActionButton from '../../ui/ActionButton';
import ActionGateNote, { useActionAvailability } from '../../ui/ActionGateNote';
import { FEATURE_CAPABILITY } from '../../../lib/featureGate';
import SupportHandoff from '../SupportHandoff';
import {
  classifySupportFailure,
  doctorSupportContext,
  missingOptionalExtras,
  type MissingExtra,
  type SupportFailureKind,
} from '../../../lib/supportFailure';

export default function OpsTab() {
  const [checks, setChecks] = useState<Array<{ name: string; ok: boolean; detail: string }>>([]);
  const [doctorLoading, setDoctorLoading] = useState(true);
  const [doctorOk, setDoctorOk] = useState<boolean | null>(null);
  const [doctorError, setDoctorError] = useState<{ message: string; kind: SupportFailureKind | null } | null>(null);
  const [missingExtras, setMissingExtras] = useState<MissingExtra[]>([]);
  // null: not answered yet. 'unknown': the request failed, which is not "not running".
  const [daemon, setDaemon] = useState<{ alive: boolean; socket_path?: string } | 'unknown' | null>(null);

  // A Refresh starts a new round: an older round's late answer is dropped.
  const round = useRef(0);
  const load = () => {
    const mine = ++round.current;
    const current = () => mine === round.current;
    setDoctorLoading(true);
    setChecks([]);
    setDoctorOk(null);
    setDoctorError(null);
    setMissingExtras([]);
    setDaemon(null);
    api.doctor({ deadline: true })
      .then((r) => {
        if (!current()) return;
        setChecks(r.checks ?? []);
        setDoctorOk(r.ok ?? null);
        setMissingExtras(missingOptionalExtras(r.extras));
      })
      .catch((e: Error) => { if (current()) setDoctorError({ message: e.message, kind: classifySupportFailure(e) }); })
      .finally(() => { if (current()) setDoctorLoading(false); });
    api.daemonStatus()
      .then((r) => { if (current()) setDaemon({ alive: r.alive, socket_path: r.socket_path }); })
      .catch(() => { if (current()) setDaemon('unknown'); });
  };
  useEffect(load, []);

  const flushJwks = useMutation(() => api.flushJwksCache(), { successMessage: 'JWKS cache flushed' });
  const flushGate = useActionAvailability(FEATURE_CAPABILITY.jwksFlush);

  const okCount = checks.filter((c) => c.ok).length;
  // The Ops tab runs doctor on load, so its handoff never takes focus.
  const supportContext = doctorLoading
    ? null
    : doctorSupportContext({
      requestFailed: doctorError !== null,
      errorKind: doctorError?.kind ?? null,
      ok: doctorOk,
      checks,
      missingExtras,
    });
  const status = daemon === 'unknown' ? null : daemon;
  const daemonLabel = daemon === null ? 'Checking…' : status === null ? 'Status unknown' : status.alive ? 'Running' : 'Not running';

  return (
    <TabShell
      title="Operations"
      subtitle="Installation diagnostics, daemon liveness, and runtime cache control."
      cli={['nova doctor', 'nova daemon status', 'nova server flush-jwks-cache']}
      help="Daemon control (start/stop) is intentionally not exposed over HTTP; status is read-only. Process supervision is handled by systemd / Slurm Prolog / a K8s DaemonSet."
      actions={<ActionButton onClick={load} variant="ghost" size="sm">Refresh</ActionButton>}
    >
      {/* Daemon */}
      <section className="space-y-2">
        <h3 className="text-xs font-semibold text-[var(--color-text-muted)] uppercase tracking-wider">Warm capture daemon</h3>
        <div className="rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-3 py-2 flex items-center gap-3">
          <span className="w-2 h-2 rounded-full shrink-0" style={{ background: status?.alive ? 'var(--color-status-success)' : 'var(--color-text-faint)' }} />
          <span className="text-sm text-[var(--color-text)]">{daemonLabel}</span>
          {status?.socket_path && <code className="text-[10px] font-mono text-[var(--color-text-faint)] truncate">{status.socket_path}</code>}
        </div>
      </section>

      {/* Doctor */}
      <section className="space-y-2">
        <h3 className="text-xs font-semibold text-[var(--color-text-muted)] uppercase tracking-wider">
          Diagnostics {!doctorLoading && !doctorError && <span className="font-mono text-[var(--color-text-faint)]">{okCount}/{checks.length} ok</span>}
        </h3>
        <p className="text-[11px] text-[var(--color-text-faint)]">
          No drill-down: each row is all the server returns for a check. Daemon status is read now, with no history.
        </p>
        {doctorOk === false && (
          <p role="alert" className="text-xs text-[var(--color-status-failure)]">
            The overall diagnostic check reported a failure
            {checks.every((c) => c.ok) ? ', even if no individual check is listed as failed.' : '.'}
          </p>
        )}
        {doctorLoading ? (
          <p className="text-xs text-[var(--color-text-faint)]">Running checks…</p>
        ) : doctorError ? (
          <p role="alert" className="text-xs text-[var(--color-status-failure)] font-mono">
            Diagnostics unavailable: {doctorError.message}
          </p>
        ) : (
          <div className="rounded border border-[var(--color-border)] divide-y divide-[var(--color-border)]">
            {checks.map((c) => (
              <div key={c.name} className="flex items-center gap-3 px-3 py-2 text-xs">
                <span style={{ color: c.ok ? 'var(--color-status-success)' : 'var(--color-status-failure)' }}>{c.ok ? '✓' : '✗'}</span>
                <span className="font-mono w-48 truncate">{c.name}</span>
                <span className="text-[var(--color-text-muted)] truncate flex-1">{c.detail}</span>
              </div>
            ))}
          </div>
        )}
        {supportContext !== null && (
          <SupportHandoff context={supportContext} missingExtras={missingExtras} />
        )}
      </section>

      {/* Runtime control */}
      <section className="space-y-2">
        <h3 className="text-xs font-semibold text-[var(--color-text-muted)] uppercase tracking-wider">Runtime</h3>
        <ActionButton
          onClick={() => flushJwks.run()}
          pending={flushJwks.pending}
          disabled={!flushGate.enabled}
          confirm={{ title: 'Flush JWKS cache?', body: 'Forces a re-fetch of OIDC signing keys on the next request.' }}
        >
          Flush JWKS cache
        </ActionButton>
        <ActionGateNote availability={flushGate} />
      </section>
    </TabShell>
  );
}
