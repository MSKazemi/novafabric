/** The states of `src/components/ui/`. Keys are file names; see docs/developer-guide.md. */
import { useState } from 'react';
import ActionButton from '../../src/components/ui/ActionButton';
import ActionGateNote, { ActionGateNotes } from '../../src/components/ui/ActionGateNote';
import CapabilityGate, { CapabilityPending, TabCapabilityGate } from '../../src/components/ui/CapabilityGate';
import CaptureGapNotice from '../../src/components/ui/CaptureGapNotice';
import { SeriesPatterns, SeriesPoint, SeriesSwatch, seriesDash, seriesFill } from '../../src/components/ui/chartSeries';
import ChartCard from '../../src/components/ui/ChartCard';
import CliEquivalent from '../../src/components/ui/CliEquivalent';
import CommandPalette, { type Command } from '../../src/components/ui/CommandPalette';
import ConfirmDialog from '../../src/components/ui/ConfirmDialog';
import Combobox from '../../src/components/ui/Combobox';
import CopyButton, { COPIED_MS } from '../../src/components/ui/CopyButton';
import DataTable, { type Column } from '../../src/components/ui/DataTable';
import EmptyState from '../../src/components/ui/EmptyState';
import ErrorBoundary from '../../src/components/ui/ErrorBoundary';
import FeatureUnavailable from '../../src/components/ui/FeatureUnavailable';
import FreshnessIndicator from '../../src/components/ui/FreshnessIndicator';
import KeyboardHelp from '../../src/components/ui/KeyboardHelp';
import LoadError from '../../src/components/ui/LoadError';
import NotErasedNotice from '../../src/components/ui/NotErasedNotice';
import OperationStatus, { BusyDots } from '../../src/components/ui/OperationStatus';
import PartNotice from '../../src/components/ui/PartNotice';
import PollFreshnessIndicator from '../../src/components/ui/PollFreshnessIndicator';
import RunName from '../../src/components/ui/RunName';
import SealCountNotice from '../../src/components/ui/SealCountNotice';
import SealStatusNotice from '../../src/components/ui/SealStatusNotice';
import Skeleton, { SkeletonRows } from '../../src/components/ui/Skeleton';
import Sparkline from '../../src/components/ui/Sparkline';
import { SuggestInput } from '../../src/components/ui/SuggestInput';
import SuggestionsNotice, { LoadFailedNotice } from '../../src/components/ui/SuggestionsNotice';
import TruncationNotice from '../../src/components/ui/TruncationNotice';
import TrustRadarGlyph from '../../src/components/ui/TrustRadarGlyph';
import UnusableCapsulesNotice from '../../src/components/ui/UnusableCapsulesNotice';
import { Badge, Button, StatusPill } from '../../src/components/ui/primitives';
import { ServeApiError, type RadarAxis, type RadarAxisState, type RunSummary } from '../../src/lib/api';
import { actionAvailability, type ActionAvailability, type CapabilityStatus } from '../../src/lib/capabilityState';
import type { GatedFeature } from '../../src/lib/featureGate';
import { FIELD_EDGE } from '../../src/lib/fieldClass';
import { INITIAL_LIVE_TRACKER, type LivePhase, type LiveTracker } from '../../src/lib/freshness';
import { INITIAL_POLL_TRACKER, type PollPhase, type PollTracker } from '../../src/lib/pollFreshness';
import { NOT_ENABLED, NOT_SERVED, REFUSED_COPY, mockRun } from './mocks';
import { each, noop, press, type, type GalleryStates } from './state';

const MINUTE = 60_000;
const now = Date.now();
const never = () => new Promise<never>(() => {});

// --- gates -------------------------------------------------------------------

