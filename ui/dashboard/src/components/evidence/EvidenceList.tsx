import { useState, useCallback } from 'react';
import { clsx } from 'clsx';
import { api } from '../../lib/api';
import { downloadEvidenceBundle } from '../../lib/evidenceDownload';
import type { EvidenceSummary, VerifyResult } from '../../lib/api';
import { contentBadge, refusedAsInvalid, signerBadge } from '../../lib/evidenceVerdict';
import type { Tab } from '../dashboard/Sidebar';
import TruncationNotice from '../ui/TruncationNotice';
import EmptyState from '../ui/EmptyState';
import { shortId } from '../../lib/shortId';

function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

function relativeTime(iso: string): string {
  if (!iso) return '—';
  const diffMs = Date.now() - new Date(iso).getTime();
  const diffMin = Math.floor(diffMs / 60_000);
  if (diffMin < 2) return 'just now';
  if (diffMin < 60) return `${diffMin} min ago`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `${diffHr}h ago`;
  return `${Math.floor(diffHr / 24)}d ago`;
}

function CheckBadge({ label, ok, title }: { label: string; ok: boolean | null; title?: string }) {
  if (ok === null) {
    return (
      <span title={title} className="inline-flex items-center gap-0.5 px-1 py-0.5 rounded text-[9px] font-mono bg-[var(--color-bg-raised)] text-[var(--color-text-faint)] border border-[var(--color-border)]">
        {label} –<span className="sr-only">: not established</span>
      </span>
    );
  }
  return (
    <span
      title={title}
      className={clsx(
        'inline-flex items-center gap-0.5 px-1 py-0.5 rounded text-[9px] font-mono border',
        ok
          ? 'bg-[color-mix(in_oklab,var(--color-status-success)_10%,transparent)] text-[var(--color-status-success)] border-[color-mix(in_oklab,var(--color-status-success)_30%,transparent)]'
          : 'bg-[color-mix(in_oklab,var(--color-status-failure)_10%,transparent)] text-[var(--color-status-failure)] border-[color-mix(in_oklab,var(--color-status-failure)_30%,transparent)]',
      )}
    >
      {label} {ok ? '✓' : '✗'}
      {/* The glyph and colour alone carry the verdict visually; say it in words. */}
      <span className="sr-only">{ok ? ': passed' : ': failed'}</span>
    </span>
  );
}

interface Props {
  bundles: EvidenceSummary[];
  /** Bundles on disk, when the server listed fewer than that. */
  total?: number | null;
  selectedId: string | null;
  onSelect: (bundleId: string) => void;
  onRefresh: () => void;
  onNavigate?: (tab: Tab) => void;
}

