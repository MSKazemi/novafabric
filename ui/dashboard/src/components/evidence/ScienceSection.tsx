// The science section of "Records of a run" (nova science lab show / instrument show).
// Experimental. Stored values only: no digest is computed again, no instrument reference is
// matched and no time is compared.
import type { Held } from '../../lib/embodied';
import type { Records } from '../../lib/frontierSafety';
import type { Experiment, Instrument, ScienceView } from '../../lib/science';
import { novaCommand, pathWord, type CommandOption } from '../../lib/shell';
import EmptyState from '../ui/EmptyState';
import { CommandLine, Faint, Heading, Mono, RecordTable, Summary, Unfit, digest, malformed, note, plural } from './recordParts';

// What the `nova science` commands print, word for word.
export const LAB_BOUNDARY = 'NovaFabric records, verifies and exports the provenance of agentic science; it never runs experiments, re-executes computations, or adjudicates scientific validity. Evidence supports reproducibility; it does not guarantee it. It never dispatches to, schedules or controls a lab or instrument, and never reads instrument telemetry — only declared digests and references.';
export const NO_EXPERIMENT = 'No lab_experiment in this capsule.';
export const NO_INSTRUMENTS = 'No instrument_provenance in this capsule.';

type Command = 'lab show' | 'instrument show' | 'lab verify' | 'receipt verify';

/** The command that prints or checks the same records. None of these writes. */
export function scienceCommand(command: Command, capsulePath: string | null | undefined): string {
  const options: CommandOption[] = [['--capsule', pathWord(capsulePath)]];
  switch (command) {
    case 'lab show':
      return novaCommand('nova science lab show', { options });
    case 'instrument show':
      return novaCommand('nova science instrument show', { options });
    case 'lab verify':
      return novaCommand('nova science lab verify', { options });
    case 'receipt verify':
      return novaCommand('nova science receipt verify', { options });
  }
}

const command = (name: Command, path: string | null) => (
  <CommandLine testId={`science-command-${name.replace(' ', '-')}`} text={scienceCommand(name, path)} />
);

function LabExperiment({ experiment: e, path }: { experiment: Held<Experiment>; path: string | null }) {
  const title = 'Lab experiment';
  if (e === 'unfit') return <Unfit title={title} what="lab experiment">{command('lab show', path)}</Unfit>;
  return (
    <RecordTable
      title={title}
      columns={['Field', 'Recorded value']}
      rows={e === null ? [] : [
        ['Lab kind', e.kind],
        ['Simulation or real', e.simToReal],
        ['Run ID of the lab', <Mono key="r">{e.labRun}</Mono>],
        ['Protocol', digest(e.protocol, '')],
        ['Outcome', digest(e.outcome, '')],
        ['Started at', e.startedAt ?? '(not declared)'],
        ['Lineage node', digest(e.node, '(none)')],
        ['Instrument references', String(e.instrumentRefs)],
        ['Experiment digest', digest(e.digest, '')],
      ]}
      total={e === null ? 0 : 1}
      defects={[]}
      empty={NO_EXPERIMENT}
      command={command('lab show', path)}
    />
  );
}

function Instruments({ list, path }: { list: Held<Records<Instrument>>; path: string | null }) {
  const title = 'Instruments';
  if (list === 'unfit') return <Unfit title={title} what="list of instruments">{command('instrument show', path)}</Unfit>;
  return (
    <RecordTable
      named
      title={title}
      columns={['Instrument', 'Firmware', 'Calibration record', 'Calibrated at', 'Manufacturer', 'Record digest']}
      rows={(list?.rows ?? []).map((r) => [
        <span key="i"><Mono>{r.id}</Mono><Faint>{r.type}</Faint></span>,
        digest(r.firmware, ''), digest(r.calibration, ''), r.calibratedAt, r.manufacturer, digest(r.digest, ''),
      ])}
      total={list?.total ?? 0}
      defects={list?.defects ?? []}
      empty={list?.total ? 'No entry can be shown.' : NO_INSTRUMENTS}
      command={command('instrument show', path)}
    />
  );
}

type Ok = Extract<ScienceView, { kind: 'ok' }>;

/** What the record holds, in one line. A count, never a judgement. */
function summary({ experiment, instruments }: Ok): string {
  const unread = 'that cannot be read';
  const parts = [
    experiment !== null && (experiment === 'unfit' ? `a lab experiment ${unread}` : 'a lab experiment'),
    instruments === 'unfit' ? `a list of instruments ${unread}`
      : !!instruments?.total && plural(instruments.total, 'instrument record'),
  ].filter(Boolean);
  return `Recorded: ${parts.join(', ')}.`;
}

const NOTHING: Ok = { kind: 'ok', total: 0, experiment: null, instruments: null };

export default function ScienceSection({ view, runId, path }: {
  view: ScienceView; runId: string; path: string | null;
}) {
  if (view.kind === 'malformed') return malformed('science-provenance');
  const record = view.kind === 'ok' ? view : NOTHING;
  return (
    <div role="region" aria-label={`Science records of run ${runId}`} className="space-y-5">
      {record.total === 0 ? (
        <EmptyState message="This run recorded no lab experiment and no instrument." hint={LAB_BOUNDARY} />
      ) : (
        <Summary testId="science-summary" text={summary(record)} boundary={LAB_BOUNDARY} />
      )}
      <LabExperiment experiment={record.experiment} path={path} />
      <Instruments list={record.instruments} path={path} />
      <div className="space-y-1.5">
        <Heading>Checks that stay in the CLI</Heading>
        {note('This page checks nothing: it computes no digest again, matches no instrument reference to a record and compares no calibration time with the experiment. A reproducibility receipt is built and verified in the CLI and is not shown here. These commands check:')}
        {command('lab verify', path)}
        {command('receipt verify', path)}
      </div>
    </div>
  );
}

export function scienceCount(view: ScienceView): number | 'unreadable' {
  if (view.kind === 'malformed') return 'unreadable';
  return view.kind === 'ok' ? view.total : 0;
}
