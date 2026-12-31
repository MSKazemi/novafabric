import { useState, useCallback } from 'react';
import { clsx } from 'clsx';
import NotErasedNotice from '../../../ui/NotErasedNotice';
import { api, ServeApiError, type ErasureStatus } from '../../../../lib/api';
import { SuggestInput } from '../../../ui/SuggestInput';
import ConfirmDialog from '../../../ui/ConfirmDialog';
import { useLocalMru } from './useLocalMru';
import ErasureQueueList from './ErasureQueueList';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import ActionGateNote, { useActionAvailability } from '../../../ui/ActionGateNote';
import { FEATURE_CAPABILITY } from '../../../../lib/featureGate';
import { ErrorBox } from '../../helpers';
import CliEquivalent from '@/components/ui/CliEquivalent';
import { novaCommand, orPlaceholder } from '../../../../lib/shell';
import OperationStatus, { BusyDots } from '@/components/ui/OperationStatus';
import AuditRecordLost, { auditRecordLost } from './AuditRecordLost';

/** What a status check found, in one sentence. */
function statusSpoken(status: ErasureStatus): string {
  const n = status.requests.length;
  const listed = n === 0 ? 'no requests listed' : `${n} request${n === 1 ? '' : 's'} listed`;
  return `Erasure status: ${listed}${status.unreadable ? `, ${status.unreadable} cannot be read` : ''}.`;
}

// The dashboard's own record; the request itself stays in the queue below.
const UNAUDITED = 'The audit record of this request was not written. Do not repeat it: the request is in the queue below and the server log names the lost record.';
// HELD, DEFERRED and FAILED are final: no later step erases for this request.
const UNAUDITED_UNERASED = 'The audit record of this request was not written. Nothing was erased, and nothing runs this request again: send it again once what stopped it has passed. The server log names the lost record.';
// This refusal comes before the request is queued.
const UNAUDITED_UNQUEUED = 'The audit record of this refused request was not written. Nothing was queued or erased; the server log names the lost record.';

// ---------- DB-ERA-1: GDPR erasure panel (v0.18.0, cap-003) ----------

