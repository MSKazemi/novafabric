/**
 * Secret scan / redaction-proof viewer for a single run.
 * Extracted verbatim from the former RunsTab monolith — behavior frozen.
 */
import { clsx } from 'clsx';
import type { RedactionProof } from '../../../../lib/api';
import { Loading } from '../../helpers';
import { useActionAvailability } from '../../../ui/ActionGateNote';
import { FEATURE_CAPABILITY } from '../../../../lib/featureGate';
import { disabledReason } from '../../../../lib/capabilityState';
import { SEVERITY_STYLE, SeverityBadge } from './severity';
import { SEALED_REDACT_REASON, UNSEALED_REDACT_NOTE } from './SealedRedact';
import { novaCommand, pathWord } from '../../../../lib/shell';
import { loadFailureKind } from '../../../../lib/loadFailure';
import EmptyState from '../../../ui/EmptyState';
import LoadError from '../../../ui/LoadError';
import ScanCoverage, { scanIsPartial } from '../../trust/ScanCoverage';

const HEADER_BOX = {
  success: 'border-[color-mix(in_oklab,var(--color-status-success)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-success)_5%,transparent)]',
  pending: 'border-[color-mix(in_oklab,var(--color-status-pending)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-pending)_5%,transparent)]',
  failure: 'border-[color-mix(in_oklab,var(--color-status-failure)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-failure)_5%,transparent)]',
};

const HEADER_TEXT = {
  success: 'text-[var(--color-status-success)]',
  pending: 'text-[var(--color-status-pending)]',
  failure: 'text-[var(--color-status-failure)]',
};