const EXPORT: GatedFeature = {
  capability: 'evidence', feature: 'Exporting an Evidence Bundle', cli: 'nova export-evidence CAPSULE_DIR --output BUNDLE_ZIP --key KEY_PEM',
};
const SERVED = { state: 'available' } as const;
const GATES: Record<CapabilityStatus, ActionAvailability> = {
  supported: actionAvailability(EXPORT, SERVED),
  unsupported: actionAvailability(EXPORT, { state: 'not-served', serverVersion: '0.1.0', dashboardVersion: '0.2.0' }),
  'not-configured': actionAvailability({ capability: NOT_ENABLED, feature: 'Live topology' }, { state: 'not-enabled', flag: '--topology' }),
  'not-permitted': actionAvailability(EXPORT, SERVED, null, false, { required: 'write', held: 'read' }),
  denied: actionAvailability(EXPORT, SERVED, 403),
  unknown: actionAvailability(EXPORT, { state: 'unknown' }),
  stale: actionAvailability(EXPORT, SERVED, null, true),
};
const SILENT: CapabilityStatus[] = ['supported', 'unknown'];

// --- freshness ---------------------------------------------------------------

const loaded: LiveTracker = { ...INITIAL_LIVE_TRACKER, everOpened: true, currentAt: now - 2 * MINUTE };
const LIVE: Record<LivePhase, LiveTracker> = {
  connecting: INITIAL_LIVE_TRACKER,
  live: { ...loaded, streamOpen: true },
  resyncing: { ...loaded, streamOpen: true, resyncing: true },
  // "Offline" starts 30 s after the drop: a drop in the future stays "reconnecting".
  reconnecting: { ...loaded, downSince: now + 24 * 60 * MINUTE },
  offline: { ...loaded, downSince: now - MINUTE },
  stale: { ...loaded, streamOpen: true, syncFailed: true },
  refused: { ...INITIAL_LIVE_TRACKER, refused: true },
};

const POLL_MS = MINUTE;
const polled: PollTracker = { ...INITIAL_POLL_TRACKER, lastSuccessAt: now };
const old: PollTracker = { ...polled, lastSuccessAt: now - 10 * MINUTE };
const POLL: Record<PollPhase, PollTracker> = {
  connecting: { ...INITIAL_POLL_TRACKER, inFlight: true },
  live: polled,
  refreshing: { ...old, inFlight: true },
  paused: { ...old, paused: true },
  retrying: { ...old, failures: 2 },
  stale: old,
  refused: { ...INITIAL_POLL_TRACKER, failures: 1, refused: true },
};

// --- tables, lists, charts -----------------------------------------------------

const RUNS: RunSummary[] = ['success', 'failed', 'running'].map((status, i) =>
  mockRun({ run_id: `run-20260102-09000${i}-000${i}`, status, model_call_count: 3 - i }));
const COLUMNS: Column<RunSummary>[] = [
  { key: 'run_id', header: 'Run', sortValue: (r) => r.run_id },
  { key: 'status', header: 'Status', className: 'w-24', render: (r) => <StatusPill status={r.status} /> },
  { key: 'model_call_count', header: 'Calls', className: 'w-16', align: 'right', sortValue: (r) => r.model_call_count },
];
const table = { columns: COLUMNS, rows: RUNS, rowKey: (r: RunSummary) => r.run_id, maxHeight: 130 };

const TREND = [4, 9, 6, 12, 7, 14, 11];

const AXIS: Record<RadarAxisState, number | null> = { ok: 1, warn: 0.6, fail: 0.2, na: null };
const axes = (...states: RadarAxisState[]): RadarAxis[] =>
  states.map((state, i) => ({ key: `a${i}`, label: ['Seal', 'Signer', 'Capture', 'Lineage', 'Replay'][i] ?? `Axis ${i}`, state, value: AXIS[state] }));

const COMMANDS: Command[] = [
  { id: 'runs', label: 'Runs', group: 'View', run: noop },
  { id: 'registry', label: 'Registry', group: 'View', cli: 'nova list', run: noop },
  { id: 'kg', label: 'Knowledge graph', group: 'View', cli: 'nova kg status', run: noop },
];

const NAMES = ['run-20260102-090000-0001', 'run-20260102-090500-0002', 'run-20260103-100000-0003'];

