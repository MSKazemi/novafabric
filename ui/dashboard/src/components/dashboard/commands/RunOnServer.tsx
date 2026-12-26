/**
 * The Run part of a command form, for a read command that a server can run.
 *
 * A server started with `nova serve --experimental --console-read` lists each operation it serves in
 * its capability list. Run is offered only for an operation the server lists. It sends
 * only the values the operation takes, and a value the server would not use turns Run
 * off with its name, so the result is never of another command than the one shown.
 */
import { useCallback, useEffect, useId, useMemo, useRef, useState, type ReactNode } from 'react';
import { Button } from '../../ui/primitives';
import type { CapabilityState } from '../../../lib/featureGate';
import type { CommandDef, CommandField } from './commandRegistry';
import { FAILURE_TEXT, readParams, runConsoleRead, type ReadOperationEntry } from './consoleRead';
import ResultView, { type ResultState } from './ResultView';

/** The fields of the form whose value the operation would not use, and that hold one. */
export function ignoredFields(
  cmd: CommandDef,
  values: Record<string, string>,
  operation: ReadOperationEntry,
): CommandField[] {
  const used = new Set([...Object.values(operation.params), ...Object.keys(operation.sameAsCli)]);
  return cmd.fields.filter((field) => {
    if (used.has(field.key)) return false;
    if (field.visibleWhen && values[field.visibleWhen.field] !== field.visibleWhen.value) return false;
    return (values[field.key] ?? '') !== (field.defaultValue ?? '');
  });
}

function inWords(names: string[]): string {
  return names.length > 1 ? `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}` : names.join('');
}

interface Ran {
  /** The parameters of the last run, as text, to tell whether the form still has them. */
  sent: string;
  /** The terminal command of the last run. */
  command: string;
}

export default function RunOnServer({
  cmd,
  values,
  operation,
  served,
  command,
  blocked,
  blockedId,
  copyOnly,
}: {
  cmd: CommandDef;
  values: Record<string, string>;
  operation: ReadOperationEntry;
  /** What the server says about this operation. */
  served: CapabilityState['state'];
  /** The command line of the form, which prints the same result as a run. */
  command: string;
  /** A required value is missing, or the command line has an error: the reason Copy is off. */
  blocked: boolean;
  /** The element that says why, when a required value is missing. */
  blockedId: string | undefined;
  /** What the form shows when this server cannot run the command. */
  copyOnly: ReactNode;
}) {
  const [outcome, setOutcome] = useState<ResultState>(null);
  const [ran, setRan] = useState<Ran | null>(null);
  const request = useRef<AbortController | null>(null);
  // The number of the newest run: an answer of an older one is dropped.
  const newest = useRef(0);
  const ignoredId = useId();

  const params = useMemo(() => readParams(cmd, values, operation.params), [cmd, values, operation]);
  const sent = JSON.stringify(params);
  const ignored = ignoredFields(cmd, values, operation);
  const running = outcome?.state === 'loading';

  const stop = useCallback(() => {
    newest.current += 1;
    request.current?.abort();
    request.current = null;
  }, []);

  // Closing the form ends a request that is still going.
  useEffect(() => stop, [stop]);

  const run = useCallback(() => {
    stop();
    const controller = new AbortController();
    request.current = controller;
    const mine = newest.current;
    setRan({ sent, command });
    setOutcome({ state: 'loading' });
    void runConsoleRead(operation.slug, params, controller.signal).then((next) => {
      if (newest.current !== mine) return;
      request.current = null;
      setOutcome(next);
    });
  }, [stop, sent, command, operation.slug, params]);

  const cancel = useCallback(() => {
    stop();
    setOutcome({ state: 'cancelled' });
  }, [stop]);

  if (served === 'pending') return <>{copyOnly}</>;

  if (served !== 'available') {
    return (
      <>
        <p data-testid="run-unavailable" className="text-xs text-[var(--color-text-muted)] leading-relaxed">
          {FAILURE_TEXT.unavailable.title} {FAILURE_TEXT.unavailable.next}
          {served === 'not-enabled' && (
            <>
              {' '}
              A server started with{' '}
              <code className="font-mono text-[var(--color-text)]">nova serve --experimental --console-read</code> can run it.
            </>
          )}
        </p>
        {copyOnly}
      </>
    );
  }

  const describedBy = [blocked ? blockedId : undefined, ignored.length > 0 ? ignoredId : undefined]
    .filter(Boolean)
    .join(' ');
  const stale = ran !== null && outcome?.state === 'done' && ran.sent !== sent;

  return (
    <section aria-label="Run on the server" className="space-y-3 border-t border-[var(--color-border)] pt-4">
      <div className="flex flex-wrap items-center gap-3">
        <Button
          variant="primary"
          size="sm"
          onClick={run}
          disabled={blocked || ignored.length > 0 || running}
          aria-describedby={describedBy || undefined}
        >
          Run on the server
        </Button>
        <span className="text-2xs px-1.5 py-px rounded border border-[var(--color-border)] text-[var(--color-text-faint)]">
          experimental
        </span>
      </div>

      {ignored.length > 0 && (
        <p id={ignoredId} data-testid="run-ignored-options" className="text-xs text-[var(--color-state-partial)] leading-relaxed">
          Run is off: the server does not take {inWords(ignored.map((field) => field.label))}. Clear{' '}
          {ignored.length > 1 ? 'them' : 'it'} to run here, or copy the command and run it in a terminal.
        </p>
      )}

      <p data-testid="run-note" className="text-xs text-[var(--color-text-muted)] leading-relaxed">
        <strong className="text-[var(--color-text)]">Run reads only</strong>: it runs on the server with the rights of
        your token and changes nothing there. It shows what the command line above prints in a terminal.
      </p>

      {operation.note && (
        <p data-testid="run-operation-note" className="text-xs text-[var(--color-text-muted)] leading-relaxed">
          {operation.note}
        </p>
      )}

      {stale && (
        <p data-testid="run-stale" className="text-xs text-[var(--color-state-partial)] leading-relaxed">
          The form changed after this run. The result below is of:{' '}
          <code className="font-mono [overflow-wrap:anywhere]">{ran.command}</code>
        </p>
      )}

      <ResultView outcome={outcome} command={cmd.name} onCancel={cancel} />
    </section>
  );
}
