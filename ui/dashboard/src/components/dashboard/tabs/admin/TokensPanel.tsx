// Token issue dialog + token table row. Extracted verbatim from AdminTab.tsx
// (dashboard-modernization split).
import { useState } from 'react';
import { clsx } from 'clsx';
import { api, type TokenRecord } from '../../../../lib/api';
import { ConfirmDialog } from './helpers';
import Modal from '../../../ui/primitives/Modal';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import { ErrorBox } from '../../helpers';
import OperationStatus from '@/components/ui/OperationStatus';
import { useToast } from '../../../../lib/ToastContext';

// The `nova server` token commands make and revoke another kind of token, in another store.
const NO_ISSUE_COMMAND = 'No CLI command issues a console token.';
const NO_REVOKE_COMMAND = 'No CLI command revokes a console token.';

export function IssueTokenDialog({
  onClose,
  onIssued,
}: {
  onClose: () => void;
  onIssued: () => void;
}) {
  const [label, setLabel] = useState('dashboard-issued');
  const [confirming, setConfirming] = useState(false);
  const [result, setResult] = useState<{ token: string; fingerprint: string; warning: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [copy, setCopy] = useState<'idle' | 'copied' | 'failed'>('idle');

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!label.trim()) return;
    setConfirming(true);
  };

  // The confirm dialog closes when the request ends: until then the button it gives focus
  // back to is disabled, and focus would be lost.
  const handleConfirm = async () => {
    setSubmitting(true);
    setError(null);
    try {
      const r = await api.issueToken(label.trim());
      setResult({ token: r.token, fingerprint: r.fingerprint, warning: r.warning });
      onIssued();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSubmitting(false);
      setConfirming(false);
    }
  };

  const handleCopy = async () => {
    if (!result) return;
    try {
      await navigator.clipboard.writeText(result.token);
      setCopy('copied');
    } catch {
      setCopy('failed');
    }
  };

  // The server shows the token value once. While it is on screen, or on its way, Escape and
  // a click outside do nothing: only Done closes the window.
  return (
    <>
      <Modal title="Issue new token" onClose={onClose} locked={submitting || result !== null}>
        {result ? (
          <div className="space-y-3">
            <div className="rounded border border-[color-mix(in_oklab,var(--color-status-pending)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-pending)_8%,transparent)] p-3 text-xs text-[var(--color-status-pending)]">
              {result.warning}
            </div>
            <div>
              <p className="text-[10px] font-mono text-[var(--color-text-faint)] mb-1">
                Fingerprint: <span className="text-[var(--color-text-muted)]">{result.fingerprint}</span>
              </p>
              <div className="flex items-start gap-2">
                {/* Never truncated: without a clipboard it is copied by hand. */}
                <code className="flex-1 min-w-0 break-all select-all font-mono text-xs bg-[var(--color-bg-sunken)] border border-[var(--color-border)] rounded px-2 py-1.5 text-[var(--color-text)]">
                  {result.token}
                </code>
                <button
                  type="button"
                  autoFocus
                  onClick={handleCopy}
                  className="shrink-0 text-[10px] font-mono px-2 py-1.5 rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-text)] transition-colors"
                >
                  copy
                </button>
              </div>
              <p role="status" className="mt-1 text-xs text-[var(--color-text-muted)]">
                {copy === 'copied' && 'Copied to the clipboard.'}
                {copy === 'failed' && 'Clipboard unavailable. Select the token and copy it manually.'}
              </p>
            </div>
            <div className="flex items-center justify-between gap-3">
              <p className="text-xs text-[var(--color-text-muted)]">This window stays open until you choose Done.</p>
              <button
                type="button"
                onClick={onClose}
                className="shrink-0 px-3 py-1.5 rounded text-xs font-medium bg-[var(--color-accent)] text-[var(--color-accent-fg)] hover:opacity-90 transition-colors"
              >
                Done
              </button>
            </div>
          </div>
        ) : (
          <form onSubmit={handleSubmit} className="space-y-4">
            <div>
              <label className="block text-[10px] font-mono text-[var(--color-text-faint)] mb-1">
                Label
              </label>
              <input
                aria-label="Label"
                value={label}
                onChange={(e) => setLabel(e.target.value)}
                placeholder="dashboard-issued"
                className={`${FIELD_EDGE} w-full rounded bg-[var(--color-bg-sunken)] px-2.5 py-1.5 text-xs font-mono text-[var(--color-text)] focus:outline-none focus:ring-1 focus:ring-[var(--color-accent)]`}
              />
            </div>
            {error && (
              <ErrorBox size="compact" message={error} />
            )}
            <div className="flex gap-2 justify-end">
              <button
                type="button"
                onClick={onClose}
                className="px-3 py-1.5 rounded text-xs font-medium border border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-text)] transition-colors"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={submitting || !label.trim()}
                className="px-3 py-1.5 rounded text-xs font-medium bg-[var(--color-accent)] text-[var(--color-accent-fg)] hover:opacity-90 disabled:opacity-50 transition-colors"
              >
                {submitting ? 'Issuing…' : 'Issue token'}
              </button>
              <OperationStatus busy={submitting} name="Token issue" done={result != null} />
            </div>
          </form>
        )}
      </Modal>

      {confirming && (
        <ConfirmDialog
          title="Issue new token?"
          message={`This will create a new local session token with label "${label}". The token value will only be shown once. ${NO_ISSUE_COMMAND}`}
          confirmLabel="Issue"
          pending={submitting}
          onConfirm={handleConfirm}
          onCancel={() => setConfirming(false)}
        />
      )}
    </>
  );
}

