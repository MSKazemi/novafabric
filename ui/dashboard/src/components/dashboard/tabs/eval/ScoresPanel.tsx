/**
 * The scores of one run (`nova eval score list`). The run is `?run=`, the key the
 * other investigation views use. The values are what the run records: the console
 * checks none of them, and a card check counts only for the card it names.
 */
import { useCallback, useEffect, useMemo, useState, type FormEvent } from 'react';
import { Button } from '../../../ui/primitives';
import StatusMark from '../../../ui/primitives/StatusMark';
import DataTable, { type Column } from '../../../ui/DataTable';
import EmptyState from '../../../ui/EmptyState';
import PartNotice from '../../../ui/PartNotice';
import { SuggestInput } from '../../../ui/SuggestInput';
import SuggestionsNotice from '../../../ui/SuggestionsNotice';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import { useRunIdSuggestions } from '../../../../lib/useSuggestions';
import { useUrlState } from '../../../../lib/useUrlState';
import { parseRunParam } from '../../../../lib/investigationContext';
import { cellText } from '../../commands/resultShape';
import type { ResultState } from '../../commands/ResultView';
import { HEADING, INPUT, MUTED, ReadFailed, Reading, useRead } from './reads';

export interface ScoreRecord {
  score_id?: string;
  name?: string;
  value?: unknown;
  source?: string;
  evaluator_id?: string;
  eval_card_digest?: string;
  supersedes?: string;
  external_ref?: string;
  withdrawn?: boolean;
}

/** Card digest → whether its signature matched the public key the user gave. */
export type CardChecks = Readonly<Record<string, boolean>>;

/** The scores on screen and what the server said about that read. */
export interface ScoresRead {
  scores: ScoreRecord[];
  truncated: boolean;
  warnings: readonly string[];
}

export const NO_SCORES: ScoresRead = { scores: [], truncated: false, warnings: [] };

/** As `Score.imported` in the server: the source is then another tool's word. */
function sourceText(score: ScoreRecord): string {
  const imported = Boolean(score.external_ref) || (score.evaluator_id ?? '').startsWith('inspect-ai:');
  return imported ? `${score.source} (claimed by another tool)` : (score.source ?? '');
}

/** `short` stands under the criterion: the Record column is off a window narrower than the table. */
const NOTES = {
  withdrawal: { long: 'withdraws another score', short: 'withdrawal' },
  withdrawn: { long: 'withdrawn', short: 'withdrawn' },
  replaced: { long: 'corrected by a later score', short: 'replaced' },
  correction: { long: 'corrects an earlier score', short: 'correction' },
} as const;
type Note = (typeof NOTES)[keyof typeof NOTES];

/** What later records say about each score: a withdrawn or corrected one must not read as current. */
function recordNotes(scores: ScoreRecord[]): Map<ScoreRecord, Note> {
  const later = new Map<string, ScoreRecord>();
  for (const score of scores) if (score.supersedes) later.set(score.supersedes, score);
  const notes = new Map<ScoreRecord, Note>();
  for (const score of scores) {
    const by = score.score_id ? later.get(score.score_id) : undefined;
    if (score.withdrawn) notes.set(score, NOTES.withdrawal);
    else if (by?.withdrawn) notes.set(score, NOTES.withdrawn);
    else if (by) notes.set(score, NOTES.replaced);
    else if (score.supersedes) notes.set(score, NOTES.correction);
  }
  return notes;
}

const plural = (count: number, word: string) => `${count} ${word}${count === 1 ? '' : 's'}`;

function CardCheck({ digest, checks }: { digest: string; checks: CardChecks }) {
  const matched = checks[digest];
  return (
    <span className="flex items-center gap-1.5 truncate">
      <StatusMark tone={matched === undefined ? 'neutral' : matched ? 'success' : 'failure'} />
      {matched === undefined ? 'not checked' : matched ? 'matches your key' : 'no match'}
    </span>
  );
}

function Table({ scores, checks }: { scores: ScoreRecord[]; checks: CardChecks }) {
  const notes = useMemo(() => recordNotes(scores), [scores]);
  const text = (value: string, mono = true) => (
    <span className={mono ? 'truncate font-mono' : 'truncate'} title={value}>{value}</span>
  );
  // The first three columns fit a phone without scrolling the table sideways.
  const columns: Column<ScoreRecord>[] = [
    {
      key: 'name', header: 'Criterion', className: 'w-20 shrink-0 sm:w-auto sm:flex-1', sortValue: (s) => s.name ?? '',
      render: (s) => (
        <span className="flex min-w-0 flex-col">
          {text(s.name ?? '')}
          {notes.has(s) && <span className="text-2xs text-[var(--color-text-muted)]">{notes.get(s)!.short}</span>}
        </span>
      ),
    },
    { key: 'value', header: 'Value', className: 'w-14 shrink-0 sm:w-24', render: (s) => text(cellText(s.value)) },
    { key: 'check', header: 'Card signature', className: 'w-32 shrink-0 sm:w-44', render: (s) => <CardCheck digest={s.eval_card_digest ?? ''} checks={checks} /> },
    { key: 'source', header: 'Source', render: (s) => text(sourceText(s), false) },
    { key: 'evaluator', header: 'Evaluator', sortValue: (s) => s.evaluator_id ?? '', render: (s) => text(s.evaluator_id ?? '') },
    { key: 'card', header: 'Card', className: 'w-28', render: (s) => text(s.eval_card_digest ?? '') },
    { key: 'record', header: 'Record', render: (s) => text(notes.get(s)?.long ?? '', false) },
  ];
  return (
    <DataTable
      label="Scores of the run"
      columns={columns}
      rows={scores}
      rowKey={(s, index) => s.score_id ?? String(index)}
      minWidth={980}
      maxHeight={360}
    />
  );
}

