/**
 * Virtualized run list: compare banners, per-row action buttons, and the
 * honest-truncation footer.
 *
 * Extracted verbatim from the former RunsTab monolith — behavior frozen —
 * except the hand-rolled "Load more" footer, which now renders through the
 * shared ADR-0199 `TruncationNotice` fed by the server's `total_approx` /
 * `next_cursor`. Rows are rich multi-line cards (status, command, cost,
 * two action rows), so the tab keeps its own `useVirtualizer` rather than
 * adopting the plain-table `DataTable`.
 */
import { useCopyText } from '../../../../lib/useCopyText';
import { useEffect, useState, useRef, type RefObject } from 'react';
import { useVirtualizer } from '@tanstack/react-virtual';
import { clsx } from 'clsx';
import type { RunSummary } from '../../../../lib/api';
import { StatusDot } from '../../helpers';
import { callGapReason, runCallsText } from './captureGaps';
import EmptyState from '../../../ui/EmptyState';
import TruncationNotice from '../../../ui/TruncationNotice';
import { useActionAvailability } from '../../../ui/ActionGateNote';
import { disabledReason, type ActionAvailability } from '../../../../lib/capabilityState';
import { RUN_ACTION_GATE } from './actionMeta';
import { writeResumeItem } from '../HomeTab';
import type { RunAction, RunCostEntry, ValidationState } from './types';
import { extractScenario } from './types';
import { CaptureIncompleteBadge, isCaptureIncomplete } from './CaptureIncomplete';
import { SEALED_REDACT_REASON, UNSEALED_REDACT_NOTE } from './SealedRedact';
import SealInvalidBadge from './SealInvalidBadge';
import UnsealedBadge from './UnsealedBadge';
import { shortId } from '../../../../lib/shortId';
import { novaCommand, pathWord } from '../../../../lib/shell';
import CliEquivalent from '@/components/ui/CliEquivalent';

const validateCommand = (run: RunSummary) => novaCommand('nova validate', { args: [pathWord(run.capsule_path)] });

export interface RunListProps {
  visibleRuns: RunSummary[];
  /** Total runs loaded client-side (pre-sort), for empty-state wording + Cmp gating. */
  loadedCount: number;
  /** A filter is applied and its read failed or is still out. */
  unread?: boolean;
  totalApprox: number;
  selected: RunSummary | null;
  onSelect: (r: RunSummary) => void;
  checkedIds: string[];
  setCheckedIds: React.Dispatch<React.SetStateAction<string[]>>;
  compareA: string | null;
  setCompareA: (id: string | null) => void;
  onCompareTo?: (ids: string[]) => void;
  costMap: Record<string, RunCostEntry>;
  validationStates: Record<string, ValidationState>;
  onValidate: (runId: string) => void;
  onAction: (run: RunSummary, action: RunAction) => void;
  onShowSecrets: (run: RunSummary) => void;
  hasMore: boolean;
  loadingMore: boolean;
  loadMore: () => void;
  /** ADR-0239: add a run reference to the session evidence cart. */
  onAddToCart?: (runIds: string[]) => void;
  inCart?: (runId: string) => boolean;
  /** Set to a function that scrolls the list to a run; false when the run is not listed. */
  revealRef?: RefObject<((runId: string) => boolean) | null>;
}

function ValidationErrorBadge({ errors }: { errors: string[] }) {
  const [expanded, setExpanded] = useState(false);
  return (
    <span className="inline-flex flex-col gap-0.5">
      <button
        type="button"
        onClick={() => setExpanded(e => !e)}
        className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-2xs font-mono font-medium border border-[color-mix(in_oklab,var(--color-status-failure)_40%,transparent)] bg-[color-mix(in_oklab,var(--color-status-failure)_8%,transparent)] text-[var(--color-status-failure)]"
      >
        ✗ {errors.length} error{errors.length !== 1 ? 's' : ''} {expanded ? '▲' : '▼'}
      </button>
      {expanded && (
        <ul className="mt-0.5 ml-0.5 space-y-0.5 max-w-[220px]">
          {errors.map((err, i) => (
            <li key={i} className="text-2xs font-mono text-[var(--color-status-failure)] bg-[color-mix(in_oklab,var(--color-status-failure)_5%,transparent)] border border-[color-mix(in_oklab,var(--color-status-failure)_20%,transparent)] rounded px-1.5 py-0.5 break-all">
              {err}
            </li>
          ))}
        </ul>
      )}
    </span>
  );
}