function Suggest({ start = '' }: { start?: string }) {
  const [value, setValue] = useState(start);
  return (
    <SuggestInput
      aria-label="Run id" placeholder="Run id" className={`h-7 px-2 rounded text-xs ${FIELD_EDGE}`}
      value={value} onChange={setValue} suggestions={NAMES}
    />
  );
}

function NotedCombobox() {
  const [value, setValue] = useState('');
  return (
    <div className="relative">
      <Combobox
        aria-label="Model" className={`h-7 px-2 rounded text-xs ${FIELD_EDGE}`}
        value={value} onValueChange={setValue} onPick={setValue} options={NAMES}
        listLabel="Observed model values" announcement="3 suggestions. The list is partial."
        listNote="Partial list — more values exist; type to narrow."
      />
    </div>
  );
}

function Broken({ message }: { message: string }): never {
  throw new Error(message);
}

export const SHARED: Record<string, GalleryStates> = {
  'ActionButton.tsx': {
    plain: { show: <ActionButton onClick={noop} icon="search">Scan again</ActionButton> },
    disabled: { show: <ActionButton onClick={noop} disabled>Scan again</ActionButton> },
    pending: { show: <ActionButton onClick={noop} pending>Scan again</ActionButton> },
    'asks first: press it': {
      show: (
        <ActionButton onClick={noop} variant="danger" confirm={{ title: 'Delete this capsule?', confirmLabel: 'Delete capsule', tone: 'danger' }}>
          Delete capsule
        </ActionButton>
      ),
    },
    'asks first, asking': {
      stage: 260,
      act: press(),
      show: (
        <ActionButton
          onClick={noop} variant="danger"
          confirm={{ title: 'Delete this capsule?', body: 'It cannot be restored.', confirmLabel: 'Delete capsule', tone: 'danger' }}
        >
          Delete capsule
        </ActionButton>
      ),
    },
  },
  'ActionGateNote.tsx': {
    ...each(GATES, (status, availability) => ({
      show: <ActionGateNote availability={availability} />,
      ...(SILENT.includes(status) && { nothing: true as const }),
    })),
    'several actions, stale said once': { show: <ActionGateNotes gates={[GATES.stale, { ...GATES.stale }, GATES['not-permitted']]} /> },
  },
  'CapabilityGate.tsx': {
    served: { show: <CapabilityGate gate={EXPORT}>The view.</CapabilityGate> },
    'not served by this release': { show: <CapabilityGate gate={{ capability: NOT_SERVED, feature: 'Cost analysis' }}>The view.</CapabilityGate> },
    'needs a flag of nova serve': { show: <CapabilityGate gate={{ capability: NOT_ENABLED, feature: 'Live topology' }}>The view.</CapabilityGate> },
    'first answer not in yet': { show: <CapabilityPending /> },
    'a tab without a gate': { show: <TabCapabilityGate gate={undefined}>The tab.</TabCapabilityGate> },
  },
  'CaptureGapNotice.tsx': {
    'some could not record every call': { show: <CaptureGapNotice source={{ runs_with_capture_gaps: 2 }} /> },
    'some not checked': { show: <CaptureGapNotice source={{ capture_gaps_unchecked_runs: 1 }} /> },
    'nothing to say': { nothing: true, show: <CaptureGapNotice source={{}} /> },
  },
  'chartSeries.tsx': {
    'line marks, as the legend and the points show them': {
      show: (
        <svg width={240} height={60} aria-label="Six series told apart by dash and point shape">
          {[0, 1, 2, 3, 4, 5].map((i) => (
            <g key={i}>
              <line x1={8} x2={200} y1={6 + i * 9} y2={6 + i * 9} stroke="var(--color-accent)" strokeWidth={2} strokeDasharray={seriesDash(i)} />
              <SeriesPoint index={i} cx={220} cy={6 + i * 9} r={3} color="var(--color-accent)" />
            </g>
          ))}
        </svg>
      ),
    },
    'bar hatches': {
      show: (
        <svg width={240} height={60} aria-label="Six series told apart by hatch">
          <SeriesPatterns id="gallery-hatch" colors={Array.from({ length: 6 }, () => 'var(--color-accent)')} />
          {[0, 1, 2, 3, 4, 5].map((i) => (
            <rect key={i} x={i * 40} width={32} height={60} fill={seriesFill('gallery-hatch', i, 'var(--color-accent)')} />
          ))}
        </svg>
      ),
    },
    'legend swatches': {
      show: (
        <div className="gallery-row">
          {[0, 1, 2].map((i) => <SeriesSwatch key={i} kind="bar" index={i} color="var(--color-accent)" />)}
          {[0, 1, 2].map((i) => <SeriesSwatch key={i} kind="line" index={i} color="var(--color-accent)" />)}
        </div>
      ),
    },
  },
  'ChartCard.tsx': {
    plain: { show: <ChartCard title="Runs per day"><Sparkline values={TREND} width={240} height={60} /></ChartCard> },
    'approximate, with a legend': {
      show: <ChartCard title="Runs per day" approximate legend={<Badge tone="info">7 days</Badge>}><Sparkline values={TREND} width={240} height={60} /></ChartCard>,
    },
    loading: { show: <ChartCard title="Runs per day" loading>Not shown.</ChartCard> },
  },
  'CommandPalette.tsx': {
    'every command': { stage: 360, show: <CommandPalette commands={COMMANDS} onClose={noop} /> },
    'a match': { stage: 360, act: type('reg'), show: <CommandPalette commands={COMMANDS} onClose={noop} /> },
    'no match': { stage: 360, act: type('zzz'), show: <CommandPalette commands={COMMANDS} onClose={noop} /> },
    searching: { stage: 360, act: type('zzz'), show: <CommandPalette commands={COMMANDS} onClose={noop} search={never} /> },
    'search failed': {
      stage: 360, act: type('zzz'),
      show: <CommandPalette commands={COMMANDS} onClose={noop} search={() => Promise.reject(new Error('HTTP 503'))} />,
    },
    'search failed in part': {
      stage: 360, act: type('run'),
      show: (
        <CommandPalette
          commands={COMMANDS} onClose={noop}
          search={() => Promise.reject(Object.assign(new Error('HTTP 503'), { partial: [{ id: 'r1', label: NAMES[0]!, group: 'Run', run: noop }] }))}
        />
      ),
    },
  },
  'ConfirmDialog.tsx': {
    plain: {
      stage: 260,
      show: <ConfirmDialog title="Rebuild the index?" body="Reads stay available." confirmLabel="Rebuild index" onConfirm={noop} onCancel={noop} />,
    },
    danger: {
      stage: 260,
      show: <ConfirmDialog tone="danger" title="Delete this capsule?" body="It cannot be restored." confirmLabel="Delete capsule" onConfirm={noop} onCancel={noop} />,
    },
    'an answer is missing': {
      stage: 260,
      show: <ConfirmDialog confirmDisabled title="Change the role?" body="Choose a role first." confirmLabel="Change role" onConfirm={noop} onCancel={noop} />,
    },
    pending: { stage: 260, show: <ConfirmDialog pending title="Rebuild the index?" body="Reads stay available." onConfirm={noop} onCancel={noop} /> },
    'title only': { stage: 260, show: <ConfirmDialog title="Sign out?" onConfirm={noop} onCancel={noop} /> },
  },
  'CliEquivalent.tsx': {
    plain: { show: <CliEquivalent command="nova kg status" /> },
    'with a note': { show: <CliEquivalent command="nova pii erase <subject_id>" note="writes no request to the queue below" /> },
    'long command wraps': {
      show: <CliEquivalent command="nova incident open --title <title> --classification <classification> --severity high --occurred-at <occurred_at>" />,
    },
  },
  'Combobox.tsx': {
    'open, with a note on a partial list': { stage: 170, act: type('run'), show: <NotedCombobox /> },
  },
  'CopyButton.tsx': {
    plain: { show: <CopyButton text="nova kg status" /> },
    'own label': { show: <CopyButton text="nova kg status" label="Copy command" /> },
    // "Copied" ends by itself, so the button is pressed again before it does.
    copied: { act: press(), repeatMs: COPIED_MS - 300, show: <CopyButton text="nova kg status" /> },
    'clipboard refused': { act: press(), show: <CopyButton text={`${REFUSED_COPY}nova kg status`} /> },
  },
  'DataTable.tsx': {
    rows: { wide: true, show: <DataTable {...table} /> },
    sorted: { wide: true, act: press('[role=columnheader] button'), show: <DataTable {...table} /> },
    'rows open, with actions': {
      wide: true, show: <DataTable {...table} onRowClick={noop} rowActions={() => <Button size="sm">Verify</Button>} />,
    },
    'cut, and says so': {
      wide: true, show: <DataTable {...table} footer={<TruncationNotice shown={3} total={1200} hasMore onLoadMore={noop} />} />,
    },
    'wider than its place: scrolls sideways': { show: <DataTable {...table} minWidth={640} /> },
    loading: { show: <DataTable {...table} loading /> },
    empty: { show: <DataTable {...table} rows={[]} /> },
    'empty, own words': { show: <DataTable {...table} rows={[]} empty={<EmptyState message="No run matches this filter." />} /> },
    error: { show: <DataTable {...table} error="HTTP 503" onRetry={noop} /> },
  },
  'EmptyState.tsx': {
    ...each<'bordered' | 'fill' | 'inline', string>(
      { bordered: 'No runs yet.', fill: 'No runs yet.', inline: 'No runs yet.' },
      (variant, message) => ({ show: <EmptyState variant={variant} message={message} hint="They appear here when a capture ends." /> }),
    ),
    'with a command': { show: <EmptyState message="The graph is empty." cliCommand="nova kg status" /> },
    'icon and action': { show: <EmptyState icon="◎" message="No run is selected." action={<Button variant="primary">Choose a run</Button>} /> },
  },
  'ErrorBoundary.tsx': {
    'no error': { show: <ErrorBoundary>The view.</ErrorBoundary> },
    'the view crashed': { show: <ErrorBoundary><Broken message="Cannot read the run list" /></ErrorBoundary> },
    'own label': { show: <ErrorBoundary label="The Runs view hit an error."><Broken message="Cannot read the run list" /></ErrorBoundary> },
    'a file of the build is missing': { show: <ErrorBoundary><Broken message="Failed to fetch dynamically imported module" /></ErrorBoundary> },
  },
  'FeatureUnavailable.tsx': {
    'with a command': {
      show: <FeatureUnavailable feature="Sigstore signing" reason="the sigstore extra is not installed on this server" enable="pip install 'novafabric[sigstore]'" cli="nova kg status" />,
    },
    'no command, no note': {
      show: <FeatureUnavailable feature="Live topology" reason="this server was started without --topology" enable="nova serve --experimental --topology" enableNote="" />,
    },
  },
  'FreshnessIndicator.tsx': each(LIVE, (_phase, tracker) => ({ show: <FreshnessIndicator subject="Runs list" tracker={tracker} tickMs={0} /> })),
  'KeyboardHelp.tsx': {
    'general keys': { stage: 640, wide: true, show: <KeyboardHelp onClose={noop} /> },
    'with the keys of the views': {
      stage: 640, wide: true,
      show: <KeyboardHelp onClose={noop} tabShortcuts={[{ key: 'g h', label: 'Home' }, { key: 'g r', label: 'Runs' }]} about={<p>About this console</p>} />,
    },
  },
  'LoadError.tsx': {
    refused: { show: <LoadError what="the audit log" error={new ServeApiError(403, 'The token needs the admin scope.')} /> },
    'not on this server': { show: <LoadError what="the audit log" error={new ServeApiError(404, 'Not Found')} cli="nova kg status" /> },
    failed: { show: <LoadError what="the audit log" error={new Error('The server did not answer.')} /> },
    'can be retried': { show: <LoadError what="the audit log" error={new Error('The server did not answer.')} onRetry={noop} /> },
    'stale data on screen': { show: <LoadError stale what="the audit log" error={new Error('The server did not answer.')} note="The entries below are from the last successful read." onRetry={noop} /> },
    'in place of a view': { show: <LoadError variant="bordered" what="the audit log" error={new Error('The server did not answer.')} onRetry={noop} /> },
  },
  'NotErasedNotice.tsx': {
    'left in stores': { show: <NotErasedNotice what="Capsule run-1 deleted" stores={['search index', 'object store']} /> },
    'left on the disk': { show: <NotErasedNotice what="Capsule run-1 deleted" stores={undefined} residue="run-1.partial" /> },
    'both, can be dismissed': { show: <NotErasedNotice what="Capsule run-1 deleted" stores={['search index']} residue="run-1.partial" onDismiss={noop} /> },
    'nothing left': { nothing: true, show: <NotErasedNotice what="Capsule run-1 deleted" stores={[]} /> },
  },
  'OperationStatus.tsx': {
    'read out, not shown': { show: <OperationStatus busy name="AI-SBOM generation" /> },
    'dots on a busy button': { show: <Button disabled><BusyDots label="Exporting" /></Button> },
  },
  'PartNotice.tsx': {
    'no more to load': { show: <PartNotice shown="200 of 1,200 calls">are compared.</PartNotice> },
    'more to load': { show: <PartNotice shown="200 of 1,200 calls" more={{ load: noop, loading: false, error: null }}>are compared.</PartNotice> },
    loading: { show: <PartNotice shown="200 of 1,200 calls" more={{ load: noop, loading: true, error: null }}>are compared.</PartNotice> },
    failed: { show: <PartNotice shown="200 of 1,200 calls" more={{ load: noop, loading: false, error: 'Could not load the next page: HTTP 503' }}>are compared.</PartNotice> },
  },
  'PollFreshnessIndicator.tsx': each(POLL, (_phase, tracker) => ({
    show: <PollFreshnessIndicator subject="Alerts" tracker={tracker} intervalMs={POLL_MS} tickMs={0} />,
  })),
  'RunName.tsx': {
    plain: { show: <div className="gallery-row"><RunName run={mockRun()} /></div> },
    'a long name': {
      show: <div className="gallery-row"><RunName run={mockRun({ command: ['python', 'a_name_that_is_longer_than_the_column_it_stands_in_and_is_cut/run.py'] })} /></div>,
    },
    'no script, no start time': { show: <div className="gallery-row"><RunName run={mockRun({ command: [], created_at: null })} /></div> },
  },
  'SealCountNotice.tsx': {
    'one seal does not verify': { show: <SealCountNotice source={{ seal_invalid_count: 1 }} /> },
    'some do not, some not checked': { show: <SealCountNotice source={{ seal_invalid_count: 3, seal_unchecked_count: 12 }} /> },
    'not checked': { show: <SealCountNotice source={{ seal_unchecked_count: 1 }} /> },
    'nothing to say': { nothing: true, show: <SealCountNotice source={{}} /> },
  },
  'SealStatusNotice.tsx': {
    ...each<'invalid' | 'digest_mismatch' | 'not_covered', string>(
      { invalid: 'signature does not match', digest_mismatch: 'events.jsonl', not_covered: 'notes.txt' },
      (status, reason) => ({ show: <SealStatusNotice source={{ seal_status: status, seal_reason: reason }} /> }),
    ),
    'could not be checked': { show: <SealStatusNotice source={{ seal_status: 'invalid', seal_reason: 'seal_config_unusable' }} /> },
    'a status it does not know': { show: <SealStatusNotice source={{ seal_status: 'other' }} /> },
    'nothing to say': { nothing: true, show: <SealStatusNotice source={{}} /> },
  },
  'Skeleton.tsx': {
    block: { show: <Skeleton /> },
    rows: { show: <SkeletonRows rows={3} /> },
  },
  'Sparkline.tsx': {
    plain: { show: <Sparkline values={TREND} title="Runs per day" /> },
    'marks at lowest, highest, last': { show: <Sparkline values={TREND} title="Runs per day" markers /> },
    'line only': { show: <Sparkline values={TREND} title="Runs per day" fill={false} /> },
    'own colour': { show: <Sparkline values={TREND} title="Failures per day" stroke="var(--color-status-failure)" /> },
    'all values equal': { show: <Sparkline values={[5, 5, 5]} title="Runs per day" /> },
    'under the pointer': {
      stage: 60,
      act: (box) => {
        const svg = box.querySelector('svg');
        const at = svg?.getBoundingClientRect();
        if (at?.width) svg!.dispatchEvent(new MouseEvent('pointermove', { bubbles: true, clientX: at.left + at.width * 0.6 }));
      },
      show: <Sparkline values={TREND} title="Runs per day" width={240} height={48} interactive />,
    },
    'too few values': { show: <Sparkline values={[5]} /> },
  },
  'SuggestInput.tsx': {
    'closed: click into it': { show: <Suggest /> },
    'open, filtered': { stage: 130, act: type('0102'), show: <Suggest /> },
    'nothing matches': { stage: 60, act: type('zzz'), show: <Suggest /> },
  },
  'SuggestionsNotice.tsx': {
    failed: { show: <SuggestionsNotice what="the run ids" suggestions={{ values: [], error: 'HTTP 503', loading: false, retry: noop }} /> },
    retrying: { show: <SuggestionsNotice what="the run ids" suggestions={{ values: [], error: 'HTTP 503', loading: true, retry: noop }} /> },
    'another read failed': { show: <LoadFailedNotice what="the seal counts" effect="The figure is missing, not zero." error="HTTP 503" retrying={false} onRetry={noop} /> },
    'nothing failed': { nothing: true, show: <SuggestionsNotice what="the run ids" suggestions={{ values: NAMES, error: null, loading: false, retry: noop }} /> },
  },
  'TruncationNotice.tsx': {
    'more to load': { show: <TruncationNotice shown={50} total={1200} hasMore onLoadMore={noop} /> },
    'loading more': { show: <TruncationNotice shown={50} total={1200} hasMore loadingMore onLoadMore={noop} /> },
    'about how many': { show: <TruncationNotice shown={50} total={1200} approximate hasMore onLoadMore={noop} /> },
    'total not known': { show: <TruncationNotice shown={50} hasMore onLoadMore={noop} /> },
    'display limit reached': { show: <TruncationNotice shown={5000} total={12000} capped hasMore={false} hint="Narrow the filter to see the rest." /> },
    'all shown': { nothing: true, show: <TruncationNotice shown={50} total={50} hasMore={false} /> },
  },
  'TrustRadarGlyph.tsx': {
    'every check passed': { show: <TrustRadarGlyph axes={axes('ok', 'ok', 'ok', 'ok', 'ok')} /> },
    'passed, warning, failed, not verified': { show: <TrustRadarGlyph axes={axes('ok', 'warn', 'fail', 'ok', 'na')} /> },
    'no labels': { show: <TrustRadarGlyph axes={axes('ok', 'warn', 'fail', 'ok', 'na')} labels={false} size={96} /> },
    'too few axes': { show: <TrustRadarGlyph axes={axes('ok', 'na')} /> },
  },
  'UnusableCapsulesNotice.tsx': {
    one: { show: <UnusableCapsulesNotice block={{ total: 1, capsule_ids: ['run-1'] }} /> },
    'more than it names': { show: <UnusableCapsulesNotice block={{ total: 40, capsule_ids: ['run-1', 'run-2', 'run-3'] }} /> },
    none: { nothing: true, show: <UnusableCapsulesNotice block={undefined} /> },
  },
};
