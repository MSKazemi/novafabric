/**
 * Three read-only analyses of one run's lineage: the anomaly scan (`nova kg detect`),
 * the attack path (`nova kg attack-path`) and the blast radius (`nova kg blast-radius`).
 *
 * They read the lineage of a capsule, not the KG store, so the panel does not depend
 * on KuzuDB. The two path analyses need the `spkg` extra on the server; without it the
 * server says so and the panel shows the line that installs it.
 */
import { useCallback, useId, useRef, useState, type ReactNode } from 'react';
import { api, ServeApiError, type KgAttackPathAnswer, type KgBlastRadiusAnswer, type KgDetectAnswer } from '../../../../lib/api';
import { FEATURE_CAPABILITY } from '../../../../lib/featureGate';
import { novaCommand, orPlaceholder } from '../../../../lib/shell';
import ActionGateNote, { useActionAvailability } from '../../../ui/ActionGateNote';
import CopyButton from '../../../ui/CopyButton';
import { SuggestInput } from '../../../ui/SuggestInput';
import { Button, Input, SegmentedControl } from '../../../ui/primitives';
import type { Segment } from '../../../ui/primitives';
import StatusMark from '../../../ui/primitives/StatusMark';
import { inputClass } from './shared';
import PartNotice from '../../../ui/PartNotice';
import { useSpokenEnd } from '@/components/ui/useStartAnnouncement';

type Analysis = 'detect' | 'attack-path' | 'blast-radius';
type Direction = 'downstream' | 'upstream';

const ANALYSES: Segment<Analysis>[] = [
  { value: 'detect', label: 'Anomaly scan' },
  { value: 'attack-path', label: 'Attack path' },
  { value: 'blast-radius', label: 'Blast radius' },
];

// Captured lineage edges point from the dependent side to what it depends on
// (run → asset, artifact → run), so what an entity affects is *upstream* of it.
const DIRECTIONS: Segment<Direction>[] = [
  { value: 'upstream', label: 'What it affects' },
  { value: 'downstream', label: 'Where it comes from' },
];

const ABOUT: Record<Analysis, string> = {
  detect: 'Ranks the edges of the lineage that fit least with the rest. Each finding names an ATT&CK technique.',
  'attack-path': 'Looks for the shortest chain of lineage edges from one entity to another.',
  'blast-radius': 'Lists what an entity affects, or what it comes from.',
};

const MAX_FINDINGS = 50;
const DEFAULT_DEPTH = 6;
const ENTITY_HINT = 'kind:ref, for example run:my-run or model:gpt-4o';

/**
 * The line each analysis stands for: what the command form writes for the same values.
 * A value that is still empty is a visible gap such as `<run>`.
 */
export function detectCommand(run: string, top: number): string {
  return novaCommand('nova kg detect', {
    args: [orPlaceholder(run, 'run')],
    options: [['--top', String(top)]],
  });
}

export function attackPathCommand(run: string, from: string, to: string, depth: number): string {
  return novaCommand('nova kg attack-path', {
    args: [orPlaceholder(run, 'run')],
    options: [
      ['--from', orPlaceholder(from, 'from')],
      ['--to', orPlaceholder(to, 'to')],
      ['--max-depth', String(depth)],
    ],
  });
}

export function blastRadiusCommand(run: string, entity: string, upstream: boolean, depth: number): string {
  return novaCommand('nova kg blast-radius', {
    args: [orPlaceholder(run, 'run')],
    options: [['--entity', orPlaceholder(entity, 'entity')], upstream && '--upstream', ['--max-depth', String(depth)]],
  });
}

type Failure = { title: string; message: string; note?: string };

type Outcome =
  | { kind: 'detect'; run: string; answer: KgDetectAnswer }
  | { kind: 'attack-path'; answer: KgAttackPathAnswer }
  | { kind: 'blast-radius'; answer: KgBlastRadiusAnswer }
  | { kind: 'failed'; failure: Failure };

const TITLE_BY_STATUS: Record<number, string> = {
  401: 'This token may not run this analysis.',
  403: 'This token may not run this analysis.',
  404: 'The server did not find this run.',
  422: 'The server refused a value.',
};

function failureOf(error: unknown): Failure {
  const message = error instanceof Error ? error.message : String(error);
  const status = error instanceof ServeApiError ? error.status : 0;
  return { title: TITLE_BY_STATUS[status] ?? 'The analysis failed on the server.', message };
}

