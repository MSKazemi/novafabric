// The embodied section of "Records of a run" (nova embodied odd show / sim2real show / teleop list /
// timing show). Experimental. Stored values only: nothing is checked or compared again, and no
// ruling is drawn about what the system did.
import { useState } from 'react';
import {
  DIRECTIONS, type Direction, type EmbodiedView, type Held, type Odd, type Sim2Real,
  type Handoff, type Clock,
} from '../../lib/embodied';
import { FIELD_EDGE } from '../../lib/fieldClass';
import type { Records } from '../../lib/frontierSafety';
import { novaCommand, pathWord, type CommandOption } from '../../lib/shell';
import EmptyState from '../ui/EmptyState';
import { CommandLine, Heading, Mono, RecordTable, Summary, Unfit, count, digest, malformed, note, plural } from './recordParts';

// What the `nova embodied` commands print, word for word.
export const BOUNDARY = "NovaFabric records, verifies and exports evidence about an embodied agent's actions; it never controls, drives, flies or actuates anything, fuses sensors for control, plans a path, or decides whether an action was safe or in-ODD.";
export const NO_ODD = "No ODD record in this capsule — nothing was recorded, which is not a finding about the system's operating domain.";
export const NO_EXCURSIONS = "none recorded — not a finding that the system stayed inside its declared ODD";
export const VERDICT_NULL = "verdict: null — NovaFabric records declared bounds and observed excursions; the safety judgement is the operator's assurance case.";
export const NO_SIM2REAL = "No sim2real binding recorded in this capsule — which says nothing about where the policy came from.";
export const UNBOUND = "the policy's simulation origin is recorded but not pinned — recorded, not fatal";
export const NO_TELEOP = "No teleop handoff recorded in this capsule — which is not a finding that no human took over.";
export const TELEOP_NOTE = "Handoffs are recorded, not performed or evaluated; operator refs are pseudonymous.";
export const NO_TIMING = "No timing evidence recorded in this capsule — clock offsets and latencies are unrecorded.";
export const TIMING_NOTE = "Timing is declared/observed evidence; NovaFabric synchronized, steered or corrected no clock.";

type Command = 'odd show' | 'sim2real show' | 'teleop list' | 'timing show' | 'trajectory verify' | 'sim2real verify';

/** The command that prints the same record, with the filter the page applies. */
export function embodiedCommand(command: Command, capsulePath: string | null | undefined, direction: Direction | '' = ''): string {
  const capsule: CommandOption = ['--capsule', pathWord(capsulePath)];
  switch (command) {
    case 'odd show':
      return novaCommand('nova embodied odd show', { options: [capsule] });
    case 'sim2real show':
      return novaCommand('nova embodied sim2real show', { options: [capsule] });
    case 'teleop list':
      return novaCommand('nova embodied teleop list', { options: [capsule, !!direction && ['--direction', direction]] });
    case 'timing show':
      return novaCommand('nova embodied timing show', { options: [capsule] });
    case 'trajectory verify':
      return novaCommand('nova embodied trajectory verify', { options: [capsule] });
    case 'sim2real verify':
      return novaCommand('nova embodied sim2real verify', { options: [capsule] });
  }
}

const command = (name: Command, path: string | null) => (
  <CommandLine testId={`embodied-command-${name.replace(' ', '-')}`} text={embodiedCommand(name, path)} />
);

function OddRecord({ odd, path }: { odd: Held<Odd>; path: string | null }) {
  const title = 'Operational design domain (ODD)';
  if (odd === 'unfit') return <Unfit title={title} what="ODD record">{command('odd show', path)}</Unfit>;
  if (odd === null) {
    return (
      <div className="space-y-1.5">
        <Heading>{title}</Heading>
        {note(NO_ODD)}
        {command('odd show', path)}
      </div>
    );
  }
  const list = odd.excursions;
  return (
    <div className="space-y-1.5">
      <Heading>{title}</Heading>
      <p className="text-[11px] text-[var(--color-text-muted)]">
        Declared ODD (odd_ref): {digest(odd.ref, '')}
      </p>
      <RecordTable
        named
        title="Observed excursions"
        columns={['Time', 'Condition', 'Observed', 'In ODD']}
        rows={list.rows.map((e) => [<Mono key="t">[{e.index}] {e.ts}</Mono>, e.condition, e.observed, 'false'])}
        total={list.total}
        defects={list.defects}
        empty={list.total ? 'No entry can be shown.' : NO_EXCURSIONS}
      />
      {note(VERDICT_NULL)}
      {command('odd show', path)}
    </div>
  );
}

function Binding({ binding, path }: { binding: Held<Sim2Real>; path: string | null }) {
  const title = 'Sim-to-real binding';
  if (binding === 'unfit') return <Unfit title={title} what="sim-to-real binding">{command('sim2real show', path)}</Unfit>;
  return (
    <div className="space-y-1.5">
      <RecordTable
        title={title}
        columns={['Field', 'Recorded value']}
        rows={binding === null ? [] : [
          ['Simulated policy', digest(binding.policy, '(none recorded)')],
          ['Simulation environment', digest(binding.environment, '')],
          ['Domain randomization', digest(binding.randomization, '(none declared)')],
          ['Deployment run', <Mono key="d">{binding.deployment}</Mono>],
          ['Unbound', String(binding.unbound)],
        ]}
        total={binding === null ? 0 : 1}
        defects={[]}
        empty={NO_SIM2REAL}
      />
      {binding?.unbound && note(UNBOUND)}
      {command('sim2real show', path)}
    </div>
  );
}

