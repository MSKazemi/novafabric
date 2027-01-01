// SigstoreVerifyPanel — mirrors `nova verify --backend sigstore` (ADR-0071).
// Extracted verbatim from SealTab.tsx (dashboard-modernization split).
import { useCallback, useState } from 'react';
import { clsx } from 'clsx';
import { api } from '../../../../lib/api';
import { captureProblems, sealLine, type SigstoreTrust } from './sigstoreTrust';
import { SuggestInput } from '../../../ui/SuggestInput';
import CopyButton from '../../../ui/CopyButton';
import FeatureUnavailable from '../../../ui/FeatureUnavailable';
import { FEATURE_EXTRAS, installCommand, useExtraState } from '../../../../lib/capabilities';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import { novaCommand, orPlaceholder } from '../../../../lib/shell';
import { useCapsuleWord } from '../../../../lib/useCapsulePath';
import OperationStatus from '@/components/ui/OperationStatus';

export default function SigstoreVerifyPanel({ runIds }: { runIds: string[] }) {
  const [capsuleId, setCapsuleId] = useState('');
  const [loading, setLoading] = useState(false);
  const [answer, setResult] = useState<{
    ok: boolean; capsule_id: string; valid: boolean;
    identity: string | null; rekor_log_index: number | null; error: string | null;
    signature_valid?: boolean;
  } & SigstoreTrust | null>(null);
  // The id the result on screen was asked for: hidden once the field names another.
  const [askedFor, setAskedFor] = useState('');
  const result = askedFor === capsuleId.trim() ? answer : null;
  const capsule = useCapsuleWord(capsuleId, runIds, askedFor);
  const [error, setError] = useState<string | null>(null);
  const [notInstalled, setNotInstalled] = useState(false);
  // #283: ask the server up front whether the sigstore extra is installed.
  const sigstore = useExtraState(FEATURE_EXTRAS.sigstore);
  const sigstoreMissing = sigstore.state === 'unavailable';

  const inputClass =
    `${FIELD_EDGE} w-full text-xs rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono focus:outline-none`;

  const verify = useCallback(async () => {
    const id = capsuleId.trim();
    if (!id) return;
    setLoading(true);
    setError(null);
    setResult(null);
    setNotInstalled(false);
    setAskedFor(id);
    try {
      const res = await api.sigstoreVerify(id);
      setResult(res);
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      if (msg.includes('501') || msg.toLowerCase().includes('not installed')) {
        setNotInstalled(true);
      } else {
        setError(msg);
      }
    } finally {
      setLoading(false);
    }
  }, [capsuleId]);

  // `nova verify` takes the capsule directory as its positional argument.
  const cliCmd = novaCommand('nova verify', {
    args: [capsule],
    options: [['--backend', 'sigstore'], ['--capsule-id', orPlaceholder(capsuleId.trim(), 'capsule_id')]],
    optionsFirst: true,
  });

  const unavailable = (
    <FeatureUnavailable
      feature="Sigstore bundle verification"
      reason={
        sigstore.state === 'unavailable' && sigstore.missing.length > 0
          ? `the sigstore extra is not installed on this server (missing: ${sigstore.missing.join(', ')})`
          : 'the sigstore extra is not installed on this server'
      }
      enable={sigstore.state === 'unavailable' ? sigstore.install : installCommand(FEATURE_EXTRAS.sigstore)}
      cli={cliCmd}
    />
  );

  return (
    <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
      <p className="text-[10px] font-semibold uppercase tracking-wider text-[var(--color-text-faint)]">
        Sigstore Bundle Verify (nova verify --backend sigstore)
      </p>
      <p className="text-xs text-[var(--color-text-muted)]">
        Verify a stored Sigstore bundle — checks the Fulcio certificate, signature,
        and Rekor inclusion proof offline. (ADR-0071)
      </p>

      {sigstoreMissing && unavailable}

      <div className="flex items-end gap-2">
        <div className="flex-1 space-y-1">
          <label className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">
            Capsule ID
          </label>
          <SuggestInput
            aria-label="Capsule ID to verify"
            value={capsuleId}
            onChange={setCapsuleId}
            suggestions={runIds}
            placeholder="01KRK8..."
            className={inputClass}
            onEnter={sigstoreMissing ? undefined : verify}
          />
        </div>
        <button
          onClick={verify}
          disabled={loading || !capsuleId.trim() || sigstoreMissing}
          className={clsx(
            'text-xs font-mono px-4 py-1.5 rounded border transition-colors shrink-0',
            loading || !capsuleId.trim() || sigstoreMissing
              ? 'border-[var(--color-border)] text-[var(--color-text-faint)] cursor-not-allowed'
              : 'border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[var(--color-accent)] hover:text-[var(--color-accent-fg)]',
          )}
        >
          {loading ? 'verifying…' : 'Verify Sigstore Bundle'}
        </button>
      </div>

      {/* CLI reference */}
      <div className="relative rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] pl-3 pr-24 py-2">
        <pre className="text-[11px] font-mono text-[var(--color-text-muted)] whitespace-pre-wrap">
          {cliCmd}
        </pre>
        <div className="absolute top-1.5 right-1.5">
          <CopyButton text={cliCmd} label="CLI" />
        </div>
      </div>

      {/* The server stays authoritative: a 501 after the fact gets the same state. */}
      {notInstalled && !sigstoreMissing && unavailable}

      <OperationStatus busy={loading} name="Sigstore verification" done={result ? (result.valid ? 'Sigstore verification: valid, signer identity not checked.' : result.ok ? 'Sigstore verification: invalid.' : 'Sigstore verification failed.') : null} />
      {error && (
        <p role="alert" className="text-xs text-[var(--color-status-failure)]">Error: {error}</p>
      )}

      {result && !result.ok && result.error && result.error.includes('No Sigstore bundle') ? (
        <div className="rounded border border-[color-mix(in_oklab,var(--color-status-pending)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-pending)_6%,transparent)] px-3 py-2">
          <p className="text-xs text-[var(--color-status-pending)]">
            No Sigstore bundle found for this capsule
          </p>
        </div>
      ) : result && (
        <div
          className={clsx(
            'rounded border p-3 space-y-1.5',
            result.valid
              ? 'border-[color-mix(in_oklab,var(--color-status-success)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-success)_8%,transparent)]'
              : 'border-[color-mix(in_oklab,var(--color-status-failure)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-failure)_8%,transparent)]',
          )}
        >
          <div className="flex items-center gap-2">
            <span
              className={clsx(
                'text-xs font-mono font-bold px-2 py-0.5 rounded',
                result.valid
                  ? 'bg-[color-mix(in_oklab,var(--color-status-success)_12%,transparent)] text-[var(--color-status-success)]'
                  : 'bg-[color-mix(in_oklab,var(--color-status-failure)_12%,transparent)] text-[var(--color-status-failure)]',
              )}
            >
              {result.valid ? 'VALID' : 'INVALID'}
            </span>
          </div>
          {result.valid && (
            // Verification accepts any identity, so VALID says nothing about who signed.
            <p className="text-[11px] text-[var(--color-status-pending)]">
              Signer identity not checked against an expected one.
            </p>
          )}
          {result.ok && (
            <p className="text-[11px] font-mono text-[var(--color-text-muted)]">{sealLine(result)}</p>
          )}
          {/* With a bad signature `error` names only that, so the flags are listed here. */}
          {result.signature_valid === false &&
            captureProblems(result).map((problem) => (
              <p key={problem} className="text-[11px] text-[var(--color-status-failure)]">
                {problem}
              </p>
            ))}
          {result.identity !== null && (
            <p className="text-[11px] font-mono text-[var(--color-text-muted)]">
              identity: {result.identity}
            </p>
          )}
          {result.rekor_log_index !== null && (
            <p className="text-[11px] font-mono text-[var(--color-text-muted)]">
              rekor log index: {result.rekor_log_index}
            </p>
          )}
          {result.error && (
            <p className="text-[11px] text-[var(--color-status-failure)]">
              {result.error}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
