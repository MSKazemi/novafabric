/**
 * What the server found wrong with the evidence of the open run, above every
 * view of it (Inspect, Trace, Events, …).
 *
 * - `findings` of `GET /api/runs/{id}`: today `seal_invalid`, a seal that does
 *   not verify. The records are still returned, so they are still shown, but
 *   never without saying this.
 * - `unparsed_lines`: record lines the server could not read and left out. The
 *   lists below look complete without them.
 *
 * Renders nothing when the server names neither. An older server sends neither
 * field, so nothing here ever reads as "the evidence was checked and is whole".
 */
import type { FullCapsule } from '../../../../lib/api';
import { unreadCallLines, unreadLines } from './eventModel';

export default function EvidenceNotice({ capsule, onOpenIntegrity }: {
  capsule: FullCapsule;
  onOpenIntegrity?: () => void;
}) {
  const findings = (Array.isArray(capsule.findings) ? capsule.findings : [])
    .filter(f => !!f && typeof f.message === 'string' && f.message !== '');
  const unread = unreadLines(capsule);
  const total = unread.reduce((n, u) => n + u.lines, 0);
  return (
    <>
      {findings.length > 0 && (
        <div
          role="alert"
          data-testid="evidence-findings"
          className="mb-3 rounded-lg border border-[color-mix(in_oklab,var(--color-status-failure)_35%,transparent)] bg-[var(--color-danger-tint)] p-3 space-y-1 text-xs"
        >
          <p className="font-medium text-[var(--color-status-failure)]">
            {findings.some(f => f.code === 'seal_invalid')
              ? 'The seal of this run failed verification. Do not rely on the values shown.'
              : 'The server reports a problem with this run.'}
          </p>
          <ul className="space-y-0.5">
            {findings.map((f, i) => (
              <li key={i} className="font-mono text-[10px] break-words text-[var(--color-text-muted)]">{f.message}</li>
            ))}
          </ul>
          {onOpenIntegrity && (
            <button type="button" className="text-[var(--color-accent)] hover:underline" onClick={onOpenIntegrity}>
              Open Integrity
            </button>
          )}
        </div>
      )}
      {total > 0 && (
        <div
          role="status"
          data-testid="evidence-unread"
          className="mb-3 rounded-lg border border-[color-mix(in_oklab,var(--color-status-pending)_40%,transparent)] bg-[var(--color-pending-tint)] p-3 space-y-1 text-xs text-[var(--color-text)]"
        >
          <p>
            {total.toLocaleString('en-US')} record line{total === 1 ? '' : 's'} of this run could not be read and{' '}
            {total === 1 ? 'is' : 'are'} not shown:{' '}
            {unread.map((u, i) => (
              <span key={u.file}>{i > 0 ? ', ' : ''}{u.lines.toLocaleString('en-US')} in <code className="font-mono">{u.file}</code></span>
            ))}.
          </p>
          {unreadCallLines(capsule) > 0 && (
            <p className="text-[var(--color-text-muted)]">
              A call may be missing from the lists, and the first failure shown may not be the first one.
            </p>
          )}
        </div>
      )}
    </>
  );
}