const counted = (count: number, one: string, many: string): string => `${count} ${count === 1 ? one : many}`;
/** An analysis in one sentence, for the announcer; a failure is the alert's to say. */
function outcomeSpoken(outcome: Outcome): string | null {
  if (outcome.kind === 'failed') return null;
  if (outcome.kind === 'detect') {
    const n = outcome.answer.findings?.length ?? 0;
    return `Lineage scan: ${n === 0 ? 'no unusual edge' : counted(n, 'unusual edge', 'unusual edges')} found.`;
  }
  if (outcome.kind === 'attack-path') {
    return `Path search: ${outcome.answer.path_found ? 'a path exists' : 'no path found'}.`;
  }
  const n = outcome.answer.entities?.length ?? 0;
  const more = outcome.answer.truncated ? ', and there is more beyond the depth' : '';
  return `Lineage trace: ${counted(n, 'entity', 'entities')}${more}.`;
}

const wholeNumber = (text: string): number | null => (/^\d+$/.test(text.trim()) ? Number(text.trim()) : null);

const CELL = 'px-3 py-1.5 text-xs align-top';

function ResultTable({ label, columns, rows }: { label: string; columns: string[]; rows: ReactNode[][] }) {
  return (
    <div
      role="region"
      aria-label={label}
      tabIndex={0}
      className="overflow-x-auto rounded-lg border border-[var(--color-border)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--color-accent)]"
    >
      <table aria-label={label} className="w-full text-left border-collapse">
        <thead>
          <tr className="border-b border-[var(--color-border-strong)] text-[var(--color-text-muted)]">
            {columns.map((column) => (
              <th key={column} scope="col" className={`${CELL} font-medium whitespace-nowrap`}>{column}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, index) => (
            <tr key={index} className="border-b border-[var(--color-border)] last:border-b-0">
              {row.map((cell, at) => (
                <td key={at} className={`${CELL} text-[var(--color-text)] break-words ${at === row.length - 1 ? '' : 'font-mono'}`}>
                  {cell}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Sentence({ children }: { children: ReactNode }) {
  return <p className="text-sm text-[var(--color-text)]">{children}</p>;
}

function Note({ children }: { children: ReactNode }) {
  return (
    <p className="flex items-start gap-2 text-xs text-[var(--color-text-muted)]">
      <StatusMark tone="pending" size={12} className="mt-0.5" />
      <span>{children}</span>
    </p>
  );
}

function Answer({ outcome }: { outcome: Outcome }) {
  if (outcome.kind === 'failed') {
    const { title, message, note } = outcome.failure;
    return (
      <div
        role="alert"
        className="rounded-lg border border-[color-mix(in_oklab,var(--color-status-failure)_30%,transparent)] p-3 space-y-1"
      >
        <p className="flex items-center gap-2 text-sm font-medium text-[var(--color-text)]">
          <StatusMark tone="failure" size={12} />
          {title}
        </p>
        {message && <p className="text-xs font-mono text-[var(--color-text-muted)] break-words">{message}</p>}
        {note && <p className="text-xs text-[var(--color-text)]">{note}</p>}
      </div>
    );
  }

  if (outcome.kind === 'detect') {
    const findings = outcome.answer.findings ?? [];
    if (findings.length === 0) {
      return <Sentence>This run has no lineage edges, so there is nothing to scan.</Sentence>;
    }
    return (
      <>
        <Sentence>{counted(findings.length, 'unusual edge', 'unusual edges')}, the most unusual first.</Sentence>
        <ResultTable
          label={`Unusual edges of ${outcome.run}`}
          columns={['Edge', 'Score', 'ATT&CK technique', 'Why']}
          rows={findings.map((f) => [
            f.subject_ref.replace(/^spkg:edge:/, ''),
            f.score.toFixed(3),
            f.explanation?.attack_technique_id ?? '',
            f.explanation?.rationale ?? '',
          ])}
        />
      </>
    );
  }

  if (outcome.kind === 'attack-path') {
    const a = outcome.answer;
    const unknown = a.unknown_entities ?? [];
    return (
      <>
        <Sentence>
          {a.path_found && a.hops !== null && a.hops !== undefined
            ? `A path exists: ${counted(a.hops, 'hop', 'hops')} from ${a.from_entity} to ${a.to_entity}.`
            : `No path from ${a.from_entity} to ${a.to_entity} within ${a.max_depth} hops.`}
        </Sentence>
        {unknown.length > 0 && (
          <Note>Not in this run's lineage: {unknown.join(', ')}. That alone explains why there is no path.</Note>
        )}
      </>
    );
  }

  const a = outcome.answer;
  const upstream = a.direction === 'upstream';
  const entities = a.entities ?? [];
  if (a.entity_known === false) {
    return <Sentence>{a.entity} is not in this run's lineage.</Sentence>;
  }
  return (
    <>
      <Sentence>
        {a.entity} {upstream ? 'affects' : 'comes from'} {counted(entities.length, 'entity', 'entities')}.
      </Sentence>
      {a.truncated && <PartNotice testId="lineage-analysis-part" shown={`The search stopped at depth ${a.max_depth}.`}>There may be more beyond it.</PartNotice>}
      {entities.length > 0 && (
        <ResultTable
          label={`Entities that ${a.entity} ${upstream ? 'affects' : 'comes from'}`}
          columns={['Kind', 'Name']}
          rows={entities.map((e) => [e.kind, e.ref])}
        />
      )}
    </>
  );
}

function Labelled({ label, hint, children }: { label: string; hint?: string; children: (id: string, hintId?: string) => ReactNode }) {
  const id = useId();
  const hintId = hint ? `${id}-hint` : undefined;
  return (
    <div className="space-y-1 min-w-0">
      <label htmlFor={id} className="block text-xs font-medium text-[var(--color-text-muted)]">{label}</label>
      {children(id, hintId)}
      {hint && <p id={hintId} className="text-2xs text-[var(--color-text-faint)]">{hint}</p>}
    </div>
  );
}

export default function LineageAnalysisPanel({ runIds }: { runIds: string[] }) {
  const [analysis, setAnalysis] = useState<Analysis>('detect');
  const [run, setRun] = useState('');
  const [top, setTop] = useState('5');
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');
  const [entity, setEntity] = useState('');
  const [direction, setDirection] = useState<Direction>('upstream');
  const [depth, setDepth] = useState(String(DEFAULT_DEPTH));
  const [running, setRunning] = useState<string | null>(null);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  // The number of the request the form still waits for. Choosing another analysis or
  // another run moves it on, so the answer of the older request is dropped when it
  // arrives: it would be shown as the result of what the form says now.
  const awaited = useRef(0);

  const gates = {
    detect: useActionAvailability(FEATURE_CAPABILITY.kgDetect),
    'attack-path': useActionAvailability(FEATURE_CAPABILITY.kgAttackPath),
    'blast-radius': useActionAvailability(FEATURE_CAPABILITY.kgBlastRadius),
  };
  const gate = gates[analysis];

  const runName = run.trim();
  const topN = wholeNumber(top);
  const depthN = wholeNumber(depth);
  const topOk = topN !== null && topN >= 1 && topN <= MAX_FINDINGS;
  const depthOk = depthN !== null && depthN >= 1;

  const ready =
    runName !== '' &&
    (analysis === 'detect'
      ? topOk
      : analysis === 'attack-path'
        ? from.trim() !== '' && to.trim() !== '' && depthOk
        : entity.trim() !== '' && depthOk);

  const command =
    analysis === 'detect'
      ? detectCommand(runName, topN ?? 5)
      : analysis === 'attack-path'
        ? attackPathCommand(runName, from.trim(), to.trim(), depthN ?? DEFAULT_DEPTH)
        : blastRadiusCommand(runName, entity.trim(), direction === 'upstream', depthN ?? DEFAULT_DEPTH);

  /** The form no longer asks what a request in flight was sent for. */
  const moveOn = useCallback(() => {
    awaited.current += 1;
    setRunning(null);
  }, []);

  const choose = useCallback((next: Analysis) => {
    moveOn();
    setAnalysis(next);
    setOutcome(null);
  }, [moveOn]);

  const changeRun = useCallback((next: string) => {
    if (next.trim() !== run.trim()) moveOn();
    setRun(next);
  }, [moveOn, run]);

  const start = useCallback(async () => {
    if (!ready || !gate.enabled || running) return;
    const mine = (awaited.current += 1);
    const current = () => awaited.current === mine;
    setOutcome(null);
    try {
      if (analysis === 'detect') {
        setRunning(`Scanning the lineage of ${runName}…`);
        const answer = await api.kgDetect(runName, topN ?? 5);
        if (current()) setOutcome(answerOrFailure(answer, (a) => ({ kind: 'detect', run: runName, answer: a })));
      } else if (analysis === 'attack-path') {
        setRunning(`Looking for a path in the lineage of ${runName}…`);
        const answer = await api.kgAttackPath({
          capsule_path: runName, from_entity: from.trim(), to_entity: to.trim(), max_depth: depthN ?? DEFAULT_DEPTH,
        });
        if (current()) setOutcome(answerOrFailure(answer, (a) => ({ kind: 'attack-path', answer: a })));
      } else {
        setRunning(`Tracing the lineage of ${runName}…`);
        const answer = await api.kgBlastRadius({
          capsule_path: runName, entity: entity.trim(), upstream: direction === 'upstream', max_depth: depthN ?? DEFAULT_DEPTH,
        });
        if (current()) setOutcome(answerOrFailure(answer, (a) => ({ kind: 'blast-radius', answer: a })));
      }
    } catch (error) {
      if (current()) setOutcome({ kind: 'failed', failure: failureOf(error) });
    } finally {
      if (current()) setRunning(null);
    }
  }, [analysis, depthN, direction, entity, from, gate.enabled, ready, runName, running, to, topN]);

  useSpokenEnd(running !== null, outcome ? outcomeSpoken(outcome) : null);

  const onEnter = ready && gate.enabled ? start : undefined;
  const action = analysis === 'detect' ? 'Scan' : analysis === 'attack-path' ? 'Find path' : 'Trace';

  return (
    <section
      aria-labelledby="kg-analysis-heading"
      className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3"
    >
      <div>
        <h3 id="kg-analysis-heading" className="text-xs font-semibold text-[var(--color-text)]">Analyse a run's lineage</h3>
        <p className="text-2xs text-[var(--color-text-faint)] mt-0.5">
          Read-only. Each analysis reads the lineage of one run; nothing is written.
        </p>
      </div>

      <SegmentedControl<Analysis>
        radio
        aria-label="Analysis"
        className="max-sm:flex-wrap"
        segments={ANALYSES}
        value={analysis}
        onChange={choose}
      />
      <p className="text-xs text-[var(--color-text-muted)]">{ABOUT[analysis]}</p>

      <div className="grid gap-3 sm:grid-cols-2">
        <Labelled label="Run">
          {(id) => (
            <SuggestInput
              id={id}
              value={run}
              onChange={changeRun}
              suggestions={runIds}
              placeholder="run id"
              className={`${inputClass} w-full`}
              onEnter={onEnter}
            />
          )}
        </Labelled>

        {analysis === 'detect' && (
          <Labelled label="Findings to show" hint={`1 to ${MAX_FINDINGS}`}>
            {(id, hintId) => (
              <Input id={id} aria-describedby={hintId} inputMode="numeric" value={top} invalid={!topOk}
                onChange={(e) => setTop(e.target.value)} className="font-mono" />
            )}
          </Labelled>
        )}

        {analysis === 'attack-path' && (
          <>
            <Labelled label="From" hint={ENTITY_HINT}>
              {(id, hintId) => (
                <Input id={id} aria-describedby={hintId} value={from} onChange={(e) => setFrom(e.target.value)}
                  placeholder="run:attacker" className="font-mono" />
              )}
            </Labelled>
            <Labelled label="To" hint={ENTITY_HINT}>
              {(id, hintId) => (
                <Input id={id} aria-describedby={hintId} value={to} onChange={(e) => setTo(e.target.value)}
                  placeholder="dataset:secrets" className="font-mono" />
              )}
            </Labelled>
          </>
        )}

        {analysis === 'blast-radius' && (
          <>
            <Labelled label="Entity" hint={ENTITY_HINT}>
              {(id, hintId) => (
                <Input id={id} aria-describedby={hintId} value={entity} onChange={(e) => setEntity(e.target.value)}
                  placeholder="model:gpt-4o" className="font-mono" />
              )}
            </Labelled>
            <div className="space-y-1">
              <p className="text-xs font-medium text-[var(--color-text-muted)]">Direction</p>
              <SegmentedControl<Direction>
                radio
                aria-label="Direction"
                className="max-sm:flex-wrap"
                segments={DIRECTIONS}
                value={direction}
                onChange={setDirection}
              />
            </div>
          </>
        )}

        {analysis !== 'detect' && (
          <Labelled label="Greatest depth" hint="How many edges away the search may go.">
            {(id, hintId) => (
              <Input id={id} aria-describedby={hintId} inputMode="numeric" value={depth} invalid={!depthOk}
                onChange={(e) => setDepth(e.target.value)} className="font-mono" />
            )}
          </Labelled>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-3">
        <Button variant="primary" size="sm" onClick={start} disabled={!ready || !gate.enabled} pending={running !== null}>
          {action}
        </Button>
        {running && <p role="status" className="text-xs text-[var(--color-text-muted)]">{running}</p>}
      </div>
      <ActionGateNote availability={gate} />

      <div className="flex flex-col sm:flex-row items-start gap-2 rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-3 py-2">
        <code data-testid="analysis-command" className="sm:flex-1 min-w-0 max-w-full text-xs font-mono text-[var(--color-text)] [overflow-wrap:anywhere]">
          {command}
        </code>
        <CopyButton text={command} label="Copy command" />
      </div>
      <p className="text-2xs text-[var(--color-text-faint)]">
        The same analysis in a terminal, on the machine that holds the run.
      </p>

      {outcome && (
        <div className="border-t border-[var(--color-border)] pt-3 space-y-2">
          <Answer outcome={outcome} />
        </div>
      )}
    </section>
  );
}

/** A 200 answer that says `ok: false` (a missing extra) is a failure with the server's own words. */
function answerOrFailure<T extends { ok: boolean; error?: string; note?: string }>(
  answer: T,
  done: (answer: T) => Outcome,
): Outcome {
  if (answer.ok) return done(answer);
  return {
    kind: 'failed',
    failure: { title: 'The server could not run this analysis.', message: answer.error ?? '', note: answer.note },
  };
}
