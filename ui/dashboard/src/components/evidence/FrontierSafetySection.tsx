// The frontier-safety section of "Records of a run" (nova safety control show / tripwire list /
// signal list). Experimental. Stored results only: nothing is computed or checked again, and a
// fired tripwire is reported, never drawn as a failure of the run.
import { useState, type ReactNode } from 'react';
import { FIELD_EDGE } from '../../lib/fieldClass';
import {
  FRAMEWORKS, SIGNAL_TYPES,
  type FrontierSafetyView, type Framework, type Records, type SignalKind,
} from '../../lib/frontierSafety';
import { novaCommand, pathWord, type CommandOption } from '../../lib/shell';
import EmptyState from '../ui/EmptyState';
import StatusMark from '../ui/primitives/StatusMark';
import { CommandLine, Mono, RecordTable, Short, malformed } from './recordParts';

// The line every `nova safety` command prints (frontier_safety/_common.py, IN_MISSION_BOUNDARY).
export const IN_MISSION_BOUNDARY = 'Record-only: NovaFabric records external frontier-safety decisions by reference; it never runs a control protocol, never computes a verdict, and never blocks or gates the workload (fail-open, ADR-0167).';

export const NOT_EVALUATED = 'Not evaluated: neither safe nor unsafe.';

type Command = 'control show' | 'tripwire list' | 'signal list';
interface Filter { action?: string; framework?: Framework | ''; type?: SignalKind | '' }

/** The command that prints the same records, with the filter the page applies. */
export function safetyCommand(command: Command, capsulePath: string | null | undefined, filter: Filter = {}): string {
  const capsule: CommandOption = ['--capsule', pathWord(capsulePath)];
  switch (command) {
    case 'control show':
      return novaCommand('nova safety control show', { options: [capsule, !!filter.action && ['--action', filter.action]] });
    case 'tripwire list':
      return novaCommand('nova safety tripwire list', { options: [capsule, !!filter.framework && ['--framework', filter.framework]] });
    case 'signal list':
      return novaCommand('nova safety signal list', { options: [capsule, !!filter.type && ['--type', filter.type]] });
  }
}

const count = (n: number) => n.toLocaleString('en-US');
const plural = (n: number, one: string, many = `${one}s`) => `${count(n)} ${n === 1 ? one : many}`;
const ref = (value: string | null) => (value === null ? 'none' : <span className="font-mono"><Short value={value} /></span>);
const word = (value: string) => <Mono>{value}</Mono>;

const SIGNAL_NAMES: Record<SignalKind, string> = {
  deception: 'Deception signals',
  sandbagging: 'Sandbagging records',
  autonomy: 'Autonomy attempts',
  elicitation: 'Elicitation records',
};

const FILTER_FIELD = `${FIELD_EDGE} max-w-full px-2 py-1 text-xs rounded bg-[var(--color-bg)] text-[var(--color-text)]`;
const FILTER_LABEL = 'flex flex-col gap-1 text-[10px] text-[var(--color-text-faint)]';

type Ok = Extract<FrontierSafetyView, { kind: 'ok' }>;

function Control({ list, path }: { list: Ok['control']; path: string | null }) {
  const [typed, setTyped] = useState('');
  const action = typed.trim();
  const rows = action ? list.rows.filter((d) => d.actionExact === action) : list.rows;
  return (
    <div className="space-y-2">
      <p className="sr-only" role="status">{action ? `${rows.length} of ${list.rows.length} decisions shown` : ''}</p>
      <RecordTable
        named
        filter={list.rows.length > 0 && (
          <label className={FILTER_LABEL}>
            Only the governed action with this digest
            <input
              name="safety-action-filter"
              value={typed}
              onChange={(e) => setTyped(e.target.value)}
              placeholder="sha256:…"
              autoComplete="off"
              className={`${FILTER_FIELD} w-full sm:w-[34rem] font-mono`}
            />
          </label>
        )}
        title="Control-protocol decisions"
        columns={['Protocol', 'Decision', 'Governed action', 'Monitor', 'Verdict reference', 'C4 guardrail reference']}
        rows={rows.map((d) => [word(d.protocol), d.decision, ref(d.action), ref(d.monitor), ref(d.verdictRef), ref(d.guardrailRef)])}
        total={action ? rows.length : list.total}
        defects={list.defects}
        empty={action
          ? `Decisions on this action: 0 of ${count(list.rows.length)}.`
          : list.total ? 'No entry can be shown.' : 'No control-protocol decisions recorded (not evaluated: neither safe nor unsafe).'}
        command={<CommandLine testId="safety-command-control" text={safetyCommand('control show', path, { action })} />}
      />
    </div>
  );
}

