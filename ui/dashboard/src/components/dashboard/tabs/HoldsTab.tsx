import { useState, useEffect, useCallback, useRef } from 'react';
import { clsx } from 'clsx';
import { api, type HoldRecord, type HoldsListResult } from '../../../lib/api';
import { holdBadgeCount } from '../../../lib/holdSummary';
import BindingHolds from './BindingHolds';
import { Loading, ErrorBox } from '../helpers';
import { SuggestInput } from '../../ui/SuggestInput';
import EmptyState from '../../ui/EmptyState';
import ConfirmDialog from '../../ui/ConfirmDialog';
import { FIELD_EDGE } from '../../../lib/fieldClass';
import ActionGateNote, { useActionAvailability } from '../../ui/ActionGateNote';
import SuggestionsNotice from '../../ui/SuggestionsNotice';
import LoadError from '../../ui/LoadError';
import { FEATURE_CAPABILITY, mayRead } from '../../../lib/featureGate';
import { useSuggestions } from '../../../lib/useSuggestions';
import { readFailureText } from '../../../lib/capabilityState';
import { isRefusal } from '../../../lib/freshness';
import { novaCommand, orPlaceholder } from '../../../lib/shell';
import CliEquivalent from '../../ui/CliEquivalent';
import OperationStatus from '@/components/ui/OperationStatus';
import { useToast } from '../../../lib/ToastContext';

function HoldRow({
  hold,
  canRelease,
  onRelease,
}: {
  hold: HoldRecord;
  /** False when the server says this credential may not release a hold. */
  canRelease: boolean;
  onRelease: (hold_id: string, recorded: boolean) => void;
}) {
  const [releasing, setReleasing] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // The dialog closes before the request and the row goes after it, so both ends are
  // said by the page's announcer.
  const { announce } = useToast();

  const handleRelease = async () => {
    setConfirming(false);
    setReleasing(true);
    setError(null);
    announce(`Release of hold ${hold.hold_id}: in progress.`);
    try {
      const answer = await api.releaseHold(hold.hold_id);
      announce(answer?.audit_recorded === false
        ? unrecordedNotice(hold.hold_id, 'released')
        : `Hold ${hold.hold_id}: released.`);
      onRelease(hold.hold_id, answer?.audit_recorded !== false);
    } catch (e) {
      // The error box is an alert; the line that said "in progress" is cleared.
      announce('');
      setError(readFailureText(e));
    } finally {
      setReleasing(false);
    }
  };

  const duration = hold.duration_days != null ? `${hold.duration_days}d` : 'indefinite';
  const created = hold.created_at.slice(0, 19).replace('T', ' ');

  return (
    <li className="px-4 py-3 flex items-start gap-3">
      <span className="mt-1.5 w-2 h-2 rounded-full shrink-0 bg-[var(--color-status-pending)]" aria-hidden="true" />
      <div className="min-w-0 flex-1">
        <div className="flex items-baseline gap-2 flex-wrap">
          <code className="font-mono text-sm text-[var(--color-text)]">{hold.hold_id}</code>
          <span className="text-[10px] font-mono px-1.5 py-0.5 rounded border border-[var(--color-status-pending)] text-[var(--color-status-pending)] uppercase tracking-wider">
            {duration}
          </span>
          <span className="text-[10px] text-[var(--color-text-faint)] font-mono">{created}</span>
        </div>
        <p className="text-xs text-[var(--color-text-muted)] mt-0.5">{hold.reason}</p>
        {error && (
          <ErrorBox message={error} />
        )}
      </div>
      <button
        onClick={() => setConfirming(true)}
        disabled={releasing || !canRelease}
        aria-describedby={canRelease ? undefined : 'hold-release-gate'}
        className={clsx(
          'shrink-0 text-[10px] font-mono px-2 py-1 rounded border disabled:opacity-50 disabled:cursor-not-allowed',
          releasing
            ? 'border-[var(--color-border)] text-[var(--color-text-faint)] cursor-wait'
            : 'border-[var(--color-status-failure)] text-[var(--color-status-failure)] hover:bg-[var(--color-status-failure)] hover:text-[var(--color-on-status)]',
        )}
      >
        {releasing ? 'releasing…' : 'release'}
      </button>
      {confirming && (
        <ConfirmDialog
          title="Release this legal hold?"
          tone="danger"
          confirmLabel="Release hold"
          body={
            <>
              <p>
                Releasing <code className="font-mono">{hold.hold_id}</code> ({hold.reason}) lets retention and
                erasure act on the evidence it protects again.
              </p>
              <p>
                CLI equivalent: <code className="font-mono">{novaCommand('nova hold release', { args: [hold.hold_id] })}</code>
              </p>
            </>
          }
          onConfirm={() => void handleRelease()}
          onCancel={() => setConfirming(false)}
        />
      )}
    </li>
  );
}

