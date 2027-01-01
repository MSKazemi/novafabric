// SigstoreSignPanel — mirrors `nova seal sign --backend sigstore` (ADR-0071).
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
import ActionGateNote, { useActionAvailability } from '../../../ui/ActionGateNote';
import { FEATURE_CAPABILITY } from '../../../../lib/featureGate';
import { novaCommand, orPlaceholder, pathWord } from '../../../../lib/shell';
import { useCapsulePath } from '../../../../lib/useCapsulePath';
import ConfirmDialog from '../../ConfirmDialog';
import OperationStatus from '@/components/ui/OperationStatus';

export default function SigstoreSignPanel({ runIds }: { runIds: string[] }) {
  const [capsuleId, setCapsuleId] = useState('');
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<{
    ok: boolean; capsule_id: string; bundle_path: string;
    log_index: number | null; identity: string | null; note: string;
  } & SigstoreTrust | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notInstalled, setNotInstalled] = useState(false);
  // #283: ask the server up front whether the sigstore extra is installed.
  const sigstore = useExtraState(FEATURE_EXTRAS.sigstore);
  const sigstoreMissing = sigstore.state === 'unavailable';
  const gate = useActionAvailability(FEATURE_CAPABILITY.sigstoreSign);
  const blocked = sigstoreMissing || !gate.enabled;

  const inputClass =
    `${FIELD_EDGE} w-full text-xs rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono focus:outline-none`;

  // Signing publishes to a public log that keeps the entry, so it is asked first.
  const [confirming, setConfirming] = useState(false);
  const ask = useCallback(() => {
    if (capsuleId.trim()) setConfirming(true);
  }, [capsuleId]);

  const sign = useCallback(async () => {
    const id = capsuleId.trim();
    setConfirming(false);
    if (!id) return;
    setLoading(true);
    setError(null);
    setResult(null);
    setNotInstalled(false);
    try {
      const res = await api.sigstoreSign(id);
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

  // `nova seal sign` signs the bytes of the file it is given. The server route
  // signs the first of manifest.json / capsule.json / capsule.yaml it finds
  // (sigstore_signing_payload), and `nova capture` writes capsule.yaml, so that
  // is the file whose signature `nova verify --backend sigstore` will check.
  const dir = useCapsulePath(runIds.includes(capsuleId.trim()) ? capsuleId.trim() : null);
  const cliCmd = novaCommand('nova seal sign', {
    args: [dir ? pathWord(`${dir}/capsule.yaml`) : { literal: '<capsule_dir>/capsule.yaml' }],
    options: [['--backend', 'sigstore'], ['--capsule-id', orPlaceholder(capsuleId.trim(), 'capsule_id')]],
  });

  const unavailable = (
    <FeatureUnavailable
      feature="Sigstore keyless signing"
      reason={
        sigstore.state === 'unavailable' && sigstore.missing.length > 0
          ? `the sigstore extra is not installed on this server (missing: ${sigstore.missing.join(', ')})`
          : 'the sigstore extra is not installed on this server'
      }
      enable={sigstore.state === 'unavailable' ? sigstore.install : installCommand(FEATURE_EXTRAS.sigstore)}
      cli={cliCmd}
    />
  );

  // The server signs a flagged capsule too, so a stored bundle must not look like a pass.
  const problems = result ? captureProblems(result) : [];
  const flagged = problems.length > 0 || result?.seal_check === 'invalid';
  const tone = flagged ? 'var(--color-status-failure)' : 'var(--color-status-success)';

  return (
    <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
      <p className="text-[10px] font-semibold uppercase tracking-wider text-[var(--color-text-faint)]">
        Sigstore Keyless Sign (nova seal sign --backend sigstore)
      </p>
      <p className="text-xs text-[var(--color-text-muted)]">
        Sign a capsule artifact using Sigstore keyless signing — obtains a short-lived
        Fulcio certificate via OIDC and records an inclusion proof in Rekor. (ADR-0071)
      </p>

      {sigstoreMissing && unavailable}

      <div className="flex items-end gap-2">
        <div className="flex-1 space-y-1">
          <label className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">
            Capsule ID
          </label>
          <SuggestInput
            aria-label="Capsule ID to sign"
            value={capsuleId}
            onChange={setCapsuleId}
            suggestions={runIds}
            placeholder="01KRK8..."
            className={inputClass}
            onEnter={blocked ? undefined : ask}
          />
        </div>
        <button
          onClick={ask}
          disabled={loading || !capsuleId.trim() || blocked}
          className={clsx(
            'text-xs font-mono px-4 py-1.5 rounded border transition-colors shrink-0',
            loading || !capsuleId.trim() || blocked
              ? 'border-[var(--color-border)] text-[var(--color-text-faint)] cursor-not-allowed'
              : 'border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[var(--color-accent)] hover:text-[var(--color-accent-fg)]',
          )}
        >
          {loading ? 'signing… (~10s)' : 'Sign with Sigstore'}
        </button>
      </div>
      <ActionGateNote availability={gate} />
      <ConfirmDialog
        open={confirming}
        title="Sign with Sigstore?"
        description={`Signing ${capsuleId.trim()} adds an entry to Sigstore's public transparency log (Rekor), with the signing identity in its certificate. The entry cannot be removed.`}
        cliEquivalent={cliCmd}
        confirmLabel="Sign and publish"
        onConfirm={sign}
        onCancel={() => setConfirming(false)}
      />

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

      <OperationStatus busy={loading} name="Sigstore signing" done={result ? result.ok || 'Sigstore signing failed.' : null} />
      {error && (
        <p role="alert" className="text-xs text-[var(--color-status-failure)]">Error: {error}</p>
      )}

      {result && (
        <div
          className="rounded border p-3 space-y-1.5"
          style={{
            borderColor: `color-mix(in oklab, ${tone} 30%, transparent)`,
            backgroundColor: `color-mix(in oklab, ${tone} 8%, transparent)`,
          }}
        >
          <p className="text-xs font-mono font-bold" style={{ color: tone }}>
            {flagged ? '⚠ Sigstore bundle stored, but the capsule is flagged' : '✓ Sigstore bundle stored'}
          </p>
          <p className="text-[11px] font-mono text-[var(--color-text-muted)]">{sealLine(result)}</p>
          {problems.map((problem) => (
            <p key={problem} className="text-[11px] text-[var(--color-status-failure)]">
              {problem}
            </p>
          ))}
          <p className="text-[11px] font-mono text-[var(--color-text-faint)] break-all">
            path: {result.bundle_path}
          </p>
          {result.log_index !== null && (
            <p className="text-[11px] font-mono text-[var(--color-text-muted)]">
              rekor log index: {result.log_index}
            </p>
          )}
          {result.identity !== null && (
            <p className="text-[11px] font-mono text-[var(--color-text-muted)]">
              identity: {result.identity}
            </p>
          )}
          <p className="text-[10px] text-[var(--color-text-faint)]">{result.note}</p>
        </div>
      )}
    </div>
  );
}