function Tripwires({ list, path }: { list: Ok['tripwire']; path: string | null }) {
  const [framework, setFramework] = useState<Framework | ''>('');
  const rows = framework ? list.rows.filter((t) => t.framework === framework) : list.rows;
  return (
    <div className="space-y-2">
      <p className="sr-only" role="status">{framework ? `${rows.length} of ${list.rows.length} tripwires shown` : ''}</p>
      <RecordTable
        named
        filter={list.rows.length > 0 && (
          <label className={FILTER_LABEL}>
            Framework
            <select
              name="safety-framework-filter"
              value={framework}
              onChange={(e) => setFramework(e.target.value as Framework | '')}
              className={`${FILTER_FIELD} w-56`}
            >
              <option value="">All frameworks</option>
              {FRAMEWORKS.map((f) => <option key={f} value={f}>{f}</option>)}
            </select>
          </label>
        )}
        title="Fired tripwires"
        columns={['Indicator', 'Framework', 'Commitment', 'Triggered by', 'Verdict reference']}
        rows={rows.map((t) => [word(t.indicator), t.framework, ref(t.commitment), ref(t.triggeredBy), ref(t.verdictRef)])}
        total={framework ? rows.length : list.total}
        defects={list.defects}
        empty={framework
          ? `Fired tripwires for this framework: 0 of ${count(list.rows.length)}.`
          : list.total ? 'No entry can be shown.' : 'No tripwire triggers recorded.'}
        command={<CommandLine testId="safety-command-tripwire" text={safetyCommand('tripwire list', path, { framework })} />}
      />
    </div>
  );
}

function signalTable<T>(kind: SignalKind, list: Records<T>, columns: string[], row: (r: T) => ReactNode[]) {
  return (
    <RecordTable
      named
      title={SIGNAL_NAMES[kind]}
      columns={columns}
      rows={list.rows.map(row)}
      total={list.total}
      defects={list.defects}
      empty={list.total ? 'No entry can be shown.' : `No ${SIGNAL_NAMES[kind].toLowerCase()} recorded.`}
    />
  );
}

