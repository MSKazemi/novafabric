/**
 * The result of a read command that ran on the server, below its form.
 *
 * One view for every operation: a table for a list of records, fields for one
 * record, a pass or fail line with its reasons for a verdict, and the raw JSON.
 * Every way a run can end has its own words, and the heading takes the focus when
 * a run ends, so a keyboard or screen-reader user lands on the result.
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import { Button, SegmentedControl } from '../../ui/primitives';
import type { Segment } from '../../ui/primitives';
import StatusMark from '../../ui/primitives/StatusMark';
import { FAILURE_TEXT, type ReadOutcome } from './consoleRead';
import { cellText, resultShape, resultSummary, type ResultShape } from './resultShape';

export type ResultState = ReadOutcome | { state: 'loading' } | null;

type Mode = 'shaped' | 'json';

const SHAPED_LABEL: Partial<Record<ResultShape['kind'], string>> = {
  table: 'Table',
  list: 'List',
  record: 'Fields',
  verdict: 'Verdict',
};

const CELL = 'px-3 py-1.5 text-xs align-top';

function Fields({ entries }: { entries: [string, unknown][] }) {
  if (entries.length === 0) return null;
  return (
    <dl className="grid grid-cols-[minmax(8rem,auto)_1fr] max-sm:grid-cols-1 gap-x-4 gap-y-1 text-xs">
      {entries.map(([key, value]) => (
        <div key={key} className="contents">
          <dt className="font-mono text-[var(--color-text-muted)]">{key}</dt>
          <dd className="font-mono text-[var(--color-text)] break-words max-sm:mb-2">{cellText(value)}</dd>
        </div>
      ))}
    </dl>
  );
}

function Shaped({ shape, command }: { shape: ResultShape; command: string }) {
  if (shape.kind === 'table') {
    return (
      // The region scrolls sideways on its own, so it must be reachable by keyboard.
      <div
        role="region"
        aria-label={`Result table of ${command}`}
        tabIndex={0}
        className="overflow-x-auto rounded-lg border border-[var(--color-border)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--color-accent)]"
      >
        <table aria-label={`Result of ${command}`} className="w-full text-left border-collapse">
          <thead>
            <tr className="border-b border-[var(--color-border-strong)] text-[var(--color-text-muted)]">
              {shape.columns.map((column) => (
                <th key={column} scope="col" className={`${CELL} font-mono font-medium whitespace-nowrap`}>
                  {column}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {shape.rows.map((row, index) => (
              <tr key={index} className="border-b border-[var(--color-border)] last:border-b-0">
                {shape.columns.map((column) => (
                  <td key={column} className={`${CELL} font-mono text-[var(--color-text)] break-words`}>
                    {cellText(row[column])}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }
  if (shape.kind === 'list') {
    return (
      <ul className="space-y-1 text-xs font-mono text-[var(--color-text)]">
        {shape.items.map((item, index) => (
          <li key={index}>{cellText(item)}</li>
        ))}
      </ul>
    );
  }
  if (shape.kind === 'record') return <Fields entries={shape.entries} />;
  if (shape.kind === 'verdict') {
    return (
      <div className="space-y-3">
        <div data-testid="result-verdict" className="rounded-lg border border-[var(--color-border)] p-3 space-y-2">
          <p className="flex items-center gap-2 text-sm font-semibold text-[var(--color-text)]">
            <StatusMark tone={shape.passed ? 'success' : 'failure'} size={12} />
            {shape.passed ? 'Passed' : 'Failed'}
          </p>
          {shape.reasons.length > 0 && (
            <ul className="list-disc pl-5 space-y-1 text-xs text-[var(--color-text)]">
              {shape.reasons.map((reason, index) => (
                <li key={index}>{reason}</li>
              ))}
            </ul>
          )}
        </div>
        <Fields entries={shape.entries} />
      </div>
    );
  }
  return null;
}

export default function ResultView({
  outcome,
  command,
  onCancel,
}: {
  outcome: ResultState;
  command: string;
  onCancel: () => void;
}) {
  const [mode, setMode] = useState<Mode>('shaped');
  const heading = useRef<HTMLHeadingElement>(null);
  const ended = outcome !== null && outcome.state !== 'loading';

  // A run has ended: the result is where the user reads next.
  useEffect(() => {
    if (ended) heading.current?.focus();
  }, [ended, outcome]);

  const shape = useMemo(
    () => (outcome?.state === 'done' ? resultShape(outcome.answer.result) : null),
    [outcome],
  );

  if (outcome === null) return null;

  const frame = 'border-t border-[var(--color-border)] pt-4 space-y-3';

  if (outcome.state === 'loading') {
    return (
      <section aria-label="Result" className={frame}>
        <div className="flex flex-wrap items-center gap-3">
          <p role="status" className="text-sm text-[var(--color-text-muted)]">
            Running {command} on the server…
          </p>
          <Button size="sm" variant="secondary" onClick={onCancel}>
            Cancel
          </Button>
        </div>
      </section>
    );
  }

  const title = (
    <h3
      ref={heading}
      tabIndex={-1}
      className="text-sm font-semibold text-[var(--color-text)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--color-accent)] rounded-sm"
    >
      Result
    </h3>
  );

  if (outcome.state === 'cancelled') {
    return (
      <section aria-label="Result" className={frame}>
        {title}
        <p className="text-sm text-[var(--color-text-muted)]">Cancelled. Nothing is shown.</p>
      </section>
    );
  }

  if (outcome.state !== 'done') {
    const text = FAILURE_TEXT[outcome.state];
    return (
      <section aria-label="Result" className={frame}>
        {title}
        <div
          role="alert"
          className="rounded-lg border border-[color-mix(in_oklab,var(--color-status-failure)_30%,transparent)] p-3 space-y-1"
        >
          <p className="flex items-center gap-2 text-sm font-medium text-[var(--color-text)]">
            <StatusMark tone="failure" size={12} />
            {text.title}
          </p>
          {outcome.message && (
            <p className="text-xs font-mono text-[var(--color-text-muted)] break-words">{outcome.message}</p>
          )}
          <p className="text-xs text-[var(--color-text)]">{text.next}</p>
        </div>
      </section>
    );
  }

  const { answer, seconds } = outcome;
  const known = shape ?? { kind: 'json' as const };
  const summary = resultSummary(known);
  const shapedLabel = SHAPED_LABEL[known.kind];
  const segments: Segment<Mode>[] = shapedLabel
    ? [
        { value: 'shaped', label: shapedLabel },
        { value: 'json', label: 'JSON' },
      ]
    : [];
  const showJson = known.kind === 'json' || (mode === 'json' && known.kind !== 'empty');

  return (
    <section aria-label="Result" className={frame}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          {title}
          <p className="text-xs text-[var(--color-text-muted)]">
            {summary ? `${summary}, in ${seconds.toFixed(1)} s` : `In ${seconds.toFixed(1)} s`}
          </p>
        </div>
        {segments.length > 0 && (
          <SegmentedControl<Mode> radio aria-label="Result views" segments={segments} value={mode} onChange={setMode} />
        )}
      </div>

      {answer.truncated && (
        <p className="flex items-start gap-2 text-xs text-[var(--color-text)]">
          <StatusMark tone="pending" size={12} className="mt-0.5" />
          <span>The server cut this result. It is not complete. Run the command in a terminal for all of it.</span>
        </p>
      )}
      {answer.warnings.length > 0 && (
        <ul className="space-y-1 text-xs text-[var(--color-text-muted)]">
          {answer.warnings.map((warning, index) => (
            <li key={index}>{warning}</li>
          ))}
        </ul>
      )}

      {known.kind === 'empty' ? (
        <p className="text-sm text-[var(--color-text-muted)]">{command} ran and found nothing.</p>
      ) : showJson ? (
        <pre
          data-testid="result-json"
          role="region"
          tabIndex={0}
          aria-label={`Result of ${command} as JSON`}
          className="max-h-[32rem] overflow-auto rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-sunken)] p-3 text-xs font-mono text-[var(--color-text)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--color-accent)]"
        >
          {JSON.stringify(answer.result, null, 2)}
        </pre>
      ) : (
        <Shaped shape={known} command={command} />
      )}
    </section>
  );
}