export default function SecretScanPanel({
  runId: _runId,
  capsulePath,
  proof,
  loading,
  error,
  sealed = false,
  unsealed = false,
  onRunRedact,
}: {
  runId: string;
  capsulePath: string;
  proof: RedactionProof | null;
  loading: boolean;
  error: string | null;
  /** The capsule carries a seal: the redact buttons are disabled. */
  sealed?: boolean;
  unsealed?: boolean;
  onRunRedact: () => void;
}) {
  // #283: re-scanning is disabled, with the reason, only when the server says
  // it does not serve the run routes; the CLI equivalent is shown either way.
  const redactGate = useActionAvailability(FEATURE_CAPABILITY.runRedact);
  const redactCommand = novaCommand('nova redact', { args: [pathWord(capsulePath)] });
  const redactOff = redactGate.enabled
    ? undefined
    : `${disabledReason(redactGate)} CLI equivalent: ${redactCommand}`;
  if (loading) return <Loading />;

  if (error) {
    // Not a refusal whose reason says "not found": that proof may exist.
    const notFound = loadFailureKind(error) !== 'denied' && (error.includes('404') || error.toLowerCase().includes('not found'));
    if (!notFound) return <LoadError variant="bordered" what="the redaction proof" error={error} cli={redactCommand} />;
    return (
      <EmptyState
        message="No redaction proof found for this run."
        hint={
          <>
            CLI equivalent: <code className="font-mono">{redactCommand}</code>
            {sealed && <span className="mt-2 block">{SEALED_REDACT_REASON}</span>}
            {unsealed && <span className="mt-2 block text-[var(--color-status-pending)]">{UNSEALED_REDACT_NOTE}</span>}
          </>
        }
        action={
          <button
            onClick={onRunRedact}
            disabled={sealed || !redactGate.enabled}
            title={redactOff}
            className="disabled:opacity-50 disabled:cursor-not-allowed px-3 py-1.5 text-xs rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:border-[var(--color-border-strong)] font-medium"
          >
            Run redact now
          </button>
        }
      />
    );
  }

  if (!proof) return null;

  const totalFindings = proof.findings_count.total;
  // A scan the seal does not vouch for is never clean.
  const partial = scanIsPartial(proof);
  const tone = totalFindings > 0 ? 'failure' : partial ? 'pending' : 'success';
  const bySev = proof.findings_count.by_severity;

  return (
    <div className="space-y-4">
      {/* Summary header */}
      <div className={clsx('rounded-lg border p-4', HEADER_BOX[tone])}>
        <div className="flex items-start justify-between gap-4 flex-wrap">
          <div>
            <span className={clsx('text-base font-mono font-semibold', HEADER_TEXT[tone])}>
              {tone === 'success' ? '✓ Clean'
                : tone === 'pending' ? '0 findings, see what the seal does not cover'
                : `⚠ ${totalFindings} finding${totalFindings !== 1 ? 's' : ''}`}
            </span>
            {totalFindings > 0 && (
              <div className="flex flex-wrap gap-1.5 mt-1.5">
                {(['critical', 'high', 'medium', 'low', 'info'] as const).map(s =>
                  (bySev[s] ?? 0) > 0
                    ? (
                      <span
                        key={s}
                        className={`inline-block font-mono text-2xs uppercase px-1.5 py-px rounded border ${SEVERITY_STYLE[s] ?? SEVERITY_STYLE.info}`}
                      >
                        {s} ×{bySev[s]}
                      </span>
                    )
                    : null
                )}
              </div>
            )}
          </div>
          <div className="text-right text-[10px] font-mono text-[var(--color-text-faint)] space-y-0.5">
            <div>{proof.bytes_scanned.toLocaleString()} B scanned</div>
            <div>{proof.bytes_redacted.toLocaleString()} B redacted</div>
          </div>
        </div>
        <div className="mt-2 text-2xs font-mono text-[var(--color-text-faint)] space-y-0.5">
          <div>proof_id: {proof.proof_id}  ·  {proof.created_at.slice(0, 16)}</div>
          <div className="truncate">chain: {proof.chain_hash}</div>
        </div>
        <ScanCoverage data={proof} />
      </div>

      {/* Scanner + packs */}
      <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4">
        <h3 className="text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] font-mono mb-2">Scanner</h3>
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-xs font-mono">
          <dt className="text-[var(--color-text-faint)]">name</dt>
          <dd className="text-[var(--color-text-muted)]">{proof.scanner.name} v{proof.scanner.version}</dd>
          <dt className="text-[var(--color-text-faint)]">engine</dt>
          <dd className="text-[var(--color-text-muted)]">{proof.scanner.engine} v{proof.scanner.engine_version}</dd>
        </dl>
        {proof.packs.length > 0 && (
          <div className="mt-2 flex flex-wrap gap-1.5">
            {proof.packs.map(p => (
              <span key={p.name} className="text-2xs font-mono px-1.5 py-px rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] text-[var(--color-text-faint)]">
                {p.name} v{p.version} ({p.rules_count} rules)
              </span>
            ))}
          </div>
        )}
      </div>

      {/* Targets */}
      <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4">
        <h3 className="text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] font-mono mb-2">
          Targets ({proof.targets.length})
        </h3>
        <div className="overflow-x-auto" tabIndex={0} role="region" aria-label="Scanned targets">
          <table className="w-full text-[10px] font-mono text-[var(--color-text-muted)]">
            <thead>
              <tr className="text-[var(--color-text-faint)] border-b border-[var(--color-border)]">
                <th className="text-left pb-1.5 pr-3">kind</th>
                <th className="text-left pb-1.5 pr-3">ref</th>
                <th className="text-right pb-1.5 pr-3">bytes</th>
                <th className="text-right pb-1.5 pr-3">findings</th>
                <th className="text-center pb-1.5">hash status</th>
              </tr>
            </thead>
            <tbody>
              {proof.targets.map(t => {
                const dirty = t.hash_before_redaction !== t.hash_after_redaction;
                return (
                  <tr key={t.ref} className="border-b border-[var(--color-border)] last:border-0">
                    <td className="py-1.5 pr-3 text-[var(--color-text-faint)]">{t.kind}</td>
                    <td className="py-1.5 pr-3">{t.ref}</td>
                    <td className="py-1.5 pr-3 text-right tabular-nums">{t.bytes_scanned.toLocaleString()}</td>
                    <td className={clsx('py-1.5 pr-3 text-right tabular-nums', t.findings_count > 0 ? 'text-[var(--color-status-failure)]' : '')}>
                      {t.findings_count}
                    </td>
                    <td className="py-1.5 text-center">
                      {t.skipped
                        ? <span className="text-[var(--color-text-faint)]">skipped</span>
                        : dirty
                        ? <span className="text-[var(--color-status-pending)]">redacted</span>
                        : partial
                        ? <span className="text-[var(--color-text-muted)]">no finding</span>
                        : <span className="text-[var(--color-status-success)]">✓ clean</span>}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      {/* Findings detail */}
      <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4">
        <h3 className="text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] font-mono mb-2">
          Findings ({totalFindings})
        </h3>
        {totalFindings === 0 ? (
          <EmptyState variant="line" message={partial ? 'The proof records no finding. It does not speak for the whole capsule.' : 'No secrets detected in this capsule.'} />
        ) : (
          <ul className="space-y-3">
            {proof.findings.map(f => (
              <li key={f.finding_id} className="rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] p-3 space-y-1.5">
                <div className="flex items-center gap-2 flex-wrap">
                  <SeverityBadge severity={f.severity} />
                  <code className="text-xs text-[var(--color-text)]">{f.rule_id}</code>
                  <span className="text-[10px] text-[var(--color-text-faint)] font-mono ml-auto">{f.pack}</span>
                </div>
                <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-[10px] font-mono text-[var(--color-text-muted)]">
                  <dt className="text-[var(--color-text-faint)]">target</dt>
                  <dd>{f.target_ref} @ offset {f.byte_offset} ({f.byte_length}B)</dd>
                  <dt className="text-[var(--color-text-faint)]">match_hash</dt>
                  <dd className="truncate">{f.match_hash}</dd>
                  <dt className="text-[var(--color-text-faint)]">strategy</dt>
                  <dd>{f.redaction_strategy} → <code className="text-[var(--color-text-faint)]">{f.replacement}</code></dd>
                </dl>
              </li>
            ))}
          </ul>
        )}
      </div>

      {/* Re-run action */}
      <div className="flex items-center justify-end gap-3 flex-wrap">
        {sealed && <p className="text-[10px] text-[var(--color-text-muted)]">{SEALED_REDACT_REASON}</p>}
        {unsealed && <p className="text-[10px] text-[var(--color-status-pending)]">{UNSEALED_REDACT_NOTE}</p>}
        <button
          onClick={onRunRedact}
          disabled={sealed || !redactGate.enabled}
          title={redactOff}
          className="disabled:opacity-50 disabled:cursor-not-allowed px-3 py-1.5 text-[10px] rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:border-[var(--color-border-strong)] font-mono uppercase tracking-wider"
        >
          Re-scan &amp; rewrite proof
        </button>
      </div>
    </div>
  );
}