function Teleop({ list, path }: { list: Held<Records<Handoff>>; path: string | null }) {
  const [direction, setDirection] = useState<Direction | ''>('');
  const title = 'Teleoperation handoffs';
  if (list === 'unfit') return <Unfit title={title} what="list of handoffs">{command('teleop list', path)}</Unfit>;
  const all = list?.rows ?? [];
  const rows = direction ? all.filter((h) => h.direction === direction) : all;
  return (
    <div className="space-y-1.5">
      <p role="status" className="text-[11px] text-[var(--color-text-muted)] empty:sr-only">
        {direction && list ? `teleop handoffs: ${count(list.total)} recorded, ${count(rows.length)} shown` : ''}
      </p>
      <RecordTable
        named
        title={title}
        filter={all.length > 0 && (
          <label className="flex flex-col gap-1 text-[10px] text-[var(--color-text-faint)]">
            Direction of the handoff
            <select
              name="embodied-direction-filter"
              value={direction}
              onChange={(e) => setDirection(e.target.value as Direction | '')}
              className={`${FIELD_EDGE} w-56 max-w-full px-2 py-1 text-xs rounded bg-[var(--color-bg)] text-[var(--color-text)]`}
            >
              <option value="">Both directions</option>
              {DIRECTIONS.map((d) => <option key={d} value={d}>{d}</option>)}
            </select>
          </label>
        )}
        columns={['Time', 'Direction', 'Operator', 'Trigger', 'Latency (ms)']}
        rows={rows.map((h) => [
          <Mono key="t">[{h.index}] {h.ts}</Mono>, h.direction, <span key="o" className="font-mono">{h.operator}</span>,
          h.trigger, String(h.latency),
        ])}
        total={direction ? rows.length : list?.total ?? 0}
        defects={list?.defects ?? []}
        empty={!list ? NO_TELEOP
          : direction && all.length ? `Handoffs in this direction: 0 of ${count(all.length)}.`
          : list.total ? 'No entry can be shown.' : 'The list of handoffs is empty.'}
      />
      {list && note(`${TELEOP_NOTE} The command also warns when two handoffs in a row run the same way; this page does not compare them.`)}
      <CommandLine testId="embodied-command-teleop-list" text={embodiedCommand('teleop list', path, direction)} />
    </div>
  );
}

function Timing({ list, path }: { list: Held<Records<Clock>>; path: string | null }) {
  const title = 'Clock domains';
  if (list === 'unfit') return <Unfit title={title} what="timing list">{command('timing show', path)}</Unfit>;
  return (
    <div className="space-y-1.5">
      <RecordTable
        named
        title={title}
        columns={['Clock domain', 'Source', 'Offset (ms)', 'Max observed latency (ms)']}
        rows={(list?.rows ?? []).map((t) => [
          <Mono key="d">{t.domain}</Mono>, t.source, t.offset === null ? 'unrecorded' : String(t.offset), String(t.latency),
        ])}
        total={list?.total ?? 0}
        defects={list?.defects ?? []}
        empty={!list ? NO_TIMING : list.total ? 'No entry can be shown.' : 'The list of clock domains is empty.'}
      />
      {list && note(`${TIMING_NOTE} The command also warns about a sensor clock domain that has no entry here; this page does not compare them.`)}
      {command('timing show', path)}
    </div>
  );
}

type Ok = Extract<EmbodiedView, { kind: 'ok' }>;

/** What the record holds, in one line. A count, never a judgement. */
function summary({ odd, sim2real, teleop, timing }: Ok): string {
  const unread = 'that cannot be read';
  const parts = [
    odd !== null && (odd === 'unfit' ? `an ODD record ${unread}` : `an ODD record with ${plural(odd.excursions.total, 'excursion')}`),
    sim2real !== null && (sim2real === 'unfit' ? `a sim-to-real binding ${unread}` : 'a sim-to-real binding'),
    teleop !== null && (teleop === 'unfit' ? `a list of handoffs ${unread}` : plural(teleop.total, 'teleoperation handoff')),
    timing !== null && (timing === 'unfit' ? `a timing list ${unread}` : `timing for ${plural(timing.total, 'clock domain')}`),
  ].filter(Boolean);
  return `Recorded: ${parts.join(', ')}.`;
}

const NOTHING: Ok = { kind: 'ok', total: 0, odd: null, sim2real: null, teleop: null, timing: null };

export default function EmbodiedSection({ view, runId, path }: {
  view: EmbodiedView; runId: string; path: string | null;
}) {
  if (view.kind === 'malformed') return malformed('embodied');
  const record = view.kind === 'ok' ? view : NOTHING;
  const { odd, sim2real, teleop, timing } = record;
  return (
    <div role="region" aria-label={`Embodied records of run ${runId}`} className="space-y-5">
      {odd === null && sim2real === null && teleop === null && timing === null ? (
        <EmptyState
          message="This run recorded no operating domain, sim-to-real binding, teleoperation handoff or clock timing."
          hint={BOUNDARY}
        />
      ) : (
        <Summary testId="embodied-summary" text={summary(record)} boundary={BOUNDARY} />
      )}
      <OddRecord odd={odd} path={path} />
      <Binding binding={sim2real} path={path} />
      <Teleop list={teleop} path={path} />
      <Timing list={timing} path={path} />
      <div className="space-y-1.5">
        <Heading>Checks that stay in the CLI</Heading>
        {note('This page checks nothing. These commands walk the recorded trajectory chain and check the sim-to-real binding:')}
        {command('trajectory verify', path)}
        {command('sim2real verify', path)}
      </div>
    </div>
  );
}

export function embodiedCount(view: EmbodiedView): number | 'unreadable' {
  if (view.kind === 'malformed') return 'unreadable';
  return view.kind === 'ok' ? view.total : 0;
}
