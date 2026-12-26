// The check `nova consent verify` runs, asked of a server that serves it (experimental). The page
// computes nothing: it shows the server's verdict, and nothing at all for an answer it cannot read.
import { useEffect, useRef, useState } from 'react';
import { useCapabilityState } from '../../lib/featureGate';
import { HIDDEN_ADDRESS, holdsAddress, shownRef, shownText } from '../../lib/shownText';
import ConsoleReadError from '../dashboard/commands/ConsoleReadError';
import { runConsoleRead, type ReadOutcome } from '../dashboard/commands/consoleRead';
import EmptyState from '../ui/EmptyState';
import FeatureUnavailable from '../ui/FeatureUnavailable';
import PartNotice from '../ui/PartNotice';
import Button from '../ui/primitives/Button';
import { SkeletonRows } from '../ui/Skeleton';

export const INTACT_MEANS = '“Intact” means a receipt re-checks offline. It does not mean the consent was valid in law.';

interface Verdict {
  index: number;
  consent_id: string;
  digest_matches: boolean;
  turn_resolves: boolean | null;
  duplicate_id: boolean;
  withdrawn: boolean;
}

interface Checked {
  status: 'ok' | 'defective' | 'empty';
  /** Receipts the server could read, and the positions it refused. */
  total: number;
  withdrawn: number;
  bad: { index: number; text: string }[];
  binding: string;
}

const isObject = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);

function isVerdict(v: unknown): v is Verdict {
  return isObject(v) && typeof v.index === 'number' && typeof v.consent_id === 'string'
    && typeof v.digest_matches === 'boolean' && typeof v.duplicate_id === 'boolean'
    && typeof v.withdrawn === 'boolean' && (v.turn_resolves === null || typeof v.turn_resolves === 'boolean');
}

const isDefect = (v: unknown): v is { index: number; error: string } =>
  isObject(v) && typeof v.index === 'number' && typeof v.error === 'string';

/** The server's answer, or `null` when it is not one this page can stand behind. */
function readCheck(result: unknown, truncated: boolean): Checked | null {
  if (!isObject(result)) return null;
  const { status, verdicts, defects, binding } = result;
  if (status !== 'ok' && status !== 'defective' && status !== 'empty') return null;
  if (!Array.isArray(verdicts) || !verdicts.every(isVerdict)) return null;
  if (!Array.isArray(defects) || !defects.every(isDefect)) return null;
  const bad = [
    ...verdicts.flatMap((v) => {
      const why = [
        v.digest_matches ? '' : 'the stored digest does not match the receipt',
        v.turn_resolves === false ? 'its turn is not in the conversation' : '',
        v.duplicate_id ? 'another receipt has the same id' : '',
      ].filter(Boolean);
      return why.length ? [{ index: v.index, text: `${shownRef(v.consent_id)}: ${why.join('; ')}` }] : [];
    }),
    ...defects.map((d) => ({ index: d.index, text: holdsAddress(d.error) ? HIDDEN_ADDRESS : shownText(d.error) })),
  ];
  // A status that its own list contradicts says nothing. A cut list may hold none of the defects.
  if (status === 'ok' && bad.length) return null;
  if (status === 'defective' && !bad.length && !truncated) return null;
  return {
    status,
    total: verdicts.length + defects.length,
    withdrawn: verdicts.filter((v) => v.withdrawn).length,
    bad,
    binding: typeof binding === 'string' ? shownText(binding) : '',
  };
}

const receipts = (n: number) => `${n.toLocaleString('en-US')} ${n === 1 ? 'receipt' : 'receipts'}`;

function verdictLine(c: Checked, truncated: boolean): string {
  const withdrawn = c.withdrawn ? ` · ${c.withdrawn} withdrawn` : '';
  if (c.status === 'defective') {
    // A cut list holds only some of them.
    if (truncated) {
      return c.bad.length
        ? `✗ At least ${receipts(c.bad.length)} not intact`
        : '✗ The server found a defect. It cut the list, so the defect is not shown here.';
    }
    // A negative position is about the stored records as a whole, not about one receipt.
    if (c.bad.some((b) => b.index < 0)) return '✗ The stored consent records are not intact';
    return `✗ ${c.bad.length.toLocaleString('en-US')} of ${receipts(c.total)} not intact${withdrawn}`;
  }
  // The server's status covers every receipt; the counts of a cut list do not.
  if (truncated) return '✓ The server found no defect. The server cut the list, so it is not counted here.';
  return `✓ All ${receipts(c.total)} intact${withdrawn}`;
}