/** A run action's title: its purpose, or why it is disabled and the CLI equivalent. */
function gateTitle(gate: ActionAvailability, purpose: string): string {
  if (gate.enabled) return gate.status === 'stale' ? `${purpose} (${gate.reason})` : purpose;
  return `${disabledReason(gate)}${gate.cli ? ` CLI equivalent: ${gate.cli}` : ''}`;
}

export default function RunList({
  visibleRuns,
  loadedCount,
  unread,
  totalApprox,
  selected,
  onSelect,
  checkedIds,
  setCheckedIds,
  compareA,
  setCompareA,
  onCompareTo,
  costMap,
  validationStates,
  onValidate,
  onAction,
  onShowSecrets,
  hasMore,
  loadingMore,
  loadMore,
  onAddToCart,
  inCart,
  revealRef,
}: RunListProps) {
  const clip = useCopyText();
  // The run last validated: its command stands under the list, where touch reaches it too.
  const [validated, setValidated] = useState<string | null>(null);
  const listRef = useRef<HTMLDivElement>(null);
  // #283: the per-row export is disabled only when /api/version says the
  // evidence routes are not mounted; the reason is in the title here and in
  // words in the run summary's note.
  const exportGate = useActionAvailability(RUN_ACTION_GATE.export);
  // The other run actions ride on the "runs" route capability (featureGate.ts):
  // disabled with the reason and the CLI equivalent only when it is not served.
  const replayGate = useActionAvailability(RUN_ACTION_GATE.replay);
  const dryRunGate = useActionAvailability(RUN_ACTION_GATE['dry-run']);
  const semanticGate = useActionAvailability(RUN_ACTION_GATE.semantic);
  const exactGate = useActionAvailability(RUN_ACTION_GATE.exact);
  const redactGate = useActionAvailability(RUN_ACTION_GATE.redact);
  const deleteGate = useActionAvailability(RUN_ACTION_GATE.delete);

  // Virtual scroll — BL-5: collapse DOM at 10K rows
  const rowVirtualizer = useVirtualizer({
    count: visibleRuns.length,
    getScrollElement: () => listRef.current,
    estimateSize: () => 40,
    overscan: 10,
  });
  useEffect(() => {
    if (!revealRef) return;
    revealRef.current = runId => {
      const index = visibleRuns.findIndex(r => r.run_id === runId);
      if (index >= 0) rowVirtualizer.scrollToIndex(index);
      return index >= 0;
    };
    return () => { revealRef.current = null; };
  }, [revealRef, visibleRuns, rowVirtualizer]);

  const validatedRun = visibleRuns.find(r => r.run_id === validated);

  return (
    <>
      {/* Compare selected banner — shown when 2–5 checkboxes are checked */}
      {checkedIds.length >= 2 && (
        <div className="px-3 py-2 flex items-center gap-2 border-b border-[var(--color-border)] bg-[color-mix(in_oklab,var(--color-accent)_8%,var(--color-bg-raised))] shrink-0">
          <span className="flex-1 text-[10px] font-mono text-[var(--color-text-muted)] truncate">
            {checkedIds.length} runs selected
          </span>
          <button
            type="button"
            onClick={() => {
              if (checkedIds.length >= 2 && onCompareTo) {
                onCompareTo(checkedIds);
                setCheckedIds([]);
              }
            }}
            className="shrink-0 px-2.5 py-1 text-[10px] rounded font-medium bg-[var(--color-accent)] text-[var(--color-accent-fg)] hover:bg-[var(--color-accent-hover)] transition-colors"
          >
            Compare selected ⊕
          </button>
          {onAddToCart && (
            <button
              type="button"
              onClick={() => { onAddToCart(checkedIds); setCheckedIds([]); }}
              title="Add the selected runs to the evidence cart (ADR-0239)"
              className="shrink-0 px-2.5 py-1 text-[10px] rounded font-medium border border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[color-mix(in_oklab,var(--color-accent)_10%,transparent)] transition-colors"
            >
              + cart
            </button>
          )}
          <button
            type="button"
            onClick={() => setCheckedIds([])}
            title="Clear selection"
            className="shrink-0 text-[var(--color-text-faint)] hover:text-[var(--color-text)] text-xs leading-none"
          >
            ×
          </button>
        </div>
      )}

      {compareA && (
        <div className="px-3 py-2 flex items-center gap-2 border-b border-[var(--color-border)] bg-[color-mix(in_oklab,var(--color-accent)_8%,var(--color-bg-raised))] text-[10px] font-mono text-[var(--color-text-muted)] shrink-0">
          <span className="flex-1 truncate">
            Run <code className="text-[var(--color-accent)]">{shortId(compareA, 10)}</code> selected as A — click another run&apos;s Cmp to compare
          </span>
          <button
            type="button"
            onClick={() => setCompareA(null)}
            title="Cancel selection"
            className="shrink-0 text-[var(--color-text-faint)] hover:text-[var(--color-text)] text-xs leading-none"
          >
            ×
          </button>
        </div>
      )}

      {visibleRuns.length === 0 ? (
        // A filtered read without an answer proves nothing about which runs match.
        unread ? null : loadedCount === 0
          ? <EmptyState
              message="No capsules yet."
              cliCommand="nova capture <cmd>"
              variant="inline"
            />
          : <EmptyState message="No runs match the current filter." variant="inline" />
      ) : (
        <div
          ref={listRef}
          className="overflow-y-auto flex-1"
          // minHeight: in a short viewport (200 % zoom of a laptop window is ~400 CSS px) the
          // filter controls above would otherwise take the whole pane, leaving this list 0 px
          // high, so the virtualizer rendered no rows at all (WCAG 1.4.4, 1.4.10). The pane scrolls.
          style={{ maxHeight: 600, minHeight: 192 }}
        >
          <div
            style={{ height: rowVirtualizer.getTotalSize(), position: 'relative' }}
          >
            {rowVirtualizer.getVirtualItems().map(virtualRow => {
              const r = visibleRuns[virtualRow.index];
              if (!r) return null;
              const isChecked = checkedIds.includes(r.run_id);
              const atLimit = checkedIds.length >= 5 && !isChecked;
              const incomplete = isCaptureIncomplete(r);
              return (
            <div
              key={r.run_id}
              data-index={virtualRow.index}
              data-capture-incomplete={incomplete || undefined}
              ref={rowVirtualizer.measureElement}
              style={{ position: 'absolute', top: 0, left: 0, width: '100%', transform: `translateY(${virtualRow.start}px)` }}
              className={clsx(
                'group/run border-b border-[var(--color-border)]',
                selected?.run_id === r.run_id && 'bg-[color-mix(in_oklab,var(--color-accent)_6%,var(--color-bg-sunken))]',
              )}
            >
              <div className="flex items-start">
                {/* Checkbox column (36px wide) */}
                <div className="flex items-center justify-center w-9 shrink-0 pt-2">
                  <input
                    type="checkbox"
                    checked={isChecked}
                    disabled={atLimit}
                    aria-label={`Select run ${r.run_id} for comparison`}
                    title={atLimit ? 'Maximum 5 runs selected — deselect one first' : isChecked ? 'Deselect' : 'Select for comparison (up to 5)'}
                    onChange={() => {
                      if (isChecked) {
                        setCheckedIds(prev => prev.filter(id => id !== r.run_id));
                      } else if (checkedIds.length < 5) {
                        setCheckedIds(prev => [...prev, r.run_id]);
                      }
                    }}
                    className="w-3.5 h-3.5 rounded border border-[var(--color-border)] accent-[var(--color-accent)] cursor-pointer disabled:opacity-30 disabled:cursor-not-allowed"
                  />
                </div>
                {/* Run content — stacks select button + action buttons vertically */}
                <div className="relative flex-1 flex flex-col min-w-0">
              <button
                data-run-row={r.run_id}
                aria-current={selected?.run_id === r.run_id ? 'true' : undefined}
                onClick={() => {
                  onSelect(r);
                  writeResumeItem({
                    tab: 'runs',
                    label: `Inspecting run ${r.run_id.slice(0, 8)}`,
                    // The program only: an argument can be a prompt or a key, and this is stored.
                    meta: `${r.command[0]?.split(/[/\\]/).pop() ?? ''} · ${incomplete ? 'capture incomplete' : (r.status ?? '—')}`,
                    icon: '🔍',
                  });
                }}
                className="text-left px-3 py-1.5 hover:bg-[var(--color-bg-sunken)] transition-colors"
              >
                {/* Row: status + id + duration */}
                <div className="flex items-center gap-2 mb-0.5">
                  {/* #273: an incomplete capture never shows its recorded status as a green dot. */}
                  {!incomplete && <StatusDot status={r.status} />}
                  <div className="relative group flex-1 min-w-0 flex items-center">
                    <code className="font-mono text-xs text-[var(--color-text)] truncate" title={r.run_id}>{shortId(r.run_id, 16)}</code>
                  </div>
                  {incomplete && <CaptureIncompleteBadge recordedStatus={r.status} />}
                  {r.seal_invalid && <SealInvalidBadge />}
                  {r.unsealed && <UnsealedBadge />}
                  <span className="text-[10px] text-[var(--color-text-faint)] font-mono shrink-0 tabular-nums">
                    {r.duration_ms != null ? `${r.duration_ms}ms` : '—'}
                  </span>
                </div>
                {/* Command */}
                <p className="text-[10px] text-[var(--color-text-muted)] font-mono truncate" title={r.command.join(' ')}>
                  {r.command.join(' ')}
                </p>
                {extractScenario(r.command) && (
                  <span className="text-2xs font-mono px-1.5 py-px rounded bg-[var(--color-bg-sunken)] text-[var(--color-text-faint)] truncate max-w-[140px]">
                    {extractScenario(r.command)}
                  </span>
                )}
                {/* Meta row */}
                <div className="flex items-center gap-3 mt-0.5 text-2xs text-[var(--color-text-faint)] font-mono">
                  <span>{r.created_at?.slice(0, 16) ?? '—'}</span>
                  <span title={callGapReason(r.capture_gaps) ?? undefined}>
                    {runCallsText(r.model_call_count, r.tool_call_count, r.capture_gaps)}
                  </span>
                  {r.exit_code !== null && r.exit_code !== 0 && (
                    <span className="text-[var(--color-status-failure)]">exit {r.exit_code}</span>
                  )}
                </div>
                {/* Cost row — only rendered when ClickHouse data is available */}
                {costMap[r.run_id] && (
                  <div className="flex items-center gap-3 mt-0.5 text-2xs text-[var(--color-text-faint)] font-mono">
                    <span title={costMap[r.run_id].unpriced_calls
                      ? `Lower bound: ${costMap[r.run_id].unpriced_calls} call(s) have no price or partial usage`
                      : 'Estimated LLM cost (ClickHouse)'}>
                      {costMap[r.run_id].cost_usd > 0
                        ? `${costMap[r.run_id].unpriced_calls ? '≥ ' : ''}$${costMap[r.run_id].cost_usd.toFixed(6)}`
                        : '—'}
                    </span>
                    <span title="Model API calls tracked in ClickHouse">
                      {costMap[r.run_id].calls > 0 ? `${costMap[r.run_id].calls} calls` : '—'}
                    </span>
                  </div>
                )}
              </button>
              <button
                type="button"
                onClick={() => void clip.copy(r.run_id, r.run_id)}
                title="Copy run ID"
                aria-label={`Copy run ID ${r.run_id}`}
                className="absolute top-1.5 right-[4.75rem] opacity-0 group-hover/run:opacity-100 focus-visible:opacity-100 transition-opacity text-[var(--color-text-faint)] hover:text-[var(--color-text)] px-0.5"
              >
                {clip.stateOf(r.run_id) === 'copied' ? (
                  <span className="text-2xs font-mono text-[var(--color-status-success)]">Copied</span>
                ) : clip.stateOf(r.run_id) === 'failed' ? (
                  <span className="text-2xs font-mono text-[var(--color-status-failure)]">Copy failed</span>
                ) : (
                  <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="currentColor" className="w-3 h-3" aria-hidden="true">
                    <path d="M5 3a1 1 0 000 2h6a1 1 0 100-2H5z"/>
                    <path fillRule="evenodd" d="M3 5a2 2 0 012-2h6a2 2 0 012 2v8a2 2 0 01-2 2H5a2 2 0 01-2-2V5zm2 1a1 1 0 000 2h6a1 1 0 100-2H5zm0 3a1 1 0 000 2h4a1 1 0 100-2H5z" clipRule="evenodd"/>
                  </svg>
                )}
              </button>
              {/*
                Action buttons. Ten always-visible controls per row wrapped onto
                four lines and made every list item enormous — at 233 runs the
                list was unscannable. They now reveal for the selected row and
                on hover/keyboard-focus, so the default state is a dense,
                readable list and every action stays one interaction away.
              */}
              <div
                className={clsx(
                  'px-3 pb-2 space-y-1',
                  selected?.run_id === r.run_id
                    ? 'block'
                    : 'hidden group-hover/run:block group-focus-within/run:block',
                )}
              >
                {/* Replay row: all inspection modes + compare + export */}
                <div className="flex items-center gap-1 flex-wrap">
                  <button
                    onClick={() => onAction(r, 'replay')}
                    disabled={!replayGate.enabled}
                    title={gateTitle(replayGate, 'Forensic replay (read-only inspection)')}
                    className="px-1.5 py-0.5 text-2xs rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:border-[var(--color-border-strong)] uppercase tracking-wider font-medium disabled:opacity-50 disabled:cursor-not-allowed"
                  >replay</button>
                  <button
                    onClick={() => onAction(r, 'dry-run')}
                    disabled={!dryRunGate.enabled}
                    title={gateTitle(dryRunGate, 'Dry-run policy check — lists recorded tool calls; runs nothing')}
                    className="px-1.5 py-0.5 text-2xs rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-status-pending)] hover:border-[var(--color-status-pending)] uppercase tracking-wider font-medium disabled:opacity-50 disabled:cursor-not-allowed"
                  >dry-run</button>
                  <button
                    onClick={() => onAction(r, 'semantic')}
                    disabled={!semanticGate.enabled}
                    title={gateTitle(semanticGate, 'Semantic analysis — compute similarity score across model call responses')}
                    className="px-1.5 py-0.5 text-2xs rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-status-pending)] hover:border-[var(--color-status-pending)] uppercase tracking-wider font-medium disabled:opacity-50 disabled:cursor-not-allowed"
                  >semantic</button>
                  <button
                    onClick={() => onAction(r, 'exact')}
                    disabled={!exactGate.enabled}
                    title={gateTitle(exactGate, 'Exact eligibility — check the preconditions for a byte-exact re-run')}
                    className="px-1.5 py-0.5 text-2xs rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:border-[var(--color-border-strong)] uppercase tracking-wider font-medium disabled:opacity-50 disabled:cursor-not-allowed"
                  >exact</button>
                  {(() => {
                    const isCompareA = compareA === r.run_id;
                    const canCompareVs = !!compareA && compareA !== r.run_id;
                    const buttonLabel = isCompareA ? 'A ×' : canCompareVs ? 'vs A' : 'Cmp';
                    const buttonTitle = isCompareA
                      ? 'Cancel selection'
                      : canCompareVs
                      ? `Compare against ${compareA!.slice(0, 8)}…`
                      : 'Select as baseline for comparison';
                    return (
                      <button
                        type="button"
                        title={buttonTitle}
                        onClick={() => {
                          if (isCompareA) { setCompareA(null); return; }
                          if (canCompareVs) { onCompareTo?.([compareA!, r.run_id]); setCompareA(null); return; }
                          setCompareA(r.run_id);
                        }}
                        disabled={!onCompareTo || loadedCount < 2}
                        className={clsx(
                          'px-1.5 py-0.5 rounded text-[10px] border transition-colors shrink-0',
                          isCompareA
                            ? 'border-[var(--color-accent)] bg-[var(--color-accent)] text-[var(--color-accent-fg)]'
                            : canCompareVs
                            ? 'border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[color-mix(in_oklab,var(--color-accent)_10%,transparent)]'
                            : 'border-[var(--color-border)] hover:border-[var(--color-accent)] hover:text-[var(--color-accent)]',
                          (!onCompareTo || loadedCount < 2) && 'opacity-40 cursor-not-allowed',
                        )}
                      >
                        {buttonLabel}
                      </button>
                    );
                  })()}
                  {onAddToCart && (
                    <button
                      type="button"
                      onClick={() => onAddToCart([r.run_id])}
                      disabled={inCart?.(r.run_id) === true}
                      title={inCart?.(r.run_id) ? 'Already in the evidence cart' : 'Add to the evidence cart (ADR-0239)'}
                      aria-label={`Add run ${r.run_id} to the evidence cart`}
                      className="ml-auto px-1.5 py-0.5 text-2xs rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-accent)] hover:border-[var(--color-accent)] uppercase tracking-wider font-medium disabled:opacity-50 disabled:cursor-default"
                    >{inCart?.(r.run_id) ? 'in cart' : '+ cart'}</button>
                  )}
                  <button
                    onClick={() => onAction(r, 'export')}
                    disabled={!exportGate.enabled}
                    title={gateTitle(exportGate, 'Export signed evidence bundle')}
                    className={clsx(!onAddToCart && 'ml-auto', 'px-1.5 py-0.5 text-2xs rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-accent)] hover:border-[var(--color-accent)] uppercase tracking-wider font-medium disabled:opacity-50 disabled:cursor-not-allowed')}
                  >export ↗</button>
                </div>
                {/* Data ops row: validate + redact + secrets */}
                {(() => {
                  const vs = validationStates[r.run_id];
                  return (
                    <div className="flex items-center gap-1.5 flex-wrap">
                      <button
                        onClick={() => { setValidated(r.run_id); onValidate(r.run_id); }}
                        disabled={vs?.loading === true}
                        title={`Validate capsule schema and required files. CLI equivalent: ${validateCommand(r)}`}
                        className="px-1.5 py-0.5 text-2xs rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:border-[var(--color-border-strong)] uppercase tracking-wider font-medium disabled:opacity-50 disabled:cursor-not-allowed"
                      >
                        {vs?.loading ? 'validating…' : 'validate'}
                      </button>
                      {vs && !vs.loading && vs.result !== null && (
                        vs.result.valid ? (
                          <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-2xs font-mono font-medium border border-[color-mix(in_oklab,var(--color-status-success)_40%,transparent)] bg-[color-mix(in_oklab,var(--color-status-success)_8%,transparent)] text-[var(--color-status-success)]">
                            ✓ valid
                          </span>
                        ) : (
                          <ValidationErrorBadge errors={vs.result.errors} />
                        )
                      )}
                      {vs && !vs.loading && vs.error !== null && (
                        <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-2xs font-mono font-medium border border-[color-mix(in_oklab,var(--color-status-failure)_40%,transparent)] bg-[color-mix(in_oklab,var(--color-status-failure)_8%,transparent)] text-[var(--color-status-failure)]" title={vs.error}>
                          ✗ error
                        </span>
                      )}
                      <button
                        onClick={() => onAction(r, 'redact')}
                        disabled={r.sealed === true || r.seal_invalid === true || !redactGate.enabled}
                        title={gateTitle(redactGate, r.sealed || r.seal_invalid ? SEALED_REDACT_REASON
                          : r.unsealed ? UNSEALED_REDACT_NOTE : 'Re-scan & rewrite redaction-proof.json')}
                        className="px-1.5 py-0.5 text-2xs rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:border-[var(--color-border-strong)] uppercase tracking-wider font-medium disabled:opacity-50 disabled:cursor-not-allowed"
                      >redact</button>
                      <button
                        onClick={() => onShowSecrets(r)}
                        title="View secret scan / redaction proof"
                        className="px-1.5 py-0.5 text-2xs rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:border-[var(--color-border-strong)] uppercase tracking-wider font-medium"
                      >secrets</button>
                      <button
                        onClick={() => onAction(r, 'delete')}
                        disabled={!deleteGate.enabled}
                        title={gateTitle(deleteGate, 'Permanently delete this capsule')}
                        className="px-1.5 py-0.5 text-2xs rounded border border-[color-mix(in_oklab,var(--color-status-failure)_40%,transparent)] text-[var(--color-status-failure)] hover:bg-[color-mix(in_oklab,var(--color-status-failure)_10%,transparent)] uppercase tracking-wider font-medium ml-auto disabled:opacity-50 disabled:cursor-not-allowed"
                      >delete</button>
                    </div>
                  );
                })()}
              </div>
                </div>{/* end content column */}
              </div>{/* end flex items-start */}
            </div>
            );
            })}
          </div>
        </div>
      )}

      {validatedRun && (
        <div className="shrink-0 px-3 py-1">
          <CliEquivalent command={validateCommand(validatedRun)} note={`validate ${shortId(validatedRun.run_id, 16)}`} />
        </div>
      )}

      {/* Honest truncation + cursor load-more (B-1 / ADR-0199) */}
      <div className="shrink-0 [&>div]:py-1">
        <TruncationNotice
          shown={visibleRuns.length}
          total={totalApprox}
          approximate
          hasMore={hasMore}
          loadingMore={loadingMore}
          onLoadMore={loadMore}
        />
      </div>
    </>
  );
}
