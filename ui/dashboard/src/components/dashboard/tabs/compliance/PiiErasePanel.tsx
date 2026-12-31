import { useState } from 'react';
import NotErasedNotice from '../../../ui/NotErasedNotice';
import { api } from '../../../../lib/api';
import { SuggestInput } from '../../../ui/SuggestInput';
import CopyButton from '../../../ui/CopyButton';
import ConfirmDialog from '../../../ui/ConfirmDialog';
import { useLocalMru } from './useLocalMru';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import ActionGateNote, { useActionAvailability } from '../../../ui/ActionGateNote';
import { FEATURE_CAPABILITY } from '../../../../lib/featureGate';
import { novaCommand } from '../../../../lib/shell';
import { ErrorBox } from '../../helpers';
import OperationStatus from '@/components/ui/OperationStatus';
import AuditRecordLost, { auditRecordLost } from './AuditRecordLost';

// `nova pii erase` keeps a note of a destroyed key and writes its event later; a deferred or
// held request has only its receipt.
const UNAUDITED_ERASURE = 'The audit record of this erasure was not written. Do not repeat the erasure: the server keeps a note and writes the record at the next erasure or nova retention apply.';
const UNAUDITED_REQUEST = 'The audit record of this request was not written. Its receipt is the only record: keep it.';
// A held erasure is refused: there is an error text and no receipt to keep.
const UNAUDITED_REFUSED = 'The audit record of this refused request was not written, and nothing was erased. The server log names the lost record.';

// ---------- PII DEK crypto-shredding panel (nova pii erase — ADR-0069) ----------