function Body({ outcome, scores, checks, onRetry }: {
  outcome: ResultState;
  scores: ScoreRecord[];
  checks: CardChecks;
  onRetry: () => void;
}) {
  if (outcome === null || outcome.state === 'cancelled') return null;
  if (outcome.state === 'loading') return <Reading>Reading the scores…</Reading>;
  if (outcome.state !== 'done') return <ReadFailed what="the scores" outcome={outcome} onRetry={onRetry} />;
  const { truncated, warnings } = outcome.answer;
  const evaluators = new Set(scores.map((s) => s.evaluator_id)).size;
  return (
    <>
      {warnings.map((warning) => (
        <p key={warning} className="flex items-start gap-2 text-xs text-[var(--color-text)]">
          <StatusMark tone="pending" size={12} className="mt-0.5" />
          <span>{warning}</span>
        </p>
      ))}
      {truncated && (
        <PartNotice testId="scores-part" shown={scores.length ? 'The server cut this list.' : 'Partial:'}>
          {scores.length ? 'It is not complete.' : 'the server cut this list and sent no score.'} Run the command in a terminal for all of it.
        </PartNotice>
      )}
      {scores.length === 0 ? (
        // A cut list proves nothing about what it left out: no "no scores" then.
        !truncated && <EmptyState message="No scores on this run. Run a suite or add a score." />
      ) : (
        <>
          <p role="status" className={MUTED}>
            {plural(scores.length, 'score')} from {plural(evaluators, 'evaluator')}. These are the values the run records;
            the console does not check them.
          </p>
          <Table scores={scores} checks={checks} />
        </>
      )}
    </>
  );
}

export default function ScoresPanel({ checks, onRead }: {
  checks: CardChecks;
  /** The scores on screen, for the trust summary; empty while there are none. */
  onRead: (read: ScoresRead) => void;
}) {
  const [param, setParam] = useUrlState('run', '', { push: true });
  const [typed, setTyped] = useState(param);
  // Back, Forward and links change the address: the field follows it.
  useEffect(() => setTyped(param), [param]);
  const runs = useRunIdSuggestions(200);
  const run = parseRunParam(param);
  const runId = run.state === 'valid' ? run.runId : '';
  const { outcome, run: read, reset } = useRead();

  const load = useCallback(() => read('eval-score-list', { run_id: runId }), [read, runId]);
  useEffect(() => {
    if (runId) load();
    else reset();
  }, [runId, load, reset]);

  const shown = useMemo<ScoresRead>(() => {
    if (outcome?.state !== 'done' || !Array.isArray(outcome.answer.result)) return NO_SCORES;
    const { result, truncated, warnings } = outcome.answer;
    return { scores: result as ScoreRecord[], truncated, warnings };
  }, [outcome]);
  useEffect(() => onRead(shown), [shown, onRead]);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const next = typed.trim();
    if (next === param && runId) load();
    else setParam(next);
  };

  return (
    <section aria-label="Scores" className="space-y-3">
      <form onSubmit={submit} className="flex flex-wrap items-end gap-2">
        <div className="flex min-w-0 grow basis-64 flex-col gap-1 sm:max-w-md">
          <label htmlFor="eval-run" className="text-2xs text-[var(--color-text-muted)]">Run</label>
          <SuggestInput
            id="eval-run"
            value={typed}
            onChange={setTyped}
            suggestions={runs.values}
            placeholder="Pick a run or type its id"
            className={`${FIELD_EDGE} ${INPUT} w-full`}
          />
        </div>
        <Button type="submit" variant="primary" disabled={!typed.trim()}>Show scores</Button>
      </form>
      <SuggestionsNotice what="run ids" suggestions={runs} />

      <h3 className={HEADING}>Scores</h3>
      {run.state === 'none' && <p className={MUTED}>Pick a run to see its scores.</p>}
      {run.state === 'malformed' && (
        <p role="alert" className={MUTED}>The address names something that is not a run id ({run.reason}). Nothing was read.</p>
      )}
      <Body outcome={outcome} scores={shown.scores} checks={checks} onRetry={load} />
    </section>
  );
}