/** What to say when the server changed a hold and could not write its audit record. */
function unrecordedNotice(hold_id: string, change: 'placed' | 'released'): string {
  return `Hold ${hold_id} was ${change}, but the audit record was not written. Do not repeat it; note it by hand.`;
}

function PlaceHoldForm({
  onCreated,
  registryNames,
}: {
  onCreated: (hold_id: string, recorded: boolean) => void;
  registryNames: string[];
}) {
  const [registry, setRegistry] = useState('');
  const [reason, setReason] = useState('');
  const [days, setDays] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const gate = useActionAvailability(FEATURE_CAPABILITY.holdPlace);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!registry.trim() || !reason.trim() || !gate.enabled) return;
    setSubmitting(true);
    setError(null);
    try {
      const duration = days.trim() ? parseInt(days, 10) : null;
      const answer = await api.createHold(registry.trim(), reason.trim(), duration);
      setRegistry('');
      setReason('');
      setDays('');
      onCreated(answer?.hold_id, answer?.audit_recorded !== false);
    } catch (e) {
      setError(readFailureText(e));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <form
      onSubmit={handleSubmit}
      className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3"
    >
      <p className="text-xs font-semibold text-[var(--color-text-muted)] uppercase tracking-wider">
        Place hold
      </p>
      <div className="grid grid-cols-1 sm:grid-cols-[1fr_1fr_auto_auto] gap-2 items-end">
        <div className="space-y-1">
          <label className="block text-[10px] text-[var(--color-text-faint)] font-mono uppercase tracking-wider">
            Registry
          </label>
          <SuggestInput
            aria-label="Registry"
            value={registry}
            onChange={setRegistry}
            suggestions={registryNames}
            placeholder="my-registry"
            required
            className={`${FIELD_EDGE} w-full text-xs rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono focus:outline-none`}
          />
        </div>
        <div className="space-y-1">
          <label className="block text-[10px] text-[var(--color-text-faint)] font-mono uppercase tracking-wider">
            Reason
          </label>
          <input
            aria-label="Reason"
            type="text"
            value={reason}
            onChange={e => setReason(e.target.value)}
            placeholder="SEC exam 2026"
            required
            className={`${FIELD_EDGE} w-full text-xs rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono focus:outline-none`}
          />
        </div>
        <div className="space-y-1">
          <label className="block text-[10px] text-[var(--color-text-faint)] font-mono uppercase tracking-wider">
            Days (optional)
          </label>
          <input
            aria-label="Days (optional)"
            type="number"
            min={1}
            value={days}
            onChange={e => setDays(e.target.value)}
            placeholder="indefinite"
            className={`${FIELD_EDGE} w-28 text-xs rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono focus:outline-none`}
          />
        </div>
        <button
          type="submit"
          disabled={submitting || !registry.trim() || !reason.trim() || !gate.enabled}
          className={clsx(
            'text-xs font-mono px-3 py-1.5 rounded border',
            submitting || !registry.trim() || !reason.trim() || !gate.enabled
              ? 'border-[var(--color-border)] text-[var(--color-text-faint)] cursor-not-allowed'
              : 'border-[var(--color-status-pending)] text-[var(--color-status-pending)] hover:bg-[var(--color-status-pending)] hover:text-[var(--color-on-status)]',
          )}
        >
          {submitting ? 'placing…' : 'place hold'}
        </button>
      </div>
      <CliEquivalent
        command={novaCommand('nova hold create', {
          args: [orPlaceholder(registry.trim(), 'registry')],
          options: [
            ['--reason', orPlaceholder(reason.trim(), 'reason')],
            !!days.trim() && ['--duration-days', String(parseInt(days, 10))],
          ],
        })}
      />
      <ActionGateNote availability={gate} />
      <OperationStatus busy={submitting} name="Placing the hold" done={!error} />
      {error && (
        <ErrorBox message={error} />
      )}
    </form>
  );
}