export default function PiiErasePanel({ runIds }: { runIds: string[] }) {
  const [subjectId, setSubjectId] = useState('');
  // Empty = the window set on the server; a value here replaces it for this request.
  const [retentionMonths, setRetentionMonths] = useState<number | undefined>(undefined);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [noDek, setNoDek] = useState<{ note?: string } | null>(null);
  const [unaudited, setUnaudited] = useState<string | null>(null);
  const [result, setResult] = useState<Awaited<ReturnType<typeof api.piiErase>> | null>(null);
  const [mruSubjects, pushSubject] = useLocalMru('nova-pii-subjects');
  const gate = useActionAvailability(FEATURE_CAPABILITY.piiErase);

  // Destroying the DEK makes the ciphertext permanently unrecoverable: confirm first.
  const [confirming, setConfirming] = useState<string | null>(null);

  function requestErase() {
    const id = subjectId.trim();
    if (id && gate.enabled) setConfirming(id);
  }

  function handleErase(id: string) {
    setConfirming(null);
    setLoading(true);
    setError(null);
    setNoDek(null);
    setUnaudited(null);
    setResult(null);
    api.piiErase(id, [], retentionMonths)
      .then(r => {
        if (auditRecordLost(r)) setUnaudited(r.erased ? UNAUDITED_ERASURE : UNAUDITED_REQUEST);
        if (!r.ok && r.error === 'no DEK found') {
          setNoDek({ note: r.note });
        } else {
          pushSubject(id);
          setResult(r);
        }
      })
      .catch(e => {
        if (auditRecordLost(e)) setUnaudited(UNAUDITED_REFUSED);
        setError(e.message ?? String(e));
      })
      .finally(() => setLoading(false));
  }

  const keysLeft = result?.unreadable_keys ?? 0;
  const textLeft = !!result?.key_text_may_remain;
  const copiesLeft = result?.key_copies_may_remain ?? 0;
  const wholly = !!result?.erased && !result.not_erased?.length && !keysLeft && !textLeft && !copiesLeft;
  const receipt = result?.receipt as Record<string, unknown> | undefined;
  // The status line says what the card says: a deferred or partial erasure is not "finished".
  const spoken = noDek
    ? `Erasure: no key is registered for this subject, so nothing was erased.${noDek.note ? ` ${noDek.note}` : ''}`
    : !result?.ok ? null
    : !result.erased ? 'Erasure: deferred, nothing is erased yet.'
    : result.not_erased?.length ? 'Erasure: the key is destroyed, but the erasure is partial.'
    : wholly ? 'Erasure: finished.'
    : 'Erasure: the key is destroyed, but the erasure may be partial.';

  return (
    <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-4">
      <div className="flex items-start justify-between gap-2">
        <div>
          <h3 className="text-xs font-semibold text-[var(--color-text)]">DEK Crypto-Shredding (nova pii erase) — ADR-0069</h3>
          <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5">
            GDPR Art.17 erasure via AES-256-GCM DEK destruction — ciphertext becomes permanently unrecoverable
          </p>
        </div>
        <span className="text-[9px] font-mono uppercase tracking-wider px-1.5 py-0.5 rounded border border-[var(--color-border)] text-[var(--color-text-faint)] shrink-0">
          ADR-0069
        </span>
      </div>

      <div className="flex gap-2 items-end flex-wrap">
        <div className="flex-1 min-w-[180px]">
          <label className="text-[9px] uppercase tracking-wider text-[var(--color-text-faint)] mb-1 block">Subject ID</label>
          <SuggestInput
            aria-label="Subject ID"
            value={subjectId}
            onChange={setSubjectId}
            suggestions={[...mruSubjects, ...runIds]}
            placeholder="data subject identifier"
            className={`${FIELD_EDGE} text-xs rounded bg-[var(--color-bg-sunken)] px-2.5 py-1.5 font-mono focus:outline-none w-full`}
          />
        </div>
        <div className="w-44">
          <label className="text-[9px] uppercase tracking-wider text-[var(--color-text-faint)] mb-1 block">
            Retention window (months, Art.17(3)(b))
          </label>
          <input
            aria-label="Retention window (months, Art.17(3)(b))"
            type="number"
            min={1}
            placeholder="set on the server"
            value={retentionMonths ?? ''}
            onChange={e => setRetentionMonths(
              e.target.value === '' ? undefined : Math.max(1, Number(e.target.value)),
            )}
            className={`${FIELD_EDGE} text-xs rounded bg-[var(--color-bg-sunken)] px-2.5 py-1.5 font-mono focus:outline-none w-full`}
          />
        </div>
        <button
          type="button"
          onClick={requestErase}
          disabled={loading || !subjectId.trim() || !gate.enabled}
          className="px-3 py-1.5 text-xs rounded border border-[var(--color-status-failure)] text-[var(--color-status-failure)] bg-[color-mix(in_oklab,var(--color-status-failure)_8%,transparent)] hover:bg-[color-mix(in_oklab,var(--color-status-failure)_18%,transparent)] disabled:opacity-40 disabled:cursor-not-allowed transition-colors whitespace-nowrap self-end"
        >
          {loading ? 'Erasing…' : 'Erase DEK…'}
        </button>
        <OperationStatus busy={loading} name="Erasure" done={spoken} />
      </div>
      <ActionGateNote availability={gate} />

      {confirming && (
        <ConfirmDialog
          title="Destroy this subject's encryption key?"
          tone="danger"
          confirmLabel="Erase DEK"
          body={
            <p>
              The data encryption key for <code className="font-mono">{confirming}</code> is destroyed
              and their ciphertext becomes permanently unrecoverable. A legal hold or the retention
              window ({retentionMonths === undefined ? 'set on the server' : `${retentionMonths} months`}) can
              defer or refuse it.
            </p>
          }
          onConfirm={() => handleErase(confirming)}
          onCancel={() => setConfirming(null)}
        />
      )}

      <AuditRecordLost>{unaudited}</AuditRecordLost>
      {error && (
        <ErrorBox size="compact" message={error} />
      )}

      {noDek && (
        <div className="text-xs text-[var(--color-status-warning)] bg-[color-mix(in_oklab,var(--color-status-warning)_8%,transparent)] border border-[color-mix(in_oklab,var(--color-status-warning)_25%,transparent)] rounded px-3 py-2">
          No DEK registered for this subject (subject may not have encrypted PII or was already erased)
          {noDek.note && <p className="mt-1">{noDek.note}</p>}
        </div>
      )}

      {result?.ok && (
        <div className="space-y-2">
          <div className="flex items-center gap-2 flex-wrap">
            <span
              className="text-[10px] font-semibold px-1.5 py-0.5 rounded uppercase tracking-wider"
              style={{
                color: wholly ? 'var(--color-status-success)' : 'var(--color-status-warning)',
                background: wholly
                  ? 'color-mix(in oklab, var(--color-status-success) 12%, transparent)'
                  : 'color-mix(in oklab, var(--color-status-warning) 12%, transparent)',
              }}
            >
              {!result.erased ? 'Deferred' : result.not_erased?.length ? 'Key destroyed, erasure incomplete' : keysLeft || textLeft || copiesLeft ? 'Key destroyed, erasure may be incomplete' : 'Erased immediately'}
            </span>
            <CopyButton text={JSON.stringify(result.receipt, null, 2)} />
          </div>
          <NotErasedNotice what="The data key was destroyed" stores={result.not_erased} unreadableKeys={keysLeft} keyTextMayRemain={textLeft} keyCopies={copiesLeft} />
          <div className="text-[10px] space-y-0.5 text-[var(--color-text-faint)]">
            {result.erased && receipt?.erased_at != null && (
              <div><span className="font-medium">Erased at:</span> <span className="font-mono">{String(receipt.erased_at)}</span></div>
            )}
            {!result.erased && receipt?.earliest_erasure_at != null && (
              <div><span className="font-medium">Deferred until:</span> <span className="font-mono">{String(receipt.earliest_erasure_at)}</span></div>
            )}
            {!result.erased && typeof receipt?.reason === 'string' && (
              <div className="[overflow-wrap:anywhere]"><span className="font-medium">Why:</span> {receipt.reason}</div>
            )}
            {result.retention_window && (
              <div><span className="font-medium">Retention window:</span> {result.retention_window.months} months, from {result.retention_window.source}</div>
            )}
            {receipt?.proof_digest != null && (
              <div><span className="font-medium">Proof digest:</span> <span className="font-mono break-all">{String(receipt.proof_digest)}</span></div>
            )}
          </div>
          <p className="text-[10px] font-mono text-[var(--color-text-faint)]">
            $ {novaCommand('nova pii erase', {
              args: [subjectId],
              options: [retentionMonths !== undefined && ['--retention-months', String(retentionMonths)]],
            })}
          </p>
        </div>
      )}
    </section>
  );
}
