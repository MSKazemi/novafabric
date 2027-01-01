import { useAskedFor } from '../../../lib/useAskedFor';
import { useCopyText } from '../../../lib/useCopyText';
import { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import CliEquivalent from '@/components/ui/CliEquivalent';
import { api } from '../../../lib/api';
import type { AssetSummary, LineageEdgePayload, LineageRecord, TimeTravelEdge, OpenLineageExportResult } from '../../../lib/api';
import SealStatusNotice from '../../ui/SealStatusNotice';
import type { AssetRecord, LineageEdgeRecord } from '../../../lib/fixtures';
import type { LineageNode } from '../../../lib/lineage';
import LineageExplorer from './lineage/LineageExplorer';
import LineageInvestigationBar from './lineage/LineageInvestigationBar';
import type { InvestigationLinkContext, InvestigationTarget } from '../../../lib/investigationContext';
import { Loading, ErrorBox } from '../helpers';
import { SuggestInput } from '../../ui/SuggestInput';
import ToggleButton from '../../ui/primitives/ToggleButton';
import CopyButton from '../../ui/CopyButton';
import { FIELD_EDGE } from '../../../lib/fieldClass';
import ActionGateNote, { useActionAvailability } from '../../ui/ActionGateNote';
import LoadError from '../../ui/LoadError';
import PartNotice from '../../ui/PartNotice';
import { FEATURE_CAPABILITY, mayRead } from '../../../lib/featureGate';
import { novaCommand, orPlaceholder, pathWord } from '../../../lib/shell';
import { useCapsuleWord } from '../../../lib/useCapsulePath';
import { readFailureText } from '../../../lib/capabilityState';
import { isRefusal } from '../../../lib/freshness';
import OperationStatus, { BusyDots } from '@/components/ui/OperationStatus';

const LIMIT_OPTIONS = [
  { label: '50', value: 50 },
  { label: '100', value: 100 },
  { label: '200', value: 200 },
  { label: '500', value: 500 },
  // Not "all": the store can hold more edges than this; the explorer reports truncation.
  { label: '5000', value: 5000 },
];

type QueryMode = 'provenance' | 'blast-radius' | 'replay-chain' | 'time-travel';

interface TimeTravelResult {
  mode: 'time-travel';
  ref: string;
  records: TimeTravelEdge[];
  label: string;
  supported: boolean;
  known: boolean;
  /** Why this is not the whole answer; null when it is. */
  cut: string | null;
}

interface StandardResult {
  mode: Exclude<QueryMode, 'time-travel'>;
  ref: string;
  records: LineageRecord[];
  label: string;
  cut: string | null;
}

type QueryResult = StandardResult | TimeTravelResult;

/** The greatest depth the lineage routes take. */
const MAX_DEPTH = 20;

/** Why a provenance or blast-radius answer is not the whole one; null when it is. */
function depthCut(r: { depth: number; truncated?: boolean; nodes_truncated?: boolean }): string | null {
  if (r.nodes_truncated) return 'the server’s row limit cut this answer; a greater depth does not add to it.';
  if (!r.truncated) return null;
  return r.depth < MAX_DEPTH
    ? `there are more beyond depth ${r.depth}. Raise the max depth to see them.`
    : `there are more beyond depth ${MAX_DEPTH}, the greatest this query takes.`;
}

/** A cut answer counts only what was sent, so it is a lower bound. */
function counted(n: number, noun: string, cut: string | null): string {
  return `${cut ? 'at least ' : ''}${n} ${noun}${n !== 1 ? 's' : ''}`;
}

function QueryPanel({ onClose, assets, runIds, edgeTypeFilter }: { onClose: () => void; assets: AssetSummary[]; runIds: string[]; edgeTypeFilter?: string }) {
  const [mode, setMode] = useState<QueryMode>('provenance');
  const [ref, setRef] = useState('');
  const [depth, setDepth] = useState('5');
  const [at, setAt] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<QueryResult | null>(null);

  const suggestions = mode === 'replay-chain' || mode === 'time-travel'
    ? runIds
    : assets.map(a => `${a.name}@${a.version}`);

  const run = useCallback(async () => {
    const trimmed = ref.trim();
    if (!trimmed) return;
    if (mode === 'time-travel' && !at) return;
    setLoading(true);
    setError(null);
    setResult(null);
    try {
      if (mode === 'provenance') {
        const r = await api.provenance(trimmed, Number(depth) || 5, edgeTypeFilter);
        const cut = depthCut(r);
        setResult({ mode, ref: trimmed, records: r.ancestors, cut, label: counted(r.ancestors.length, 'ancestor', cut) });
      } else if (mode === 'blast-radius') {
        const r = await api.blastRadius(trimmed, Number(depth) || 5, edgeTypeFilter);
        const cut = depthCut(r);
        setResult({ mode, ref: trimmed, records: r.descendants, cut, label: counted(r.descendants.length, 'descendant', cut) });
      } else if (mode === 'replay-chain') {
        const r = await api.replayChain(trimmed);
        const cut = r.truncated ? 'the chain goes on past what is shown.' : null;
        setResult({ mode, ref: trimmed, records: r.chain, cut, label: counted(r.chain.length, 'replay', cut) });
      } else {
        // time-travel
        const atIso = at.includes('T') ? at : `${at}T00:00:00Z`;
        const r = await api.timeTravelLineage(trimmed, atIso, Number(depth) || 5);
        // The route does not say which of its two limits cut the answer.
        const cut = r.truncated ? 'the depth limit or the server’s edge limit cut this answer.' : null;
        setResult({
          mode: 'time-travel',
          ref: trimmed,
          records: r.ancestors,
          cut,
          label: `${counted(r.ancestors.length, 'edge', cut)} at ${at}`,
          supported: r.supported,
          // Absent from an older server: assume the ref is known.
          known: r.known !== false,
        });
      }
    } catch (e) {
      setError(readFailureText(e));
    } finally {
      setLoading(false);
    }
  }, [mode, ref, depth, at, edgeTypeFilter]);

  const modeLabel: Record<QueryMode, string> = {
    'provenance': 'Provenance (ancestors)',
    'blast-radius': 'Blast Radius (descendants)',
    'replay-chain': 'Replay Chain',
    'time-travel': 'Time-Travel',
  };

  const refPlaceholder: Record<QueryMode, string> = {
    'provenance': 'asset-name@version or run_id',
    'blast-radius': 'asset-name@version or node_id',
    'replay-chain': 'original run_id',
    'time-travel': 'asset-name@version or run_id',
  };

  const cliEquiv: Record<QueryMode, string> = {
    'provenance': novaCommand('nova lineage provenance', { args: [orPlaceholder(ref, 'ref')], options: [['--depth', String(depth)]] }),
    'blast-radius': novaCommand('nova lineage blast-radius', { args: [orPlaceholder(ref, 'ref')], options: [['--depth', String(depth)]] }),
    'replay-chain': novaCommand('nova lineage replay-chain', { args: [orPlaceholder(ref, 'run_id')] }),
    // The CLI flag is --asof (`nova lineage time-travel --help`), not --at.
    'time-travel': novaCommand('nova lineage time-travel', { args: [orPlaceholder(ref, 'ref')], options: [['--asof', orPlaceholder(at, 'ISO-datetime')]] }),
  };

  const isTimeTravelQueryDisabled = loading || !ref.trim() || (mode === 'time-travel' && !at);

  return (
    <div className="rounded-lg border border-[var(--color-accent)] bg-[color-mix(in_oklab,var(--color-accent)_4%,var(--color-bg-raised))] p-4 space-y-3">
      <div className="flex items-center justify-between">
        <h3 className="text-xs font-semibold text-[var(--color-text)]">Lineage Query</h3>
        <button
          onClick={onClose}
          className="text-[10px] text-[var(--color-text-faint)] hover:text-[var(--color-text)] px-2 py-0.5 rounded border border-[var(--color-border)] transition-colors"
        >
          close
        </button>
      </div>

      {/* Mode select */}
      <div className="flex gap-1 flex-wrap">
        {(['provenance', 'blast-radius', 'replay-chain', 'time-travel'] as QueryMode[]).map((m) => (
          <ToggleButton
            key={m}
            onClick={() => { setMode(m); setResult(null); setError(null); }}
            pressed={mode === m}
            className="px-2.5 py-1 text-[10px]"
          >
            {modeLabel[m]}
          </ToggleButton>
        ))}
      </div>

      {/* Input row */}
      <div className="flex gap-2">
        <SuggestInput
          aria-label={`Lineage reference (${modeLabel[mode]})`}
          value={ref}
          onChange={v => setRef(v)}
          suggestions={suggestions}
          onEnter={run}
          placeholder={refPlaceholder[mode]}
          className={`${FIELD_EDGE} w-full text-xs rounded bg-[var(--color-bg-sunken)] px-2.5 py-1.5 font-mono focus:outline-none`}
        />
        {mode !== 'replay-chain' && mode !== 'time-travel' && (
          <input
            type="number"
            min={1}
            max={20}
            value={depth}
            onChange={e => setDepth(e.target.value)}
            title="Max depth"
            className={`${FIELD_EDGE} w-16 text-xs rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono text-center focus:outline-none`}
          />
        )}
        <button
          onClick={run}
          disabled={isTimeTravelQueryDisabled}
          className="px-3 py-1.5 text-xs rounded border border-[var(--color-accent)] text-[var(--color-accent-on-tint)] bg-[color-mix(in_oklab,var(--color-accent)_10%,transparent)] hover:bg-[color-mix(in_oklab,var(--color-accent)_20%,transparent)] disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
        >
          {loading ? <BusyDots label="Query" /> : 'Query'}
        </button>
        <OperationStatus busy={loading} name="Lineage query" done={result != null} />
      </div>

      {/* Time-travel: datetime-local input */}
      {mode === 'time-travel' && (
        <div className="flex items-center gap-2">
          <label className="text-[10px] text-[var(--color-text-faint)] shrink-0">At:</label>
          <input
            aria-label="Time-travel point in time"
            type="datetime-local"
            value={at}
            onChange={e => setAt(e.target.value)}
            className={`${FIELD_EDGE} flex-1 text-xs rounded bg-[var(--color-bg-sunken)] px-2.5 py-1.5 font-mono focus:outline-none`}
          />
          <input
            type="number"
            min={1}
            max={20}
            value={depth}
            onChange={e => setDepth(e.target.value)}
            title="Max depth"
            className={`${FIELD_EDGE} w-16 text-xs rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono text-center focus:outline-none`}
          />
        </div>
      )}

      {/* CLI equivalent */}
      <div className="font-mono text-[10px] text-[var(--color-text-faint)] px-2 py-1 bg-[var(--color-bg-sunken)] rounded border border-[var(--color-border)]">
        $ {cliEquiv[mode]}
      </div>

      {/* Error */}
      {error && (
        <LoadError what="the lineage query result" error={error} />
      )}

      {/* Results */}
      {result && (
        <div className="space-y-1.5">
          {/* Time-travel unsupported notice */}
          {result.mode === 'time-travel' && !result.supported && (
            <div className="text-xs text-[var(--color-status-pending)] bg-[color-mix(in_oklab,var(--color-status-pending)_8%,transparent)] border border-[color-mix(in_oklab,var(--color-status-pending)_25%,transparent)] rounded px-3 py-2">
              Time-travel not supported by current backend (requires Postgres or KuzuDB)
            </div>
          )}
          {(result.mode !== 'time-travel' || result.supported) && (
            <>
              {!(result.cut && result.records.length === 0) && (
                <div className="text-[10px] text-[var(--color-text-faint)]">
                  {result.label} for <span className="font-mono text-[var(--color-text)]">{result.ref}</span>
                </div>
              )}
              {result.cut && (
                <PartNotice role="note" testId="lineage-query-part" shown="Partial:">
                  {result.cut}
                </PartNotice>
              )}
              {result.records.length === 0 ? (
                // A cut answer proves nothing about what it left out: no "none found" then.
                !result.cut && (
                  <div className="text-xs text-[var(--color-text-faint)] italic px-2 py-3 text-center">
                    {result.mode === 'time-travel' && !result.known ? 'Unknown ref: it is not in the lineage graph.' : <>No {mode === 'provenance' ? 'ancestors' : mode === 'blast-radius' ? 'descendants' : mode === 'time-travel' ? 'edges' : 'replays'} found.</>}
                  </div>
                )
              ) : (
                <div className="max-h-48 overflow-y-auto space-y-1 pr-1">
                  {(result.mode === 'time-travel'
                    ? result.records.map(e => ({
                        key: e.edge_id,
                        title: `${e.source_ref} → ${e.target_ref}`,
                        detail: e.edge_type,
                      }))
                    : result.records.map((rec, i) => ({
                        key: String(i),
                        title: rec.ref || rec.node_id,
                        detail: rec.kind,
                      }))
                  ).map((row, i) => (
                    <div key={row.key} className="flex items-start gap-2 text-[10px] rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-2.5 py-1.5">
                      <span className="shrink-0 font-mono text-[var(--color-text-faint)] w-4 text-right">{i + 1}</span>
                      <div className="min-w-0 flex-1 space-y-px">
                        <div className="font-mono text-[var(--color-text)] truncate" title={row.title}>{row.title}</div>
                        {row.detail && (
                          <div className="text-[var(--color-text-faint)]">{row.detail}</div>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}

// ── LineageImportPanel ────────────────────────────────────────────────────────

export function LineageImportPanel({ runIds }: { runIds: string[] }) {
  const [capsulePath, setCapsulePath] = useState('');
  const gate = useActionAvailability(FEATURE_CAPABILITY.lineageImport);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<Awaited<ReturnType<typeof api.lineageImport>> | null>(null);

  const run = useCallback(async () => {
    const path = capsulePath.trim();
    if (!path) return;
    setLoading(true);
    setError(null);
    setResult(null);
    try {
      const res = await api.lineageImport(path);
      setResult(res);
    } catch (e) {
      setError(readFailureText(e));
    } finally {
      setLoading(false);
    }
  }, [capsulePath]);

  // A folder is in one of these lists, and an import can succeed and still leave it out.
  const leftOut = (result?.folders_without_capsule_yaml?.length ?? 0)
    + (result?.folders_unreadable?.length ?? 0)
    + (result?.folders_with_running_capture?.length ?? 0);
  // The server reads a value without a slash as a run id, which the CLI does not take.
  const cliCmd = novaCommand('nova lineage import', {
    args: [pathWord(capsulePath.includes('/') ? capsulePath : '')],
  });
  const inputClass =
    `${FIELD_EDGE} text-xs rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono focus:outline-none`;

  return (
    <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-4">
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-xs font-semibold text-[var(--color-text)]">Import Lineage from Capsule</h2>
          <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5">
            Import OpenLineage events from a capsule directory into the lineage store.
          </p>
        </div>
      </div>

      <div className="space-y-1">
        <label className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">
          Capsule path or run ID
        </label>
        <SuggestInput
          aria-label="Capsule path or run ID"
          value={capsulePath}
          onChange={setCapsulePath}
          suggestions={runIds}
          placeholder="run_2024_... or /absolute/path/to/capsule"
          className={inputClass + ' w-full'}
          onEnter={gate.enabled ? run : undefined}
        />
      </div>

      <button
        onClick={run}
        disabled={loading || !capsulePath.trim() || !gate.enabled}
        className={[
          'text-xs font-mono px-4 py-1.5 rounded border transition-colors',
          loading || !capsulePath.trim() || !gate.enabled
            ? 'border-[var(--color-border)] text-[var(--color-text-faint)] cursor-not-allowed'
            : 'border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[var(--color-accent)] hover:text-[var(--color-accent-fg)]',
        ].join(' ')}
      >
        {loading ? 'importing…' : 'Import'}
      </button>
      <OperationStatus
        busy={loading}
        name="Lineage import"
        done={!result ? null
          : !result.ok ? 'Lineage import: failed.'
          : result.seal_invalid_runs?.length ? 'Lineage import: finished, but not every seal verifies.'
          : `Lineage import: successful, ${result.imported} imported${leftOut ? `, ${leftOut} folder${leftOut === 1 ? '' : 's'} not imported` : ''}.`}
      />
      <ActionGateNote availability={gate} />

      {error && (
        <ErrorBox message={error} />
      )}

      {result && (
        <div className="space-y-2">
          <div className={[
            'text-xs font-mono font-bold px-3 py-2 rounded border',
            result.ok
              ? 'text-[var(--color-status-success)] border-[color-mix(in_oklab,var(--color-status-success)_35%,transparent)] bg-[color-mix(in_oklab,var(--color-status-success)_8%,transparent)]'
              : 'text-[var(--color-status-failure)] border-[color-mix(in_oklab,var(--color-status-failure)_35%,transparent)] bg-[color-mix(in_oklab,var(--color-status-failure)_8%,transparent)]',
          ].join(' ')}>
            {result.ok ? 'Import successful' : 'Import failed'}
          </div>
          {result.ok && (
            <div className="grid grid-cols-3 gap-2 text-[10px] font-mono">
              <div className="rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-2 py-1.5 space-y-0.5">
                <div className="text-[var(--color-text-faint)] uppercase tracking-wider">Imported</div>
                <div className="text-[var(--color-text)] font-bold">{result.imported}</div>
              </div>
              <div className="rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-2 py-1.5 space-y-0.5">
                <div className="text-[var(--color-text-faint)] uppercase tracking-wider">Skipped</div>
                <div className="text-[var(--color-text)] font-bold">{result.skipped}</div>
              </div>
              <div className="rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-2 py-1.5 space-y-0.5">
                <div className="text-[var(--color-text-faint)] uppercase tracking-wider">Capsules</div>
                <div className="text-[var(--color-text)] font-bold">{result.file_count}</div>
              </div>
            </div>
          )}
          {!!result.invalid_runs?.length && (
            <p role="alert" className="text-xs text-[var(--color-status-failure)] bg-[color-mix(in_oklab,var(--color-status-failure)_8%,transparent)] border border-[color-mix(in_oklab,var(--color-status-failure)_25%,transparent)] rounded px-3 py-2 break-all">
              Lineage could not be imported from: {result.invalid_runs.join(', ')}.
            </p>
          )}
          {!!result.seal_invalid_runs?.length && (
            <p role="alert" className="text-xs text-[var(--color-status-failure)] bg-[color-mix(in_oklab,var(--color-status-failure)_8%,transparent)] border border-[color-mix(in_oklab,var(--color-status-failure)_25%,transparent)] rounded px-3 py-2 break-all">
              Seal does not verify: {result.seal_invalid_runs.join(', ')}. Do not rely on the lineage imported from these runs.
            </p>
          )}
          <p className="text-[10px] text-[var(--color-text-faint)]">{result.note}</p>
        </div>
      )}

      {/* CLI equivalent */}
      <div className="space-y-1">
        <p className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">CLI equivalent</p>
        <div className="relative rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] pl-3 pr-24 py-2">
          <pre className="text-[10px] font-mono text-[var(--color-text-muted)] whitespace-pre-wrap break-words">$ {cliCmd}</pre>
          <div className="absolute top-1.5 right-1.5">
            <CopyButton text={cliCmd} label="CLI" />
          </div>
        </div>
      </div>
    </section>
  );
}

// ── OpenLineageExportPanel — mirrors `nova lineage emit-openlineage` ──────────

export function OpenLineageExportPanel({ runIds }: { runIds: string[] }) {
  const [runId, setRunId] = useState('');
  const [loading, setLoading] = useState(false);
  const asked = useAskedFor([runId.trim()]);
  const [answer, setResult] = useState<OpenLineageExportResult | null>(null);
  const result = asked.matches ? answer : null;
  const [error, setError] = useState<string | null>(null);
  const clip = useCopyText();
  const copyState = clip.stateOf();
  const capsule = useCapsuleWord(runId, runIds, result ? runId.trim() : '');

  const emit = useCallback(async () => {
    const id = runId.trim();
    if (!id) return;
    setLoading(true);
    setError(null);
    setResult(null);
    asked.remember();
    try {
      const r = await api.lineageEmitOpenLineage(id);
      setResult(r);
    } catch (e) {
      setError(readFailureText(e));
    } finally {
      setLoading(false);
    }
  }, [runId]);

  const copyJson = () => {
    if (!result) return;
    void clip.copy(JSON.stringify(result.events, null, 2));
  };

  const inputClass =
    `${FIELD_EDGE} text-xs rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono focus:outline-none w-full`;

  const cliCmd = novaCommand('nova lineage emit-openlineage', { args: [capsule] });

  return (
    <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-4">
      <div>
        <h2 className="text-xs font-semibold text-[var(--color-text)]">Export OpenLineage Events</h2>
        <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5">
          Build OpenLineage-compatible job/run events from a capsule and return them as JSON.
        </p>
      </div>

      <div className="space-y-1">
        <label className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">
          Run ID
        </label>
        <SuggestInput
          aria-label="Run ID"
          value={runId}
          onChange={setRunId}
          suggestions={runIds}
          placeholder="01KRK8..."
          className={inputClass}
          onEnter={emit}
        />
      </div>

      <button
        onClick={emit}
        disabled={loading || !runId.trim()}
        className={[
          'text-xs font-mono px-4 py-1.5 rounded border transition-colors',
          loading || !runId.trim()
            ? 'border-[var(--color-border)] text-[var(--color-text-faint)] cursor-not-allowed'
            : 'border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[var(--color-accent)] hover:text-[var(--color-accent-fg)]',
        ].join(' ')}
      >
        {loading ? 'building…' : 'Export events'}
      </button>
      <OperationStatus
        busy={loading}
        name="OpenLineage export"
        done={!result ? null
          : !result.ok ? `OpenLineage export: failed. ${result.error ?? ''}`.trim()
          : `OpenLineage export: ${result.event_count} event${result.event_count === 1 ? '' : 's'}${result.skipped_lines ? ', and some lines could not be read' : ''}.`}
      />

      {/* CLI reference */}
      <div className="relative rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] pl-3 pr-24 py-2">
        <pre className="text-[11px] font-mono text-[var(--color-text-muted)] whitespace-pre-wrap">{cliCmd}</pre>
        <div className="absolute top-1.5 right-1.5">
          <CopyButton text={cliCmd} label="CLI" />
        </div>
      </div>

      {error && (
        <LoadError what="the OpenLineage events" error={error} />
      )}

      <SealStatusNotice source={result} />

      {result && (
        <div className="space-y-2">
          <div className={[
            'flex items-center justify-between text-xs font-mono font-bold px-3 py-2 rounded border',
            result.ok
              ? 'text-[var(--color-status-success)] border-[color-mix(in_oklab,var(--color-status-success)_35%,transparent)] bg-[color-mix(in_oklab,var(--color-status-success)_8%,transparent)]'
              : 'text-[var(--color-status-failure)] border-[color-mix(in_oklab,var(--color-status-failure)_35%,transparent)] bg-[color-mix(in_oklab,var(--color-status-failure)_8%,transparent)]',
          ].join(' ')}>
            <span>{result.ok ? `✓ ${result.event_count} event${result.event_count !== 1 ? 's' : ''}` : `✗ ${result.error ?? 'failed'}`}</span>
            {result.ok && result.events.length > 0 && (
              <button
                onClick={copyJson}
                className="text-[10px] font-mono px-2 py-px rounded border border-current hover:underline"
              >
                {copyState === 'copied' ? 'copied!' : copyState === 'failed' ? 'copy failed' : 'copy JSON'}
              </button>
            )}
          </div>
          <span className="sr-only" aria-live="polite">{clip.message}</span>
          {!!result.skipped_lines && (
            <p className="text-xs text-[var(--color-status-pending)]">
              {result.skipped_lines} line{result.skipped_lines === 1 ? '' : 's'} of lineage.jsonl could not be read and{' '}
              {result.skipped_lines === 1 ? 'is' : 'are'} not in these events.
            </p>
          )}
          {result.ok && result.events.length > 0 && (
            <pre className="text-[10px] font-mono text-[var(--color-text-muted)] bg-[var(--color-bg-sunken)] rounded border border-[var(--color-border)] px-3 py-2 max-h-64 overflow-auto whitespace-pre-wrap">
              {JSON.stringify(result.events.slice(0, 3), null, 2)}
              {result.events.length > 3 && `\n… and ${result.events.length - 3} more events`}
            </pre>
          )}
        </div>
      )}
    </section>
  );
}

// ── ProvJsonExportPanel ───────────────────────────────────────────────────────

function ProvJsonExportPanel({ runIds }: { runIds: string[] }) {
  const [runId, setRunId] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<{ ok: boolean; run_id: string; document: object; note: string } | null>(null);
  const capsule = useCapsuleWord(runId, runIds, result?.run_id);

  function handleExport() {
    const id = runId.trim();
    if (!id) return;
    setLoading(true);
    setError(null);
    setResult(null);
    api.exportProvJson(id)
      .then(r => setResult(r))
      .catch(e => setError(readFailureText(e)))
      .finally(() => setLoading(false));
  }

  return (
    <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-4">
      <div className="flex items-start justify-between gap-2">
        <div>
          <h2 className="text-xs font-semibold text-[var(--color-text)]">PROV-JSON Export</h2>
          <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5">
            Export W3C PROV-JSON lineage document — mirrors <code className="font-mono">nova lineage export-prov</code>
          </p>
        </div>
      </div>

      <div className="flex gap-2 items-end">
        <div className="flex-1">
          <SuggestInput
            aria-label="Run ID to export as PROV-JSON"
            value={runId}
            onChange={setRunId}
            suggestions={runIds}
            placeholder="run_id"
            className={`${FIELD_EDGE} text-xs rounded bg-[var(--color-bg-sunken)] px-2.5 py-1.5 font-mono focus:outline-none w-full`}
          />
        </div>
        <button
          type="button"
          onClick={handleExport}
          disabled={loading || !runId.trim()}
          className="px-3 py-1.5 text-xs rounded border border-[var(--color-accent)] text-[var(--color-accent-on-tint)] bg-[color-mix(in_oklab,var(--color-accent)_10%,transparent)] hover:bg-[color-mix(in_oklab,var(--color-accent)_20%,transparent)] disabled:opacity-40 disabled:cursor-not-allowed transition-colors whitespace-nowrap"
        >
          {loading ? 'Exporting…' : 'Export PROV-JSON'}
        </button>
        <OperationStatus busy={loading} name="PROV-JSON export" done={result != null} />
      </div>
      {/* --output: the default is inside the capsule, which a sealed one refuses. */}
      <CliEquivalent
        command={novaCommand('nova lineage export-prov', { args: [capsule], options: [['--output', 'prov.json']] })}
      />

      <p className="text-[10px] text-[var(--color-text-faint)]">
        W3C PROV-JSON — requires <code className="font-mono">lineage.jsonl</code> in the capsule
      </p>

      {error && (
        <LoadError what="the PROV-JSON document" error={error} />
      )}

      {result && (
        <div className="space-y-2">
          <div className="flex items-center justify-between">
            <span className="text-[10px] text-[var(--color-text-faint)]">run_id: <span className="font-mono">{result.run_id}</span></span>
            <CopyButton text={JSON.stringify(result.document, null, 2)} />
          </div>
          <pre className="text-[10px] font-mono bg-[var(--color-bg-sunken)] rounded p-2 overflow-auto max-h-64 whitespace-pre-wrap break-all">
            {JSON.stringify(result.document, null, 2)}
          </pre>
          {result.note && (
            <p className="text-[10px] text-[var(--color-text-faint)]">{result.note}</p>
          )}
        </div>
      )}
    </section>
  );
}

export default function LineageTab({
  refreshTick,
  onCountChange,
  onInvestigate,
}: {
  refreshTick: number;
  onCountChange?: (n: number | undefined) => void;
  /** #255 — open the Runs views on the run this investigation is about. */
  onInvestigate?: (target: InvestigationTarget, ctx: InvestigationLinkContext) => void;
}) {
  const [edges, setEdges] = useState<LineageEdgePayload[] | null>(null);
  // The edges endpoint also reports the store's true edge count and whether older edges
  // were left out (bounded paging); the explorer says so instead of implying completeness.
  const [storeTotal, setStoreTotal] = useState<number | undefined>(undefined);
  const [truncated, setTruncated] = useState(false);
  const [assets, setAssets] = useState<AssetSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [limit, setLimit] = useState(100);
  const [edgeTypeFilter, setEdgeTypeFilter] = useState('all');
  const [nodeSearch, setNodeSearch] = useState('');
  const [showQuery, setShowQuery] = useState(false);
  const [selectedNode, setSelectedNode] = useState<LineageNode | null>(null);

  // Keep a ref so refresh never re-creates just because the parent re-renders
  const onCountChangeRef = useRef(onCountChange);
  useEffect(() => { onCountChangeRef.current = onCountChange; }, [onCountChange]);

  // Counts the refusals: an answer to a request sent before one must not bring the edges back.
  const refusals = useRef(0);
  const refresh = useCallback(async () => {
    const sentAt = refusals.current;
    setError(null);
    try {
      const [e, a] = await Promise.all([
        api.edges(limit),
        // The graph does not need the asset list, so a server without it still shows the edges.
        mayRead('registry').then(async ok => (ok ? (await api.listAssets()).assets : [])),
      ]);
      if (sentAt !== refusals.current) return;
      setEdges(e.edges);
      setStoreTotal(typeof e.total === 'number' ? e.total : undefined);
      setTruncated(e.truncated === true);
      setAssets(a);
      onCountChangeRef.current?.(e.count);
    } catch (e) {
      if (sentAt !== refusals.current) return;
      if (isRefusal(e)) {
        refusals.current++;
        setEdges(null);
        setAssets(null);
        setStoreTotal(undefined);
        setTruncated(false);
        setSelectedNode(null);
        onCountChangeRef.current?.(undefined);
      }
      setError(readFailureText(e));
    }
  }, [limit]); // onCountChange intentionally excluded — accessed via ref

  useEffect(() => { refresh(); }, [refresh, refreshTick]);

  const ancestors = useMemo<LineageNode[]>(() => {
    if (!selectedNode || !edges) return [];
    const parentMap = new Map<string, string>();
    for (const e of edges) parentMap.set(e.target, e.source);
    const chain: string[] = [];
    let cur = parentMap.get(selectedNode.id);
    const visited = new Set<string>();
    while (cur && !visited.has(cur)) { visited.add(cur); chain.unshift(cur); cur = parentMap.get(cur); }
    if (chain.length === 0) return [];
    const nodeById = new Map<string, LineageNode>();
    for (const e of edges) {
      if (!nodeById.has(e.source)) nodeById.set(e.source, { id: e.source, data: { kind: 'asset', ref: e.source, label: e.source }, position: { x: 0, y: 0 }, type: 'lineage' } as LineageNode);
      if (!nodeById.has(e.target)) nodeById.set(e.target, { id: e.target, data: { kind: 'asset', ref: e.target, label: e.target }, position: { x: 0, y: 0 }, type: 'lineage' } as LineageNode);
    }
    return chain.map(id => nodeById.get(id) ?? ({ id, data: { kind: 'asset', ref: id, label: id }, position: { x: 0, y: 0 }, type: 'lineage' } as LineageNode));
  }, [selectedNode, edges]);

  // Memoised: the explorer derives its scope and store check from these arrays' identity.
  const adaptedEdges = useMemo<LineageEdgeRecord[]>(() => (edges ?? []).map((e) => ({
    edge_id: e.edge_id,
    edge_type: e.edge_type as LineageEdgeRecord['edge_type'],
    source: e.source,
    target: e.target,
    capsule_run_id: e.capsule_run_id,
    confidence: e.confidence,
    created_at: e.created_at,
    direction: e.direction,
  })), [edges]);

  const adaptedAssets = useMemo<AssetRecord[]>(() => (assets ?? []).map((a) => ({
    name: a.name,
    version: a.version,
    asset_type: a.asset_type as AssetRecord['asset_type'],
    status: (a.status === 'production' || a.status === 'promoted' ? 'promoted' : 'development'),
    recorded_status: a.status,
    description: '',
    spec: {},
  })), [assets]);

  const filteredEdges = useMemo(() => {
    const q = nodeSearch.trim().toLowerCase();
    return adaptedEdges.filter(e => {
      if (edgeTypeFilter !== 'all' && e.edge_type !== edgeTypeFilter) return false;
      if (!q) return true;
      return e.source.toLowerCase().includes(q) || e.target.toLowerCase().includes(q);
    });
  }, [adaptedEdges, edgeTypeFilter, nodeSearch]);

  if (error && !edges) return <LoadError variant="bordered" what="the lineage edges" error={error} onRetry={refresh} />;
  if (!edges || !assets) return <Loading />;

  const edgeTypes = [...new Set(edges.map(e => e.edge_type))].sort();


  return (
    <div className="space-y-3">
      <h2 className="sr-only">Lineage explorer</h2>
      <LineageInvestigationBar edges={adaptedEdges} truncated={truncated} onInvestigate={onInvestigate} />
      {error && (
        // A failed reload (refresh tick, or a new "Show" limit) keeps the last edges on
        // screen; without this the count and graph read as the answer to the new request.
        <LoadError
          stale
          variant="bordered"
          what="the lineage edges"
          error={error}
          note={`The edges below are from the last successful load (${edges.length} edge${edges.length === 1 ? '' : 's'}) and may not match the current settings.`}
          onRetry={refresh}
        />
      )}
      {/* Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-3">
          <p className="text-xs text-[var(--color-text-muted)]">
            {filteredEdges.length}{filteredEdges.length !== adaptedEdges.length ? ` / ${adaptedEdges.length}` : ''} edge{filteredEdges.length === 1 ? '' : 's'}
            {truncated && storeTotal !== undefined ? ` loaded of ${storeTotal}` : ''}
          </p>
          <button
            onClick={() => setShowQuery(q => !q)}
            aria-expanded={showQuery}
            className={[
              'text-[10px] px-2 py-0.5 rounded border transition-colors',
              showQuery
                ? 'border-[var(--color-accent)] text-[var(--color-accent)] bg-[color-mix(in_oklab,var(--color-accent)_10%,transparent)]'
                : 'border-[var(--color-border)] text-[var(--color-text-faint)] hover:text-[var(--color-text-muted)] hover:border-[var(--color-accent)]',
            ].join(' ')}
          >
            {showQuery ? '▴ hide query' : '⌕ query provenance / blast-radius / replay-chain / time-travel'}
          </button>
        </div>
        <div className="flex items-center gap-3">
          <label className="flex items-center gap-1 text-xs text-[var(--color-text-muted)]">
            Show:
            <select
              value={limit}
              onChange={(e) => setLimit(Number(e.target.value))}
              className={`${FIELD_EDGE} bg-[var(--color-bg-sunken)] rounded px-1 py-0.5 text-xs text-[var(--color-text)] cursor-pointer`}
            >
              {LIMIT_OPTIONS.map((o) => (
                <option key={o.value} value={o.value}>{o.label}</option>
              ))}
            </select>
            edges
          </label>
          <button onClick={refresh} className="text-xs text-[var(--color-text-muted)] hover:text-[var(--color-text)]">
            refresh
          </button>
        </div>
      </div>

      {/* Lineage query panel */}
      {showQuery && (
        <QueryPanel
          onClose={() => setShowQuery(false)}
          assets={assets}
          runIds={[...new Set(edges.map(e => e.capsule_run_id).filter(Boolean))]}
          edgeTypeFilter={edgeTypeFilter}
        />
      )}

      {/* Filter row */}
      <div className="flex items-center gap-2">
        <input
          aria-label="Search lineage nodes by name"
          type="search"
          value={nodeSearch}
          onChange={e => setNodeSearch(e.target.value)}
          placeholder="Search node name…"
          className={`${FIELD_EDGE} flex-1 text-xs rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono focus:outline-none`}
        />
        <select
          aria-label="Filter lineage edges by type"
          value={edgeTypeFilter}
          onChange={e => setEdgeTypeFilter(e.target.value)}
          className={`${FIELD_EDGE} rounded bg-[var(--color-bg-sunken)] px-1.5 py-1.5 font-mono text-xs`}
        >
          <option value="all">all types</option>
          {edgeTypes.map(t => <option key={t} value={t}>{t}</option>)}
        </select>
      </div>

      {selectedNode && ancestors.length > 0 && (
        <nav className="flex items-center gap-1 text-[10px] text-[var(--color-text-faint)] mb-2 flex-wrap">
          {ancestors.map((n, i) => (
            <span key={n.id} className="flex items-center gap-1">
              {i > 0 && <span>→</span>}
              <button
                type="button"
                onClick={() => setSelectedNode(n)}
                className="hover:text-[var(--color-text)] hover:underline transition-colors"
              >{n.data.label ?? n.id}</button>
            </span>
          ))}
          <span>→</span>
          <span className="text-[var(--color-text)] font-medium">{selectedNode.data.label ?? selectedNode.id}</span>
        </nav>
      )}
      <LineageExplorer
        edges={filteredEdges}
        assets={adaptedAssets}
        loadedCount={adaptedEdges.length}
        storeTotal={storeTotal}
        truncated={truncated}
        filtered={filteredEdges.length !== adaptedEdges.length || nodeSearch.trim() !== '' || edgeTypeFilter !== 'all'}
        onNodeSelect={setSelectedNode}
        onInvestigate={onInvestigate}
      />

      {/* Lineage import panel */}
      <LineageImportPanel
        runIds={[...new Set(edges.map(e => e.capsule_run_id).filter(Boolean))]}
      />

      {/* OpenLineage export panel */}
      <OpenLineageExportPanel
        runIds={[...new Set(edges.map(e => e.capsule_run_id).filter(Boolean))]}
      />

      {/* PROV-JSON export panel */}
      <ProvJsonExportPanel
        runIds={[...new Set(edges.map(e => e.capsule_run_id).filter(Boolean))]}
      />
    </div>
  );
}
