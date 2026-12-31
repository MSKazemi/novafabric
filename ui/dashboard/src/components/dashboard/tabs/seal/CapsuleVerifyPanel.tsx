// CapsuleVerifyPanel — mirrors `nova verify <capsule>` (ADR-0041). Extracted
// verbatim from SealTab.tsx (dashboard-modernization split).
import { useCallback, useState } from 'react';
import { clsx } from 'clsx';
import { api, type CapsuleVerifyResult } from '../../../../lib/api';
import { SuggestInput } from '../../../ui/SuggestInput';
import CopyButton from '../../../ui/CopyButton';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import UnsealedBadge from '../runs/UnsealedBadge';
import { CAPSULE_PLACEHOLDER, MISSING_SEAL_WORDS, buildTrustChecks, logInclusionOk, missingSeal } from '../../trust/checks';
import { novaCommand, pathWord } from '../../../../lib/shell';
import { useCapsulePath } from '../../../../lib/useCapsulePath';
import OperationStatus from '@/components/ui/OperationStatus';

function CheckRow({ id, label, ok, why }: { id: string; label: string; ok: boolean | null | undefined; why?: string }) {
  if (ok === undefined) return null;
  // `null` = the check did not run (no timestamp token, or no inclusion proof or log): not a failure.
  if (ok === null) {
    return (
      <div className="flex items-center gap-2 flex-wrap text-[11px] font-mono" data-testid={`capsule-check-${id}`}>
        <span className="text-[var(--color-text-faint)]">–</span>
        <span className="text-[var(--color-text-muted)]">{label}</span>
        <span className="ml-auto font-medium text-[var(--color-text-faint)]">NOT CHECKED</span>
        <span className="w-full pl-4 text-[10px] text-[var(--color-text-faint)]">{why}</span>
      </div>
    );
  }
  return (
    <div className="flex items-center gap-2 text-[11px] font-mono" data-testid={`capsule-check-${id}`}>
      <span className={ok ? 'text-[var(--color-status-success)]' : 'text-[var(--color-status-failure)]'}>
        {ok ? '✓' : '✗'}
      </span>
      <span className={ok ? 'text-[var(--color-text-muted)]' : 'text-[var(--color-text)]'}>{label}</span>
      <span className={clsx(
        'ml-auto font-medium',
        ok ? 'text-[var(--color-status-success)]' : 'text-[var(--color-status-failure)]',
      )}>
        {ok ? 'OK' : 'FAIL'}
      </span>
    </div>
  );
}

/** What to say when the signer is not one a CA anchor of the verifier vouches for. */
function signerNote(r: CapsuleVerifyResult): { gap: string; text: string } | null {
  if (r.identity_trust === 'self-asserted') {
    return {
      gap: 'the signer is self-asserted',
      text: 'Signer not anchored: the signature shows that this key sealed the capsule, not whose key it is. Nothing the verifier trusts vouches for it.',
    };
  }
  if (r.identity_trust === 'local-ca-pinned') {
    return {
      gap: 'the signer is only the local seal CA',
      text: 'The signer chains to this installation’s own seal CA: continuity with it, not an external identity.',
    };
  }
  return null;
}

/** The verdict in one sentence, for the status line: a partial check is not a pass. */
function capsuleVerdict(r: CapsuleVerifyResult): string {
  const say = (verdict: string) => `Capsule verification${verdict}.`;
  if (r.sealed === false) return say(r.tampered || r.inconsistent ? ' failed' : ': no seal, so nothing was verified');
  if (r.configured === false && r.signature_ok === undefined) return say(': sealed, but not verifiable here');
  if (!r.valid) return say(' failed');
  const gaps = [
    r.sealer_log === 'unverifiable-other-version' ? "the sealer's log is not verified" : null,
    r.timestamp_ok === null ? 'the timestamp was not checked'
      : r.timestamp_trust === 'unanchored' ? 'the timestamp is not anchored' : null,
    logInclusionOk(r) === null ? 'the Merkle log inclusion was not checked' : null,
    signerNote(r)?.gap,
  ].filter(Boolean);
  return say(gaps.length ? ` passed, but ${gaps.join(' and ')}` : ' passed');
}