const muted = 'text-xs text-[var(--color-text-muted)] leading-relaxed';

export default function ConsentCheck({ runId }: { runId: string }) {
  const served = useCapabilityState('console_read_consent_verify');
  const [outcome, setOutcome] = useState<ReadOutcome | null>(null);
  const [running, setRunning] = useState(false);
  const request = useRef<AbortController | null>(null);

  // Leaving the section ends a request that is still going.
  useEffect(() => () => request.current?.abort(), []);

  if (served.state === 'pending') return null;
  if (served.state !== 'available') {
    return (
      <div data-testid="consent-check-unavailable">
        <FeatureUnavailable
          feature="Checking consent receipts"
          reason={served.state === 'unknown'
            ? 'The server has not said what it serves.'
            : "This server does not serve the console's read operations."}
          enable="nova serve --experimental --console-read"
          cli="nova consent verify --capsule ‹capsule›"
        />
      </div>
    );
  }

  const run = async () => {
    if (running) return;
    const controller = new AbortController();
    request.current = controller;
    setRunning(true);
    const next = await runConsoleRead('consent-verify', { run_id: runId }, controller.signal);
    if (controller.signal.aborted) return;
    setOutcome(next);
    setRunning(false);
  };

  const answer = outcome?.state === 'done' ? outcome.answer : null;
  const checked = answer ? readCheck(answer.result, answer.truncated) : null;
  const failure = outcome && outcome.state !== 'done' && outcome.state !== 'cancelled' ? outcome : null;
  const colour = checked?.status === 'ok'
    ? 'text-[var(--color-status-success)]'
    : checked?.status === 'defective' ? 'text-[var(--color-status-failure)]' : 'text-[var(--color-text)]';

  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-center gap-2">
        {/* Not disabled while it runs: a disabled button would drop the keyboard focus. */}
        <Button size="sm" onClick={run} aria-disabled={running || undefined} className="aria-disabled:opacity-50">
          {running ? 'Verifying…' : outcome ? 'Verify again' : 'Verify receipts'}
        </Button>
        <span className="text-2xs px-1.5 py-px rounded border border-[var(--color-border)] text-[var(--color-text-faint)]">
          experimental
        </span>
      </div>
      <div role="status" className={`text-sm font-medium empty:sr-only ${colour}`}>
        {checked && checked.status !== 'empty' && <p>{verdictLine(checked, answer!.truncated)}</p>}
        {checked?.status === 'empty' && <EmptyState variant="inline" message="This run has no consent records." />}
      </div>
      {running && <SkeletonRows rows={1} />}
      {answer?.truncated && (
        <PartNotice testId="consent-check-part" shown="The server cut this list.">
          It is not complete. Run nova consent verify in a terminal for all of it.
        </PartNotice>
      )}
      {checked && checked.bad.length > 0 && (
        <ul aria-label="Receipts that are not intact" className="text-xs font-mono text-[var(--color-text)] [overflow-wrap:anywhere]">
          {checked.bad.map((b, i) => <li key={i}>{b.index < 0 ? '' : `[${b.index}] `}{b.text}</li>)}
        </ul>
      )}
      {checked && checked.status !== 'empty' && (
        <>
          <p className={muted}>{INTACT_MEANS}</p>
          {checked.binding && <p className={muted}>{checked.binding}</p>}
        </>
      )}
      {answer?.warnings.map((w) => <p key={w} className={muted}>{shownText(w)}</p>)}
      {answer && !checked && (
        <p role="alert" className="text-xs text-[var(--color-status-failure)]">
          The server's answer cannot be read, so nothing is said about these receipts. Run nova consent verify in a terminal.
        </p>
      )}
      {failure && <ConsoleReadError outcome={failure} what="the consent check" cli="nova consent verify" onRetry={run} />}
    </div>
  );
}
