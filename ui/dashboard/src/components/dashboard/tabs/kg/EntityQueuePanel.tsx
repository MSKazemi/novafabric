// Entity review queue (nova kg entity-queue, Tier-3 human review). Extracted
// verbatim from KGTab.tsx (dashboard-modernization split).
import CliEquivalent from '@/components/ui/CliEquivalent';
import { useCallback, useState } from 'react';
import { api } from '../../../../lib/api';
import EmptyState from '../../../ui/EmptyState';
import { Button } from '../../../ui/primitives';
import { inputClass } from './shared';
import ActionGateNote, { useActionAvailability } from '../../../ui/ActionGateNote';
import LoadError from '../../../ui/LoadError';
import { FEATURE_CAPABILITY } from '../../../../lib/featureGate';
import { readFailureText } from '../../../../lib/capabilityState';
import OperationStatus, { BusyDots } from '@/components/ui/OperationStatus';
import PartNotice from '../../../ui/PartNotice';
import { novaCommand, orPlaceholder } from '../../../../lib/shell';
import { SERVER_QUEUE_DB, SERVER_STORE_NOTE } from './serverStores';

export default function EntityQueuePanel() {
  const [loading, setLoading] = useState(false);
  const gate = useActionAvailability(FEATURE_CAPABILITY.kgReview);
  const [stats, setStats] = useState<{ ok: boolean; pending: number; approved: number; rejected: number } | null>(null);
  const [items, setItems] = useState<Array<Record<string, unknown>>>([]);
  const [approveInputs, setApproveInputs] = useState<Record<string, string>>({});
  const [actionResult, setActionResult] = useState<string | null>(null);
  const [shownCli, setShownCli] = useState<string | null>(null);

  const [loadError, setLoadError] = useState<string | null>(null);
  // Set when the server left pending items out: how many are pending in all.
  const [cutFrom, setCutFrom] = useState<number | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      const [statsR, listR] = await Promise.all([api.kgEntityQueueStats(), api.kgEntityQueueList()]);
      setStats(statsR);
      setItems(listR.items);
      setCutFrom(listR.truncated ? listR.total ?? null : null);
    } catch (e) {
      setStats(null);
      setItems([]);
      setCutFrom(null);
      setLoadError(readFailureText(e));
    } finally {
      setLoading(false);
    }
  }, []);

  const handleApprove = useCallback(async (itemId: string) => {
    const canonical = approveInputs[itemId]?.trim();
    if (!canonical) return;
    try {
      await api.kgEntityQueueApprove(itemId, canonical);
      setActionResult(`Approved ${itemId}`);
      load();
    } catch (e) {
      setActionResult(`Error: ${(e as Error).message}`);
    }
  }, [approveInputs, load]);

  const handleReject = useCallback(async (itemId: string) => {
    try {
      await api.kgEntityQueueReject(itemId);
      setActionResult(`Rejected ${itemId}`);
      load();
    } catch (e) {
      setActionResult(`Error: ${(e as Error).message}`);
    }
  }, [load]);

  return (
    <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h3 className="text-xs font-semibold text-[var(--color-text)]">Entity Review Queue</h3>
          <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5">
            nova kg entity-queue list/approve/reject/stats — Tier-3 human review for ambiguous aliases
          </p>
        </div>
        <button
          onClick={() => { setActionResult(null); void load(); }}
          disabled={loading}
          className="text-[10px] font-mono px-2 py-1 rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:border-[var(--color-accent)] hover:text-[var(--color-accent)] transition-colors"
        >
          {loading ? <BusyDots label="Refresh" /> : 'Refresh'}
        </button>
        <OperationStatus busy={loading} name="Entity queue" done={!loadError} />
      </div>
      <ActionGateNote availability={gate} />
      {stats && (
        <div className="flex gap-3 text-[10px] font-mono">
          <span className="text-[var(--color-status-pending)]">pending {stats.pending}</span>
          <span className="text-[var(--color-status-success)]">approved {stats.approved}</span>
          <span className="text-[var(--color-status-failure)]">rejected {stats.rejected}</span>
        </div>
      )}
      {/* Always mounted: a status line that appears with its text is not read by every reader. */}
      <p role="status" className="text-[10px] font-mono text-[var(--color-text-muted)] empty:sr-only">{actionResult}</p>
      {loadError !== null && <LoadError what="the queue" error={loadError} />}
      {!stats && !loading && loadError === null && (
        <p className="text-xs text-[var(--color-text-faint)]">Click Refresh to load queue.</p>
      )}
      {cutFrom !== null && (
        <PartNotice testId="entity-queue-part" shown={`Showing ${items.length.toLocaleString('en-US')} of ${cutFrom.toLocaleString('en-US')} pending items.`}>
          More appear as you approve or reject these.
        </PartNotice>
      )}
      {items.length > 0 && (
        <div className="space-y-2 max-h-64 overflow-y-auto">
          {items.map((item) => {
            const id = String(item.item_id ?? '');
            const approveCommand = novaCommand('nova kg entity-queue approve', {
              args: [id],
              options: [['--canonical', orPlaceholder(approveInputs[id]?.trim(), 'canonical')], ['--queue-db', SERVER_QUEUE_DB]],
            });
            const rejectCommand = novaCommand('nova kg entity-queue reject', { args: [id], options: [['--queue-db', SERVER_QUEUE_DB]] });
            return (
              <div key={id} className="rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-3 py-2 text-xs space-y-1">
                <div className="font-mono text-[var(--color-text-muted)]">{id}</div>
                <div>Alias: <span className="font-mono">{String(item.alias ?? '')}</span> | Type: {String(item.entity_type ?? '')}</div>
                <div className="text-[10px] text-[var(--color-text-faint)]">Suggested: {String(item.suggested_canonical ?? '—')}</div>
                <div className="flex flex-wrap gap-2 items-center mt-1">
                  <input
                    aria-label={`Canonical to approve for ${id}`}
                    type="text"
                    placeholder="canonical to approve"
                    value={approveInputs[id] ?? ''}
                    onChange={(e) => setApproveInputs((prev) => ({ ...prev, [id]: e.target.value }))}
                    className={`flex-1 min-w-[12rem] ${inputClass}`}
                  />
                  <Button
                    variant="primary"
                    size="sm"
                    onClick={() => handleApprove(id)}
                    title={`CLI equivalent: ${approveCommand}\n${SERVER_STORE_NOTE}`}
                    disabled={!gate.enabled}
                    className="font-mono"
                  >Approve</Button>
                  <Button
                    variant="danger"
                    size="sm"
                    onClick={() => handleReject(id)}
                    title={`CLI equivalent: ${rejectCommand}\n${SERVER_STORE_NOTE}`}
                    disabled={!gate.enabled}
                    className="font-mono"
                  >Reject</Button>
                </div>
                {/* The titles above need a pointer; this opens by touch and by keyboard. */}
                <button
                  type="button"
                  aria-expanded={shownCli === id}
                  onClick={() => setShownCli(shownCli === id ? null : id)}
                  className="min-h-6 text-[10px] font-mono text-[var(--color-text-faint)] underline"
                >In a terminal</button>
                {shownCli === id && (
                  <div className="space-y-1">
                    <CliEquivalent command={approveCommand} note="approve" />
                    <CliEquivalent command={rejectCommand} note="reject" />
                    <p className="text-[10px] text-[var(--color-text-faint)]">{SERVER_STORE_NOTE}.</p>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
      {stats && items.length === 0 && (
        <EmptyState message="No pending items in the entity review queue." />
      )}
    </section>
  );
}