export default function CapsuleVerifyPanel({ runIds }: { runIds: string[] }) {
  const [runId, setRunId] = useState('');
  const [loading, setLoading] = useState(false);
  const [answer, setResult] = useState<CapsuleVerifyResult | null>(null);
  // The id the result on screen was asked for: hidden once the field names another.
  const [askedFor, setAskedFor] = useState('');
  const result = askedFor === runId.trim() ? answer : null;
  const [error, setError] = useState<string | null>(null);

  const verify = useCallback(async () => {
    const id = runId.trim();
    if (!id) return;
    setLoading(true);
    setError(null);
    setResult(null);
    setAskedFor(id);
    try {
      const r = await api.capsuleVerify(id);
      setResult(r);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [runId]);

  const inputClass =
    `${FIELD_EDGE} text-xs rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono focus:outline-none w-full`;

  // `nova verify` takes a capsule directory, not a run id: read it for a listed or asked-for run.
  const id = runId.trim();
  const capsulePath = useCapsulePath(askedFor === id || runIds.includes(id) ? id : null);
  const cliCmd = novaCommand('nova verify', { args: [pathWord(capsulePath)] });
  const reasons = new Map(result ? buildTrustChecks(result).map(c => [c.id, c.reason]) : []);

  return (
    <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
      <p className="text-[10px] font-semibold uppercase tracking-wider text-[var(--color-text-faint)]">
        Capsule Integrity Verify
      </p>
      <p className="text-xs text-[var(--color-text-muted)]">
        Verify a capsule's cryptographic seal — DSSE signature (ECDSA P-256), RFC 3161 timestamp, and
        Merkle log inclusion. Without a local novaseal.yaml the capsule is verified from its own
        files, as `nova verify` does. (ADR-0041)
      </p>

      <div className="flex items-end gap-2">
        <div className="flex-1 space-y-1">
          <label className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">
            Run ID
          </label>
          <SuggestInput
            aria-label="Run ID"
            value={runId}
            onChange={setRunId}
            suggestions={runIds}
            placeholder="01KRK8..."
            className={inputClass}
            onEnter={verify}
          />
        </div>
        <button
          onClick={verify}
          disabled={loading || !runId.trim()}
          className={clsx(
            'text-xs font-mono px-4 py-1.5 rounded border transition-colors shrink-0',
            loading || !runId.trim()
              ? 'border-[var(--color-border)] text-[var(--color-text-faint)] cursor-not-allowed'
              : 'border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[var(--color-accent)] hover:text-[var(--color-accent-fg)]',
          )}
        >
          {loading ? 'verifying…' : 'Verify capsule'}
        </button>
      </div>

      {/* CLI reference */}
      <div className="relative rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] pl-3 pr-24 py-2">
        <pre className="text-[11px] font-mono text-[var(--color-text-muted)] whitespace-pre-wrap">{cliCmd}</pre>
        <div className="absolute top-1.5 right-1.5">
          <CopyButton text={cliCmd} label="CLI" />
        </div>
      </div>
      <p className="text-[10px] text-[var(--color-text-faint)]">
        Reproduces these checks offline.{!capsulePath && ` Replace ${CAPSULE_PLACEHOLDER} with the run’s capsule directory.`}
      </p>

      <OperationStatus busy={loading} name="Capsule verification" done={result ? capsuleVerdict(result) : null} />
      {error && (
        <p role="alert" className="text-xs text-[var(--color-status-failure)]">Error: {error}</p>
      )}

      {result && (
        <div className={clsx(
          'rounded border p-3 space-y-2',
          result.sealed === false && (result.tampered || result.inconsistent)
            ? 'border-[color-mix(in_oklab,var(--color-status-failure)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-failure)_8%,transparent)]'
            : result.sealed === false
            ? 'border-[color-mix(in_oklab,var(--color-status-pending)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-pending)_6%,transparent)]'
            : result.configured === false && result.signature_ok === undefined
              ? 'border-[color-mix(in_oklab,var(--color-status-pending)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-pending)_6%,transparent)]'
              : result.valid
                ? 'border-[color-mix(in_oklab,var(--color-status-success)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-success)_8%,transparent)]'
                : 'border-[color-mix(in_oklab,var(--color-status-failure)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-failure)_8%,transparent)]',
        )}>
          {result.sealed === false ? (
            <div className="space-y-1">
              {result.unsealed && <UnsealedBadge />}
              <p className={clsx('text-xs', result.tampered || result.inconsistent
                ? 'text-[var(--color-status-failure)]'
                : 'text-[var(--color-status-pending)]')}
              >
                {missingSeal(result) === 'removed-on-purpose'
                  ? result.message
                  : `${MISSING_SEAL_WORDS[missingSeal(result)]} — ${result.message}`}
              </p>
              {result.unseal && (
                <p className="text-[10px] font-mono text-[var(--color-text-muted)] break-words">
                  {result.unseal.unsealed_by}, {result.unseal.unsealed_at}: {result.unseal.reason}
                </p>
              )}
            </div>
          ) : result.configured === false && result.signature_ok === undefined ? (
            <p className="text-xs text-[var(--color-status-pending)]">{result.message}</p>
          ) : (
            <>
              {result.configured === false && result.message && (
                <p className="text-[10px] text-[var(--color-text-faint)]">{result.message}</p>
              )}
              <div className="space-y-1">
                <CheckRow id="signature" label="Signature (DSSE ECDSA P-256)" ok={result.signature_ok} />
                <CheckRow
                  id="timestamp-token"
                  why={reasons.get('timestamp-token')}
                  label={
                    result.timestamp_trust === 'unanchored'
                      ? 'Timestamp token intact (RFC 3161) — TSA unanchored'
                      : 'Timestamp (RFC 3161)'
                  }
                  ok={result.timestamp_ok}
                />
                <CheckRow
                  id="log-inclusion"
                  label="Merkle log inclusion"
                  ok={logInclusionOk(result)}
                  why={reasons.get('log-inclusion')}
                />
              </div>
              {result.valid && signerNote(result) && (
                <p className="text-[10px] text-[var(--color-status-pending)]">
                  ⚠ {signerNote(result)?.text}
                </p>
              )}
              {result.timestamp_trust === 'unanchored' && (
                <p className="text-[10px] text-[var(--color-status-pending)]">
                  ⚠ The token's time is not trusted: no TSA trust anchor (tsa_ca_certs) validated
                  who issued it.
                </p>
              )}
              {result.sealer_log === 'unverifiable-other-version' && (
                <p className="text-[10px] text-[var(--color-status-pending)]">
                  ⚠ Sealer's log UNVERIFIED: this host's log is a newer root version; list the
                  retired log in previous_merkle_dbs.
                </p>
              )}
              {result.capsule_id && (
                <p className="text-[10px] font-mono text-[var(--color-text-faint)]">
                  capsule_id: {result.capsule_id}
                </p>
              )}
              {result.errors && result.errors.length > 0 && (
                <ul className="text-[10px] text-[var(--color-status-failure)] space-y-0.5 pt-1 border-t border-[color-mix(in_oklab,var(--color-status-failure)_20%,transparent)]">
                  {result.errors.map((e, i) => <li key={i}>✗ {e}</li>)}
                </ul>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}