export default function EvidenceList({ bundles, total = null, selectedId, onSelect, onRefresh, onNavigate }: Props) {
  const [verifyResults, setVerifyResults] = useState<Record<string, VerifyResult>>({});
  const [verifying, setVerifying] = useState<Set<string>>(new Set());
  const [verifyErrors, setVerifyErrors] = useState<Record<string, string>>({});
  // Bundles the verifier refused as "not valid": a verdict, with no per-check results.
  const [refused, setRefused] = useState<Record<string, string>>({});
  const [downloading, setDownloading] = useState<Set<string>>(new Set());
  const [downloadErrors, setDownloadErrors] = useState<Record<string, string>>({});

  // Mints a single-use ticket (header auth), then downloads with ?ticket= — never the token.
  const handleDownload = useCallback(async (bundleId: string) => {
    setDownloading((prev) => new Set(prev).add(bundleId));
    setDownloadErrors((prev) => {
      const next = { ...prev };
      delete next[bundleId];
      return next;
    });
    try {
      await downloadEvidenceBundle(bundleId);
    } catch (e) {
      setDownloadErrors((prev) => ({
        ...prev,
        [bundleId]: `Download failed: ${e instanceof Error ? e.message : String(e)}`,
      }));
    } finally {
      setDownloading((prev) => {
        const next = new Set(prev);
        next.delete(bundleId);
        return next;
      });
    }
  }, []);

  const handleVerify = useCallback(async (bundleId: string) => {
    setVerifying((prev) => new Set(prev).add(bundleId));
    setVerifyErrors((prev) => {
      const next = { ...prev };
      delete next[bundleId];
      return next;
    });
    try {
      const result = await api.verifyEvidence(bundleId);
      setVerifyResults((prev) => ({ ...prev, [bundleId]: result }));
    } catch (e) {
      const invalid = refusedAsInvalid(e);
      if (invalid !== null) {
        setRefused((prev) => ({ ...prev, [bundleId]: invalid }));
      } else {
        // No verdict came back: say so. It is not an "invalid" bundle.
        setVerifyErrors((prev) => ({ ...prev, [bundleId]: e instanceof Error ? e.message : String(e) }));
      }
    } finally {
      setVerifying((prev) => {
        const next = new Set(prev);
        next.delete(bundleId);
        return next;
      });
      // The Verify button is replaced by the result badges; if it held focus,
      // keyboard focus fell to <body>. Put it back on this bundle's row.
      // setTimeout, not requestAnimationFrame: runs after React commits the
      // badges and exists in every environment (jsdom included).
      setTimeout(() => {
        if (document.activeElement === document.body || document.activeElement === null) {
          document.getElementById(`evidence-select-${bundleId}`)?.focus();
        }
      }, 0);
    }
  }, []);

  return (
    <div className="flex flex-col h-full">
      {/* Header */}
      <div className="flex items-center justify-between px-4 py-2 border-b border-[var(--color-border)] shrink-0">
        <span className="text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] font-semibold">
          Evidence Bundles
        </span>
        <div className="flex items-center gap-2">
          {onNavigate && (
            <button
              onClick={() => onNavigate('commands')}
              className="text-[10px] px-2 py-1 rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:bg-[var(--color-bg-raised)] transition-colors"
            >
              <span aria-hidden="true">↗</span> Export evidence
            </button>
          )}
          <button
            onClick={onRefresh}
            title="Refresh evidence list (r)"
            className="text-[10px] px-2 py-1 rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:bg-[var(--color-bg-raised)] transition-colors"
          >
            <span aria-hidden="true">↺</span> Refresh
          </button>
        </div>
      </div>

      {/* Table */}
      <div className="relative flex-1 overflow-auto" tabIndex={0} role="region" aria-label="Evidence bundles">
        {bundles.length === 0 ? (
          <EmptyState
            message="No evidence bundles found."
            cliCommand="nova export-evidence '<capsule>' --output '<zip>' --key ~/.novafabric/keys/signing_key.pem"
            variant="fill"
          />
        ) : (
          <table className="w-full text-xs">
            <thead>
              <tr className="border-b border-[var(--color-border)]">
                <th className="px-3 py-2 text-left text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] font-medium w-8">
                  Status
                </th>
                <th className="px-3 py-2 text-left text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] font-medium">
                  Run ID
                </th>
                <th className="px-3 py-2 text-left text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] font-medium w-36">
                  Created
                </th>
                <th className="px-3 py-2 text-right text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] font-medium w-20">
                  Size
                </th>
                <th className="px-3 py-2 text-left text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] font-medium w-40">
                  Integrity
                </th>
                <th className="px-3 py-2 w-8"><span className="sr-only">Download</span></th>
              </tr>
            </thead>
            <tbody>
              {bundles.map((b) => {
                const isSelected = b.bundle_id === selectedId;
                const isDownloading = downloading.has(b.bundle_id);
                const downloadError = downloadErrors[b.bundle_id];
                const isVerifying = verifying.has(b.bundle_id);
                const result = verifyResults[b.bundle_id];
                return (
                  <tr
                    key={b.bundle_id}
                    onClick={() => onSelect(b.bundle_id)}
                    className={clsx(
                      'border-b border-[var(--color-border)] cursor-pointer transition-colors',
                      isSelected
                        ? 'bg-[var(--color-bg-raised)]'
                        : 'hover:bg-[color-mix(in_oklab,var(--color-bg-raised)_60%,transparent)]',
                    )}
                  >
                    <td className="px-3 py-2.5 text-center">
                      <span
                        title="Manifest integrity check — SHA-256 of manifest.json matches its own manifest_hash field. Not a full signature verify."
                        className={clsx(
                          'text-sm font-bold',
                          b.verified ? 'text-[var(--color-status-success)]' : 'text-[var(--color-status-failure)]',
                        )}
                      >
                        <span aria-hidden="true">{b.verified ? '✓' : '✗'}</span>
                        <span className="sr-only">{b.verified ? 'Manifest hash matches' : 'Manifest hash mismatch'}</span>
                      </span>
                    </td>
                    <td className="px-3 py-2.5 font-mono" title={b.run_id}>
                      {/* Row click is mouse-only; this button is the keyboard path. */}
                      <button
                        type="button"
                        id={`evidence-select-${b.bundle_id}`}
                        onClick={(e) => { e.stopPropagation(); onSelect(b.bundle_id); }}
                        aria-current={isSelected ? 'true' : undefined}
                        // Starts with the text on screen, so a voice command that reads it out
                        // finds the button (WCAG 2.5.3); the full id is the cell's title.
                        aria-label={`${shortId(b.run_id, 20)}: show details for run ${b.run_id}`}
                        className="font-mono text-left hover:underline"
                      >
                        {shortId(b.run_id, 20)}
                      </button>
                    </td>
                    <td className="px-3 py-2.5 text-[var(--color-text-muted)]" title={b.timestamp}>
                      {relativeTime(b.timestamp)}
                    </td>
                    <td className="px-3 py-2.5 text-right text-[var(--color-text-faint)] font-mono">
                      {formatBytes(b.size_bytes)}
                    </td>
                    <td
                      className="px-3 py-2.5"
                      onClick={(e) => e.stopPropagation()}
                    >
                      {/* Polite live region: the verdict is announced when it arrives. */}
                      <div aria-live="polite">
                      {refused[b.bundle_id] ? (
                        <div className="flex items-center gap-1 flex-wrap">
                          <CheckBadge label="invalid" ok={false} title={refused[b.bundle_id]} />
                          <span className="basis-full text-[10px] text-[var(--color-status-failure)] break-words">
                            {`Verification FAILED: ${refused[b.bundle_id]}`}
                          </span>
                        </div>
                      ) : result ? (
                        <div className="flex items-center gap-1 flex-wrap">
                          <CheckBadge
                            label={result.valid ? 'valid' : 'invalid'}
                            ok={result.valid}
                            title={result.errors.length ? result.errors.join('\n') : undefined}
                          />
                          {[contentBadge(result), signerBadge(result)].map(
                            (badge) => badge && <CheckBadge key={badge.label} {...badge} />,
                          )}
                          <CheckBadge label="sig" ok={result.signature_ok} />
                          <CheckBadge
                            label={result.timestamp_trust === 'unanchored' ? 'tsr unanchored' : 'tsr'}
                            ok={result.timestamp_ok}
                          />
                          <CheckBadge label="log" ok={result.log_integrity_ok} />
                          {/* In words, not in a tooltip: a selection must never read as the whole. */}
                          {result.valid && result.scope_note && (
                            <span className="basis-full text-[10px] text-[var(--color-status-pending)] break-words">{result.scope_note}.</span>
                          )}
                        </div>
                      ) : (
                        <button
                          onClick={() => handleVerify(b.bundle_id)}
                          disabled={isVerifying}
                          title="Run the nova verify recipe server-side (digests, manifest_hash, every DSSE signature, signed subjects, signer trust) + RFC 3161 TSR + Merkle log"
                          className={clsx(
                            'text-[10px] px-2 py-0.5 rounded border transition-colors',
                            isVerifying
                              ? 'border-[var(--color-border)] text-[var(--color-text-faint)] cursor-wait'
                              : 'border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-accent)] hover:border-[var(--color-accent)]',
                          )}
                        >
                          {isVerifying ? <span aria-hidden="true">…</span> : 'Verify'}
                          {isVerifying && <span className="sr-only">Verifying</span>}
                        </button>
                      )}
                      {!result && verifyErrors[b.bundle_id] && (
                        <span className="block text-[10px] text-[var(--color-status-pending)]">
                          Not verified: {verifyErrors[b.bundle_id]}
                        </span>
                      )}
                      </div>
                    </td>
                    <td
                      className="px-3 py-2.5 text-center"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <button
                        type="button"
                        onClick={() => handleDownload(b.bundle_id)}
                        disabled={isDownloading}
                        aria-busy={isDownloading || undefined}
                        title={downloadError ?? 'Download bundle'}
                        aria-label={`Download bundle for run ${b.run_id}`}
                        className="text-[var(--color-text-faint)] hover:text-[var(--color-accent)] transition-colors text-sm disabled:cursor-wait"
                      >
                        <span aria-hidden="true">{isDownloading ? '…' : '↓'}</span>
                      </button>
                      {downloadError && (
                        <span role="alert" className="block text-[10px] text-[var(--color-status-failure)]">
                          {downloadError}
                        </span>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>
      <TruncationNotice
        shown={bundles.length}
        total={total}
        hasMore={false}
        hint="Only the newest bundles are listed."
      />
    </div>
  );
}