export default function HoldsTab({
  refreshTick,
  onCountChange,
}: {
  refreshTick: number;
  onCountChange?: (n: number | undefined) => void;
}) {
  const [data, setData] = useState<HoldsListResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Kept until dismissed: a reload must not turn a change without a record into plain success.
  const [unrecorded, setUnrecorded] = useState<string[]>([]);
  const releaseGate = useActionAvailability(FEATURE_CAPABILITY.holdRelease);
  // Unique registry-like prefixes of the registered asset names, as suggestions.
  const assetRegistries = useSuggestions(async () => {
    if (!(await mayRead('registry'))) return [];
    const r = await api.listAssets({ limit: 500 });
    const names = new Set<string>();
    r.assets.forEach(a => {
      const parts = a.name.split('/');
      if (parts.length > 1) names.add(parts[0]);
    });
    return [...names].sort();
  });

  // Counts the refusals: an answer to a request sent before one must not bring the holds back.
  const refusals = useRef(0);
  const refresh = useCallback(() => {
    const sentAt = refusals.current;
    setError(null);
    api.listHolds()
      .then(r => {
        if (sentAt !== refusals.current) return;
        setData(r);
        onCountChange?.(holdBadgeCount(r));
      })
      .catch(e => {
        if (sentAt !== refusals.current) return;
        if (isRefusal(e)) {
          refusals.current++;
          setData(null);
          onCountChange?.(undefined);
        }
        setError(readFailureText(e));
      });
  }, [onCountChange]);

  useEffect(() => { refresh(); }, [refresh, refreshTick]);

  const handleCreated = useCallback((hold_id: string, recorded: boolean) => {
    if (!recorded) setUnrecorded(n => [...n, unrecordedNotice(hold_id, 'placed')]);
    refresh();
  }, [refresh]);

  const handleRelease = useCallback((hold_id: string, recorded: boolean) => {
    if (!recorded) setUnrecorded(n => [...n, unrecordedNotice(hold_id, 'released')]);
    refresh();
  }, [refresh]);

  if (error && !data) return <LoadError variant="bordered" what="legal holds" error={error} onRetry={refresh} />;
  if (!data) return <Loading />;

  const hasHolds = data.total_active > 0;
  const holdingRegistries = data.registries.filter(r => r.holds.length > 0);
  const bindings = data.binding_holds?.length ?? 0;
  const bindingsKnown = data.binding_holds !== undefined && data.binding_holds_unknown?.length === 0;
  const nothingHolds = !hasHolds && bindings === 0 && bindingsKnown;
  const parts = [
    hasHolds
      ? `${data.total_active} active legal hold${data.total_active !== 1 ? 's' : ''} across ${holdingRegistries.length} registr${holdingRegistries.length !== 1 ? 'ies' : 'y'}`
      : nothingHolds ? 'No active legal holds' : 'No active registry holds',
    bindings > 0 && `${bindings} retention binding${bindings !== 1 ? 's' : ''} with a legal hold`,
    !bindingsKnown && 'holds of retention bindings not known',
  ];

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between text-xs">
        <p className="text-[var(--color-text-muted)]">
          {parts.filter(Boolean).join(' · ')}
          <span className="font-mono ml-2 text-[10px] text-[var(--color-text-faint)]">
            · ADR-0031
          </span>
        </p>
        <button onClick={refresh} className="text-[var(--color-text-muted)] hover:text-[var(--color-text)]">
          refresh
        </button>
      </div>

      {error && (
        // A failed reload keeps the last list on screen; say so, or a hold placed or
        // released a moment ago looks missing or still active and invites a repeat.
        <LoadError
          stale
          variant="bordered"
          what="legal holds"
          error={error}
          note="The holds below are from the last successful load and may not be current."
          onRetry={refresh}
        />
      )}

      {unrecorded.length > 0 && (
        <div
          role="alert"
          className="flex items-start justify-between gap-3 rounded-lg border border-[var(--color-status-failure)] bg-[var(--color-bg-raised)] px-4 py-3 text-xs text-[var(--color-text)]"
        >
          <ul className="space-y-1">
            {unrecorded.map(notice => <li key={notice}>{notice}</li>)}
          </ul>
          <button onClick={() => setUnrecorded([])} className="shrink-0 text-[var(--color-text-muted)] hover:text-[var(--color-text)]">
            dismiss
          </button>
        </div>
      )}

      <PlaceHoldForm
        onCreated={handleCreated}
        registryNames={[
          ...new Set([...data.registries.map(r => r.name), ...assetRegistries.values]),
        ].sort()}
      />
      <SuggestionsNotice what="registry names from the asset list" suggestions={assetRegistries} />

      <BindingHolds holds={data.binding_holds} unknown={data.binding_holds_unknown} />

      {nothingHolds ? (
        <EmptyState
          message="No active holds."
          hint={<>Use the form above or <code className="font-mono text-xs">nova hold create &apos;&lt;registry&gt;&apos; --reason …</code> in the CLI.</>}
        />
      ) : hasHolds && (
        <div className="space-y-3">
          <ActionGateNote id="hold-release-gate" availability={releaseGate} />
          {holdingRegistries.map(reg => (
            <div key={reg.name} className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] overflow-hidden">
              <div className="px-4 py-2 border-b border-[var(--color-border)] bg-[var(--color-bg-sunken)]">
                <span className="text-xs font-mono text-[var(--color-text-muted)] uppercase tracking-wider">
                  registry: {reg.name}
                </span>
                <span className="ml-2 text-[10px] text-[var(--color-text-faint)]">
                  {reg.holds.length} hold{reg.holds.length !== 1 ? 's' : ''}
                </span>
              </div>
              <ul className="divide-y divide-[var(--color-border)]">
                {reg.holds.map(hold => (
                  <HoldRow key={hold.hold_id} hold={hold} canRelease={releaseGate.enabled} onRelease={handleRelease} />
                ))}
              </ul>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