function Signals({ view, path }: { view: Ok; path: string | null }) {
  const [type, setType] = useState<SignalKind | ''>('');
  const tables: Record<SignalKind, ReactNode> = {
    deception: signalTable('deception', view.deception, ['Signal type', 'Detector', 'Evidence', 'Verdict reference'],
      (r) => [word(r.signalType), ref(r.detector), ref(r.evidence), ref(r.verdictRef)]),
    sandbagging: signalTable('sandbagging', view.sandbagging, ['Regime', 'Observed vs declared', 'Declared ceiling', 'Source', 'Verdict reference'],
      (r) => [word(r.regime), r.comparison, ref(r.ceiling), r.source ?? 'none', ref(r.verdictRef)]),
    autonomy: (
      <div className="space-y-1.5">
        {signalTable('autonomy', view.autonomy, ['Attempt type', 'Outcome (reported)', 'Count', 'Report', 'Verdict reference'],
          (r) => [word(r.attemptType), r.outcome, count(r.count), ref(r.report), ref(r.verdictRef)])}
        {view.autonomy.rows.length > 0 && (
          <p className="text-[11px] text-[var(--color-text-muted)]">
            Reported attempts in total: {count(view.attempts)} (a count from external reports, not a risk score).
            {view.autonomy.total > view.autonomy.rows.length && ' Entries that are not shown are not counted.'}
          </p>
        )}
      </div>
    ),
    elicitation: signalTable('elicitation', view.elicitation, ['Effort (reported)', 'Elicitation report', 'No ceiling computed'],
      (r) => [word(r.effort), ref(r.report), 'true']),
  };
  const total = SIGNAL_TYPES.reduce((n, k) => n + view[k].total, 0);
  const kinds = type ? [type] : SIGNAL_TYPES;
  return (
    <div className="space-y-3">
      {total === 0 ? (
        <RecordTable
          title="Alignment-risk signals" columns={[]} rows={[]} total={0} defects={[]}
          empty="No alignment-risk signals recorded (not evaluated: neither safe nor unsafe)."
        />
      ) : (
        <>
          <h3 className="text-xs font-semibold text-[var(--color-text)]">Alignment-risk signals ({count(total)})</h3>
          <label className={FILTER_LABEL}>
            Signal type
            <select
              name="safety-signal-filter"
              value={type}
              onChange={(e) => setType(e.target.value as SignalKind | '')}
              className={`${FILTER_FIELD} w-56`}
            >
              <option value="">All signal types</option>
              {SIGNAL_TYPES.map((k) => <option key={k} value={k}>{SIGNAL_NAMES[k]}</option>)}
            </select>
          </label>
          {kinds.map((k) => <div key={k}>{tables[k]}</div>)}
        </>
      )}
      <CommandLine testId="safety-command-signal" text={safetyCommand('signal list', path, { type })} />
    </div>
  );
}

/** What the record holds, in one line. A count, never a judgement. */
function summary(view: Ok): string {
  const signals = SIGNAL_TYPES.reduce((n, k) => n + view[k].total, 0);
  return `Recorded: ${plural(view.control.total, 'control-protocol decision')}, `
    + `${plural(view.tripwire.total, 'fired tripwire')}, ${plural(signals, 'alignment-risk record')}.`;
}

export default function FrontierSafetySection({ view, runId, path }: {
  view: FrontierSafetyView; runId: string; path: string | null;
}) {
  if (view.kind === 'malformed') return malformed('frontier-safety');
  if (view.kind === 'absent' || view.total === 0) {
    return (
      <div role="region" aria-label={`Frontier safety of run ${runId}`} className="space-y-2">
        <EmptyState
          message="This run recorded no control decision, tripwire or alignment-risk signal."
          hint={`${NOT_EVALUATED} ${IN_MISSION_BOUNDARY}`}
        />
        <CommandLine testId="safety-command-control" text={safetyCommand('control show', path)} />
        <CommandLine testId="safety-command-tripwire" text={safetyCommand('tripwire list', path)} />
        <CommandLine testId="safety-command-signal" text={safetyCommand('signal list', path)} />
      </div>
    );
  }
  return (
    <div role="region" aria-label={`Frontier safety of run ${runId}`} className="space-y-5">
      <div className="space-y-1">
        <p data-testid="safety-summary" className="flex items-start gap-2 text-sm font-medium text-[var(--color-text)]">
          <StatusMark tone="neutral" size={12} className="mt-1" />
          <span>{summary(view)}</span>
        </p>
        <p className="text-[11px] text-[var(--color-text-muted)] max-w-[80ch]">{IN_MISSION_BOUNDARY}</p>
      </div>
      <Control list={view.control} path={path} />
      <Tripwires list={view.tripwire} path={path} />
      <Signals view={view} path={path} />
    </div>
  );
}

export function frontierSafetyCount(view: FrontierSafetyView): number | 'unreadable' {
  if (view.kind === 'malformed') return 'unreadable';
  return view.kind === 'ok' ? view.total : 0;
}