export default function GdprErasurePanel({ runIds }: { runIds: string[] }) {
  const [subjectId, setSubjectId] = useState('');
  const [reason, setReason] = useState('gdpr_art_17');
  const [submitting, setSubmitting] = useState(false);
  // Erasure executes immediately and cannot be undone (ADR-0210), so it is never one keystroke:
  // the subject is named in a confirmation first (review frontend-dashboard-13).
  const [confirming, setConfirming] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [unaudited, setUnaudited] = useState<string | null>(null);
  const [result, setResult] = useState<{ state: string; erased: boolean; cap003_enabled: boolean; note: string; not_erased?: string[]; unreadable_keys?: number; key_text_may_remain?: boolean; key_copies_may_remain?: number } | null>(null);
  const [erasureSuggestions, pushErasureSubject] = useLocalMru('nova-erasure-subjects');
  const gate = useActionAvailability(FEATURE_CAPABILITY.erasureRequest);

  const [statusSubjectId, setStatusSubjectId] = useState('');
  const [statusLoading, setStatusLoading] = useState(false);
  const [statusResult, setStatusResult] = useState<ErasureStatus | null>(null);

  const checkStatus = useCallback(async () => {
    setStatusLoading(true);
    setErr(null);
    // An earlier answer under a failed or refused check would read as the answer to it.
    setStatusResult(null);
    try { setStatusResult(await api.erasureStatus(statusSubjectId.trim() || undefined)); }
    catch (e) { setErr((e as Error).message); }
    finally { setStatusLoading(false); }
  }, [statusSubjectId]);

  const requestErasure = useCallback(() => {
    const id = subjectId.trim();
    // The button is disabled too; this covers Enter in the subject field.
    if (id && gate.enabled) setConfirming(id);
  }, [subjectId, gate.enabled]);

  const submit = useCallback(async (id: string) => {
    setConfirming(null);
    setSubmitting(true);
    setErr(null);
    setResult(null);
    setUnaudited(null);
    try {
      // ADR-0210: real execution — confirmed:true, terminal state + receipt hash.
      const r = await api.erasureRequest(id, reason);
      setUnaudited(!auditRecordLost(r) ? null : r.erased ? UNAUDITED : UNAUDITED_UNERASED);
      setResult({
        state: r.request.state,
        erased: r.erased,
        not_erased: r.not_erased,
        unreadable_keys: r.unreadable_keys,
        key_text_may_remain: r.key_text_may_remain,
        key_copies_may_remain: r.key_copies_may_remain,
        cap003_enabled: r.cap003_enabled,
        // A FAILED request still carries a receipt hash; show *why* it failed first,
        // otherwise the reason (e.g. subject_not_found) is hidden behind a hash.
        note: r.request.state === 'FAILED' && (r.request.error_class || r.request.error_detail)
          ? `${r.request.error_class ?? 'error'}: ${r.request.error_detail ?? ''}`.replace(/"/g, '')
          : r.request.receipt_sha256
          ? `receipt_sha256: ${r.request.receipt_sha256}`
          : (r.request.error_detail ?? ''),
      });
      pushErasureSubject(id);
    } catch (e) {
      const unqueued = e instanceof ServeApiError
        && (e.body as { error?: unknown } | undefined)?.error === 'crypto_shred_unavailable';
      setUnaudited(!auditRecordLost(e) ? null : unqueued ? UNAUDITED_UNQUEUED : UNAUDITED_UNERASED);
      setErr((e as Error).message);
    } finally {
      setSubmitting(false);
    }
  }, [reason, pushErasureSubject]);

  const stateColor: Record<string, string> = {
    PENDING: 'text-[var(--color-status-pending)]',
    COMPLETED: 'text-[var(--color-status-success)]',
    DEFERRED: 'text-[var(--color-status-pending)]',
    FAILED: 'text-[var(--color-status-failure)]',
  };

  return (
    <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
      <div className="flex items-center justify-between">
        <div>
          <h3 className="text-xs font-semibold text-[var(--color-text)]">GDPR Erasure Request</h3>
          <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5">
            cap-003 · Art. 17 right-to-be-forgotten · dual-object split (audit/PII)
          </p>
        </div>
        <span className="text-[9px] font-mono uppercase tracking-wider px-1.5 py-0.5 rounded border border-[var(--color-border)] text-[var(--color-text-faint)]">
          ADR-0066
        </span>
      </div>

      <OperationStatus busy={submitting} name="Erasure" done={result ? (!result.erased ? `Erasure: not erased yet, the request is ${result.state}.` : result.not_erased?.length || result.unreadable_keys || result.key_text_may_remain || result.key_copies_may_remain ? 'Erasure: finished, but not everything was erased.' : 'Erasure: finished.') : null} />
      <AuditRecordLost>{unaudited}</AuditRecordLost>
      {err && (
        <ErrorBox size="compact" message={err} />
      )}

      <div className="grid grid-cols-2 gap-3">
        <div className="space-y-1">
          <label className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">Subject ID (or Run ID)</label>
          <SuggestInput
            aria-label="Subject ID (or Run ID)"
            value={subjectId}
            onChange={setSubjectId}
            suggestions={[...new Set([...runIds, ...erasureSuggestions])]}
            onEnter={requestErasure}
            placeholder="subject-001 or run_..."
            className={`${FIELD_EDGE} text-xs rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono w-full`}
          />
        </div>
        <div className="space-y-1">
          <label className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">Reason</label>
          <select
            aria-label="Reason"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            className={`${FIELD_EDGE} text-xs rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono w-full`}
          >
            <option value="gdpr_art_17">gdpr_art_17 (right-to-be-forgotten)</option>
            <option value="dsar">dsar (data subject access request)</option>
            <option value="internal">internal</option>
          </select>
        </div>
      </div>

      <button
        onClick={requestErasure}
        disabled={submitting || !subjectId.trim() || !gate.enabled}
        className={clsx(
          'text-xs font-mono px-4 py-1.5 rounded border transition-colors',
          submitting || !subjectId.trim() || !gate.enabled
            ? 'border-[var(--color-border)] text-[var(--color-text-faint)] cursor-not-allowed'
            : 'border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[var(--color-accent)] hover:text-[var(--color-accent-fg)]',
        )}
      >
        {submitting ? 'erasing…' : 'Erase now…'}
      </button>
      <CliEquivalent
        command={novaCommand('nova pii erase', { args: [orPlaceholder(subjectId.trim(), 'subject_id')] })}
        note="writes no request to the queue below"
      />
      <ActionGateNote availability={gate} />

      {confirming && (
        <ConfirmDialog
          title="Erase this data subject?"
          tone="danger"
          confirmLabel="Erase now"
          body={
            <>
              <p>
                This executes the erasure for <code className="font-mono">{confirming}</code> now
                ({reason}). It cannot be undone.
              </p>
              <p>A request the retention rules defer, or refuse, is reported as such.</p>
            </>
          }
          onConfirm={() => void submit(confirming)}
          onCancel={() => setConfirming(null)}
        />
      )}

      {result && (
        <div className="rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-3 py-2 space-y-1.5">
          <div className="flex items-center gap-2">
            <span className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">state</span>
            <span className={clsx('text-xs font-mono font-bold', result.not_erased?.length || result.unreadable_keys || result.key_text_may_remain || result.key_copies_may_remain ? 'text-[var(--color-status-pending)]' : stateColor[result.state] ?? 'text-[var(--color-text)]')}>{result.state}</span>
          </div>
          {!result.erased && (
            <p className="text-[10px] text-[var(--color-status-pending)]">Not erased yet — the request is {result.state}.</p>
          )}
          <NotErasedNotice what="The data key was destroyed" stores={result.not_erased} unreadableKeys={result.unreadable_keys} keyTextMayRemain={result.key_text_may_remain} keyCopies={result.key_copies_may_remain} />
          <p className="text-[10px] text-[var(--color-text-muted)]">{result.note}</p>
        </div>
      )}

      <div className="border-t border-[var(--color-border)] pt-3 space-y-2">
        <p className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">Check Erasure Status</p>
        <p className="text-[10px] text-[var(--color-text-faint)]">GET /api/compliance/erasure/status — the persisted queue (ADR-0210). In a terminal: <code className="font-mono">nova pii erasure-queue list</code>. An erasure made with nova pii erase or with DEK Crypto-Shredding is not in this queue.</p>
        <div className="flex gap-2">
          <SuggestInput
            aria-label="Subject ID to check (leave blank for all)"
            value={statusSubjectId}
            onChange={setStatusSubjectId}
            suggestions={erasureSuggestions}
            onEnter={checkStatus}
            placeholder="subject-001 (leave blank for all)"
            className={`${FIELD_EDGE} flex-1 text-xs rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono`}
          />
          <button
            onClick={checkStatus}
            disabled={statusLoading}
            className={clsx(
              'text-xs font-mono px-3 py-1.5 rounded border transition-colors',
              statusLoading
                ? 'border-[var(--color-border)] text-[var(--color-text-faint)] cursor-not-allowed'
                : 'border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[var(--color-accent)] hover:text-[var(--color-accent-fg)]',
            )}
          >
            {statusLoading ? <BusyDots label="Check Status" /> : 'Check Status'}
          </button>
          <OperationStatus busy={statusLoading} name="Erasure status" done={statusResult ? statusSpoken(statusResult) : null} />
        </div>
        {statusResult && (
          <div className="rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-3 py-2 text-xs font-mono space-y-1">
            <div>crypto-shred: {statusResult.crypto_shred_available === false ? 'unavailable (DEK store cannot be loaded)' : 'available'}</div>
            <div className="text-[var(--color-text-faint)]">cap-003 dual-object split (separate capability, does not gate erasure): {statusResult.cap003_enabled ? 'enabled' : 'disabled'}</div>
            <ErasureQueueList status={statusResult} />
          </div>
        )}
      </div>
    </section>
  );
}
