import { useCopyText } from '../../lib/useCopyText';
import { useState, useEffect, useRef } from 'react';
import { api } from '../../lib/api';
import { bundleVerdict, refusedAsInvalid } from '../../lib/evidenceVerdict';
import { downloadEvidenceBundle } from '../../lib/evidenceDownload';
import type { EvidenceDetail } from '../../lib/api';
import { ErrorBox } from '../dashboard/helpers';
import CliEquivalent from '../ui/CliEquivalent';
import { novaCommand } from '../../lib/shell';

interface VerifyState {
  // The verdict of the server's verifier (POST /api/evidence/{id}/verify) -- the same
  // recipe as `nova verify <bundle>.zip`. The browser never verifies on its own: a
  // single DSSE signature check here would ignore every member digest.
  // `none`: no verdict came back (a refusal, a timeout, a lost connection). It is not a `fail`.
  status: 'idle' | 'running' | 'pass' | 'warn' | 'fail' | 'none';
  message: string;
  details: string[];
}

function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

interface Props {
  bundleId: string;
  onBack: () => void;
}

export default function EvidenceDetailPanel({ bundleId, onBack }: Props) {
  const [detail, setDetail] = useState<EvidenceDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [verify, setVerify] = useState<VerifyState>({ status: 'idle', message: '', details: [] });
  const [showFiles, setShowFiles] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const clip = useCopyText();
  const copyState = clip.stateOf();

  useEffect(() => {
    setLoading(true);
    setError(null);
    setVerify({ status: 'idle', message: '', details: [] });
    setDownloadError(null);
    api.getEvidenceDetail(bundleId)
      .then(setDetail)
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setLoading(false));
  }, [bundleId]);

  // The row that opened this view and the Verify button both leave when their work is
  // done. If one had the focus, it goes to what came in its place, not to the page.
  const backRef = useRef<HTMLButtonElement>(null);
  const verdictRef = useRef<HTMLDivElement>(null);
  const answered = verify.status === 'pass' || verify.status === 'warn'
    || verify.status === 'fail' || verify.status === 'none';
  useEffect(() => {
    if (!detail || document.activeElement !== document.body) return;
    (answered ? verdictRef : backRef).current?.focus({ preventScroll: true });
  }, [detail, answered]);

  async function handleDownload() {
    setDownloading(true);
    setDownloadError(null);
    try {
      await downloadEvidenceBundle(bundleId);
    } catch (e) {
      setDownloadError(`Download failed: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setDownloading(false);
    }
  }

  async function handleVerify() {
    if (!detail) return;
    setVerify({ status: 'running', message: '', details: [] });
    try {
      setVerify(bundleVerdict(await api.verifyEvidence(bundleId)));
    } catch (e) {
      const invalid = refusedAsInvalid(e);
      setVerify(
        invalid !== null
          ? { status: 'fail', message: `Verification FAILED: ${invalid}`, details: [] }
          : { status: 'none', message: e instanceof Error ? e.message : String(e), details: [] },
      );
    }
  }

  if (loading) {
    return (
      <div className="flex items-center justify-center h-full text-[var(--color-text-faint)] text-sm">
        Loading…
      </div>
    );
  }

  if (error || !detail) {
    return (
      <div className="p-4 text-sm text-[var(--color-status-failure)]">
        {error ?? 'Bundle not found.'}
      </div>
    );
  }

  return (
    <div className="flex flex-col h-full overflow-auto">
      {/* Header */}
      <div className="flex items-center gap-3 px-4 py-2 border-b border-[var(--color-border)] shrink-0">
        <button
          ref={backRef}
          onClick={onBack}
          className="text-xs text-[var(--color-text-muted)] hover:text-[var(--color-text)] transition-colors"
        >
          ← Bundles
        </button>
        <span className="text-[var(--color-border)]">|</span>
        <code className="text-xs font-mono text-[var(--color-text-faint)] truncate" title={detail.bundle_id}>
          {detail.bundle_id}
        </code>
        {downloadError && (
          <ErrorBox size="line" message={downloadError} className="ml-auto" />
        )}
        {/* Mints a single-use ticket (header auth), then downloads with ?ticket= — never the token. */}
        <button
          type="button"
          onClick={handleDownload}
          disabled={downloading}
          aria-busy={downloading || undefined}
          className={`${downloadError ? '' : 'ml-auto '}text-xs px-2 py-1 rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:bg-[var(--color-bg-raised)] transition-colors disabled:cursor-wait disabled:opacity-60`}
        >
          <span aria-hidden="true">↓</span> {downloading ? 'Preparing…' : 'Download'}
        </button>
      </div>

      <div className="p-4 space-y-4 flex-1">
        {/* Meta */}
        <div className="grid grid-cols-3 gap-3 text-xs">
          <div>
            <div className="text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] mb-1">Run ID</div>
            <code className="font-mono break-all text-[var(--color-text)]" title={detail.run_id}>
              {detail.run_id.length > 24 ? `${detail.run_id.slice(0, 24)}…` : detail.run_id}
            </code>
          </div>
          <div>
            <div className="text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] mb-1">Size</div>
            <span>{formatBytes(detail.size_bytes)}</span>
          </div>
          <div>
            <div className="text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] mb-1">Created</div>
            <span>{detail.timestamp ? new Date(detail.timestamp).toLocaleString() : '—'}</span>
          </div>
        </div>

        {/* Verify section */}
        <div className="border border-[var(--color-border)] rounded p-3 space-y-2">
          <div className="text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] font-semibold">
            Cryptographic Verification
          </div>

          {/* Signing key fingerprint: the key whose signature verified, per the server. */}
          {detail.signing_key_fingerprint ? (
            <div className="flex items-center gap-2 text-xs">
              <span className="text-[var(--color-text-faint)]">Signer key:</span>
              <code
                className="min-w-0 break-all font-mono bg-[var(--color-bg-raised)] px-1.5 py-0.5 rounded text-[var(--color-text)]"
                title="SHA-256 of the public key whose signature verified"
              >
                {detail.signing_key_fingerprint}
              </code>
              <button
                onClick={() => void clip.copy(detail.signing_key_fingerprint!)}
                className="text-[var(--color-text-faint)] hover:text-[var(--color-text)] text-[10px]"
                title="Copy fingerprint"
              >
                {copyState === 'copied' ? 'Copied' : copyState === 'failed' ? 'Copy failed' : '⎘'}
              </button>
              <span className="sr-only" aria-live="polite">{clip.message}</span>
            </div>
          ) : (
            <p className="text-xs text-[var(--color-text-faint)]">No signature verified for this bundle.</p>
          )}

          {/* Always there, so that the verdict is announced when it arrives. */}
          <div ref={verdictRef} role="status" tabIndex={-1} className="space-y-2">
          {verify.status === 'pass' && (
            <div className="rounded p-2 bg-[color-mix(in_oklab,var(--color-status-success)_12%,transparent)] text-[var(--color-status-success)] text-xs">
              ✓ {verify.message}
            </div>
          )}
          {verify.status === 'warn' && (
            <div className="rounded p-2 bg-[color-mix(in_oklab,var(--color-status-pending)_12%,transparent)] text-[var(--color-status-pending)] text-xs">
              ⚠ {verify.message}
            </div>
          )}
          {verify.status === 'fail' && (
            <div className="rounded p-2 bg-[color-mix(in_oklab,var(--color-status-failure)_12%,transparent)] text-[var(--color-status-failure)] text-xs">
              ✗ {verify.message}
            </div>
          )}
          {verify.status === 'none' && (
            <div className="rounded p-2 bg-[var(--color-bg-raised)] text-[var(--color-text)] text-xs [overflow-wrap:anywhere]">
              Not verified: {verify.message}. The check gave no result, so this says nothing about the bundle.
            </div>
          )}
          {verify.details.length > 0 && (
            <ul className="text-[11px] font-mono text-[var(--color-text-muted)] list-disc pl-5 max-h-32 overflow-auto [overflow-wrap:anywhere]">
              {verify.details.map((d) => <li key={d}>{d}</li>)}
            </ul>
          )}
          </div>

          {/* The server's folder depends on its environment; the downloaded file's name does not. */}
          <CliEquivalent command={novaCommand('nova verify', { args: [`evidence-${bundleId}.zip`] })} note="on the downloaded bundle" />

          {(verify.status === 'idle' || verify.status === 'running' || verify.status === 'none') && (
            <button
              onClick={handleVerify}
              disabled={verify.status === 'running'}
              className="text-xs px-3 py-1.5 rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:bg-[var(--color-bg-raised)] disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
            >
              {verify.status === 'running' ? 'Verifying…' : '⊛ Verify bundle'}
            </button>
          )}
        </div>

        {/* DSSE statement */}
        {Object.keys(detail.dsse_statement).length > 0 && (
          <div className="space-y-1">
            <div className="text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] font-semibold">
              DSSE Statement
            </div>
            <pre className="bg-[var(--color-bg-raised)] p-3 rounded text-[11px] font-mono overflow-auto max-h-48 text-[var(--color-text)]">
              {JSON.stringify(detail.dsse_statement, null, 2)}
            </pre>
          </div>
        )}

        {/* Outside the file list, so it is read while the list is closed. */}
        {!!detail.withheld_files && (
          <p className="text-xs text-[var(--color-text-muted)]">
            {detail.withheld_files === 1 ? '1 hidden file is' : `${detail.withheld_files} hidden files are`}
            {' '}not shown to this token. A token with the admin scope sees every file.
          </p>
        )}

        {/* Files */}
        <details
          open={showFiles}
          onToggle={(e) => setShowFiles((e.target as HTMLDetailsElement).open)}
        >
          <summary className="text-xs text-[var(--color-text-muted)] cursor-pointer hover:text-[var(--color-text)] select-none">
            {detail.files.length} files {detail.withheld_files ? 'listed' : 'in bundle'}
          </summary>
          <div className="mt-2 space-y-px">
            {detail.files.map((f) => (
              <div key={f.path} className="flex items-center justify-between text-[11px] font-mono text-[var(--color-text-faint)] py-0.5">
                <span className="truncate">{f.path}</span>
                <span className="ml-4 shrink-0">{formatBytes(f.size_bytes)}</span>
              </div>
            ))}
          </div>
        </details>
      </div>
    </div>
  );
}
