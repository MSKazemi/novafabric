// The comparison `nova provenance verify` makes, asked of a server that serves it (experimental).
// The page computes nothing: it shows the server's verdicts, and nothing for an answer it cannot read.
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { useCapabilityState } from '../../lib/featureGate';
import { shownText } from '../../lib/shownText';
import ConsoleReadError from '../dashboard/commands/ConsoleReadError';
import { runConsoleRead, type ReadOutcome } from '../dashboard/commands/consoleRead';
import EmptyState from '../ui/EmptyState';
import FeatureUnavailable from '../ui/FeatureUnavailable';
import PartNotice from '../ui/PartNotice';
import Button from '../ui/primitives/Button';
import StatusMark, { type StatusTone } from '../ui/primitives/StatusMark';
import { SkeletonRows } from '../ui/Skeleton';
import { Faint, Lines, Mono, RecordTable, Short } from './recordParts';

interface Verdict {
  bound_content_hash: string;
  direction: string;
  bound_against: string;
  not_rechecked: string | null;
  active_manifest_ok: boolean;
  hard_binding_ok: boolean | null;
}

type Checked = { kind: 'no-record' } | { kind: 'compared'; rows: Verdict[]; honesty: string };

const isObject = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);

function isVerdict(v: unknown): v is Verdict {
  return isObject(v) && typeof v.bound_content_hash === 'string' && typeof v.direction === 'string'
    && typeof v.bound_against === 'string' && typeof v.active_manifest_ok === 'boolean'
    && (v.hard_binding_ok === null || typeof v.hard_binding_ok === 'boolean')
    && (v.not_rechecked === null || typeof v.not_rechecked === 'string');
}

/** The server's answer, or `null` when it is not one this page can stand behind. */
function readCheck(result: unknown): Checked | null {
  if (!isObject(result) || !Array.isArray(result.verified)) return null;
  if (result.media_provenance === null) return { kind: 'no-record' };
  if (!result.verified.every(isVerdict)) return null;
  return {
    kind: 'compared',
    rows: result.verified,
    honesty: typeof result.honesty === 'string' ? shownText(result.honesty) : '',
  };
}

// The server answers an entry it could not compare with "active manifest not ok": that is not a failure.
const failed = (v: Verdict) => v.not_rechecked === null && (v.hard_binding_ok === false || !v.active_manifest_ok);
const bindings = (n: number) => `${n.toLocaleString('en-US')} ${n === 1 ? 'binding' : 'bindings'}`;

/** The first line. Only a binding that was compared and matched is called a match. */
function verdict(rows: Verdict[], truncated: boolean): { tone: StatusTone; words: string } {
  const broken = rows.filter(failed).length;
  const matched = rows.filter((v) => v.not_rechecked === null && !failed(v) && v.hard_binding_ok === true).length;
  if (broken) {
    return {
      tone: 'failure',
      words: truncated ? `At least ${bindings(broken)} failed` : `${broken.toLocaleString('en-US')} of ${bindings(rows.length)} failed`,
    };
  }
  if (truncated) return { tone: 'neutral', words: 'No failed binding in the part the server returned' };
  if (rows.length === 0) return { tone: 'neutral', words: 'No manifest is bound to the media of this run' };
  if (matched === rows.length) {
    return { tone: 'success', words: rows.length === 1 ? 'The binding matched now' : `All ${bindings(rows.length)} matched now` };
  }
  return {
    tone: 'neutral',
    words: `${matched.toLocaleString('en-US')} of ${bindings(rows.length)} matched now; ${(rows.length - matched).toLocaleString('en-US')} not established`,
  };
}

function Check({ tone, children }: { tone: StatusTone; children: ReactNode }) {
  return (
    <span className="flex items-start gap-1.5">
      <StatusMark tone={tone} className="mt-[3px]" />
      <span>{children}</span>
    </span>
  );
}