export function TokenRow({
  token,
  onRevoked,
}: {
  token: TokenRecord;
  onRevoked: () => void;
}) {
  const [confirming, setConfirming] = useState(false);
  const [revoking, setRevoking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // The dialog says the start. The list is read again afterwards, so the end is said by the page's announcer.
  const { announce } = useToast();

  const handleRevoke = async () => {
    setRevoking(true);
    setError(null);
    try {
      await api.revokeToken(token.fingerprint);
      announce(`Token ${token.label}: revoked.`);
      onRevoked();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setRevoking(false);
      setConfirming(false);
    }
  };

  const created = token.created_at ? token.created_at.slice(0, 19).replace('T', ' ') : '—';

  return (
    <tr className="border-t border-[var(--color-border)] text-xs">
      <td className="px-3 py-2 font-medium text-[var(--color-text)]">{token.label || '—'}</td>
      <td className="px-3 py-2 font-mono text-[var(--color-text-muted)]">{token.fingerprint}</td>
      <td className="px-3 py-2 font-mono text-[var(--color-text-faint)]">{created}</td>
      <td className="px-3 py-2">
        <span
          className={clsx(
            'text-2xs font-mono uppercase tracking-wider px-1.5 py-0.5 rounded border',
            token.revoked
              ? 'border-[var(--color-border)] text-[var(--color-text-faint)] bg-[var(--color-bg-sunken)]'
              : 'border-[color-mix(in_oklab,var(--color-status-success)_30%,transparent)] text-[var(--color-status-success)] bg-[color-mix(in_oklab,var(--color-status-success)_8%,transparent)]',
          )}
        >
          {token.revoked ? 'revoked' : 'active'}
        </span>
      </td>
      <td className="px-3 py-2">
        {!token.revoked && (
          <>
            <button
              onClick={() => setConfirming(true)}
              disabled={revoking}
              className="text-[10px] font-mono px-2 py-1 rounded border border-[var(--color-status-failure)] text-[var(--color-status-failure)] hover:bg-[var(--color-status-failure)] hover:text-[var(--color-on-status)] disabled:opacity-50 transition-colors"
            >
              {revoking ? 'revoking…' : 'revoke'}
            </button>
            {error && (
              <ErrorBox size="line" message={error} className="ml-2" />
            )}
          </>
        )}
      </td>
      {confirming && (
        <td className="hidden">
          {/* Dialog is rendered outside the table DOM via portal-like pattern */}
        </td>
      )}
      {confirming && (
        // Rendered via inline approach — positioned absolute over the table
        <ConfirmDialog
          title="Revoke token?"
          message={`This will revoke token "${token.label}" (${token.fingerprint}). It can no longer be used to authenticate. This cannot be undone. ${NO_REVOKE_COMMAND}`}
          confirmLabel="Revoke"
          danger
          pending={revoking}
          onConfirm={handleRevoke}
          onCancel={() => setConfirming(false)}
        />
      )}
    </tr>
  );
}