function row(v: Verdict): [ReactNode, ReactNode] {
  return [
    <Lines>
      <Mono><Short value={v.bound_content_hash} /></Mono>
      <Faint>{v.direction === 'output' ? 'Output of the run' : 'Input to the run'}</Faint>
    </Lines>,
    v.not_rechecked !== null ? (
      <Check tone="neutral">Not compared: {shownText(v.not_rechecked)}</Check>
    ) : (
      <Lines>
        <Check tone={v.active_manifest_ok ? 'success' : 'failure'}>
          {v.active_manifest_ok ? 'Active manifest resolved' : 'Active manifest did not resolve'}
        </Check>
        <Check tone={v.hard_binding_ok === null ? 'neutral' : v.hard_binding_ok ? 'success' : 'failure'}>
          {v.hard_binding_ok === null ? 'No hash binding declared' : v.hard_binding_ok ? 'Hash binding matched' : 'Hash binding did not match'}
        </Check>
        <Check tone="neutral">Certificate chain not checked: no offline verifier</Check>
        <Faint>{v.bound_against === 'blob_bytes' ? 'Compared with the stored bytes' : 'Compared with the recorded hash, not the bytes'}</Faint>
      </Lines>
    ),
  ];
}

export default function ProvenanceVerify({ runId }: { runId: string }) {
  const served = useCapabilityState('console_read_provenance_verify');
  const [outcome, setOutcome] = useState<ReadOutcome | null>(null);
  const [running, setRunning] = useState(false);
  const request = useRef<AbortController | null>(null);

  // Leaving the section ends a request that is still going.
  useEffect(() => () => request.current?.abort(), []);

  if (served.state === 'pending') return <SkeletonRows rows={1} />;
  if (served.state !== 'available') {
    return (
      <FeatureUnavailable
        feature="Comparing the media bindings again"
        reason={served.state === 'unknown'
          ? 'The server has not said what it serves.'
          : "This server does not serve the console's read operations."}
        enable="nova serve --experimental --console-read"
      />
    );
  }

  const run = async () => {
    if (running) return;
    const controller = new AbortController();
    request.current = controller;
    setRunning(true);
    const next = await runConsoleRead('provenance-verify', { run_id: runId }, controller.signal);
    if (controller.signal.aborted) return;
    setOutcome(next);
    setRunning(false);
  };

  const answer = outcome?.state === 'done' ? outcome.answer : null;
  const checked = answer ? readCheck(answer.result) : null;
  const failure = outcome && outcome.state !== 'done' && outcome.state !== 'cancelled' ? outcome : null;
  const first = checked?.kind === 'compared' ? verdict(checked.rows, answer!.truncated) : null;

  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-center gap-2">
        {/* Not disabled while it runs: a disabled button would drop the keyboard focus. */}
        <Button size="sm" onClick={run} aria-disabled={running || undefined} className="aria-disabled:opacity-50">
          {running ? 'Verifying…' : outcome ? 'Verify again' : 'Verify bindings'}
        </Button>
        <span className="text-2xs px-1.5 py-px rounded border border-[var(--color-border)] text-[var(--color-text-faint)]">
          experimental
        </span>
      </div>
      <div role="status" className="empty:sr-only">
        {first && (
          <p className="flex items-start gap-2 text-sm font-medium text-[var(--color-text)]">
            <StatusMark tone={first.tone} size={12} className="mt-1" />
            <span>{first.words}</span>
          </p>
        )}
        {checked?.kind === 'no-record' && <EmptyState variant="inline" message="This run recorded no media provenance to compare." />}
      </div>
      {running && <SkeletonRows rows={2} />}
      {answer?.truncated && (
        <PartNotice testId="provenance-verify-part" shown="The server cut this list.">
          It is not complete. Run the command below for all of it.
        </PartNotice>
      )}
      {checked?.kind === 'compared' && (
        <>
          <RecordTable
            title="Bindings compared now" columns={['Content', 'Check']}
            rows={checked.rows.map(row)} total={checked.rows.length} atLeast={answer!.truncated}
            defects={[]} empty="The record lists no manifest."
          />
          {checked.honesty && <p>{checked.honesty}</p>}
        </>
      )}
      {answer?.warnings.map((w) => <p key={w}>{shownText(w)}</p>)}
      {answer && !checked && (
        <p role="alert" className="text-[var(--color-status-failure)]">
          The server's answer cannot be read, so nothing is said about these bindings. Run the command below in a terminal.
        </p>
      )}
      {failure && <ConsoleReadError outcome={failure} what="the media provenance check" onRetry={run} />}
    </div>
  );
}
