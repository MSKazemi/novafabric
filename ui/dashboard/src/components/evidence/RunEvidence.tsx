/**
 * Evidence of one run: one press reads the seal, the capture's own account and the newest
 * evidence bundle, and the answer on top says what they prove and what they do not. Commands
 * that sign or need a file are shown to copy. Nothing here writes.
 */
import { useRef, useState, type ReactNode } from 'react';
import { clsx } from 'clsx';
import { api, ServeTimeoutError, type CapsuleVerifyResult } from '../../lib/api';
import { bundleVerdict, refusedAsInvalid } from '../../lib/evidenceVerdict';
import { TERMINAL_GROUPS } from '../../lib/evidenceCommands';
import { FEATURE_CAPABILITY } from '../../lib/featureGate';
import { FIELD_EDGE } from '../../lib/fieldClass';
import {
  parseRunParam, readInvestigationContext,
  type InvestigationLinkContext, type InvestigationTarget,
} from '../../lib/investigationContext';
import {
  IDLE, RUNNING, answerOf, attributionNote, brokenSeal, bundleMark, bundlesOfRun, completenessCounts,
  completenessMark, removedSeal, sealMark,
  type BundleAnswer, type CompletenessAnswer, type Mark, type Read,
} from '../../lib/runEvidence';
import { novaCommand, orPlaceholder, pathWord, placeholder } from '../../lib/shell';
import { writeUrlParams } from '../../lib/useUrlState';
import InvestigationLinks from '../dashboard/InvestigationLinks';
import { bundleVerifyCommand } from '../dashboard/trust/checks';
import TrustChecks from '../dashboard/trust/TrustChecks';
import ActionGateNote, { useActionAvailability } from '../ui/ActionGateNote';
import CopyButton from '../ui/CopyButton';
import EmptyState from '../ui/EmptyState';
import LoadError from '../ui/LoadError';
import PartNotice from '../ui/PartNotice';
import { SkeletonRows } from '../ui/Skeleton';
import Button from '../ui/primitives/Button';
import StatusMark from '../ui/primitives/StatusMark';

interface Asked {
  runId: string;
  seal: Read<CapsuleVerifyResult>;
  completeness: Read<CompletenessAnswer>;
  bundle: Read<BundleAnswer>;
  checkedAt: Date | null;
}

interface Bindings { count: number; profile: string; ok: boolean; error?: string }

type CheckId = 'seal' | 'completeness' | 'bundle' | 'bindings';

/** A seal check reads every evidence file, so it gets longer than a plain read. */
const READ_DEADLINE_MS = 60_000;

/** The answer of a read, or its failure; one that does not answer fails, so it can be retried. */
function settle<T>(ask: Promise<T>): Promise<Read<T>> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const deadline = new Promise<never>((_, reject) => {
    timer = setTimeout(() => reject(new ServeTimeoutError(READ_DEADLINE_MS)), READ_DEADLINE_MS);
  });
  return Promise.race([ask, deadline])
    .then(
      (value) => ({ status: 'done' as const, value }),
      (error: unknown) => ({ status: 'failed' as const, error }),
    )
    .finally(() => clearTimeout(timer));
}

async function readBundle(runId: string): Promise<BundleAnswer> {
  const listed = await api.listEvidence();
  const { mine, unattributed } = bundlesOfRun(listed.bundles, runId);
  const answer: BundleAnswer = {
    bundle: mine[0] ?? null,
    count: mine.length,
    searched: listed.bundles.length,
    cut: Boolean(listed.truncated),
    unattributed,
    result: null,
    verdict: null,
  };
  if (!answer.bundle) return answer;
  try {
    const result = await api.verifyEvidence(answer.bundle.bundle_id);
    return { ...answer, result, verdict: bundleVerdict(result) };
  } catch (e) {
    const invalid = refusedAsInvalid(e);
    if (invalid === null) throw e;
    return { ...answer, verdict: { status: 'fail', message: `Verification FAILED: ${invalid}`, details: [] } };
  }
}

function bindingsMark(read: Read<Bindings>): Mark {
  if (read.status === 'idle') return { tone: 'neutral', word: 'Not run' };
  if (read.status === 'running') return { tone: 'neutral', word: 'Running…' };
  if (read.status === 'failed' || !read.value.ok) return { tone: 'pending', word: 'Could not check' };
  return { tone: 'neutral', word: `${read.value.count} listed` };
}

function Command({ line }: { line: string }) {
  return (
    <div className="flex items-start gap-2 min-w-0">
      <code className="flex-1 min-w-0 break-all font-mono text-xs text-[var(--color-text)] bg-[var(--color-bg-sunken)] rounded px-2 py-1">
        {line}
      </code>
      <CopyButton text={line} />
    </div>
  );
}

const TEXT = 'text-xs text-[var(--color-text-muted)] leading-relaxed [overflow-wrap:anywhere]';

export default function RunEvidence({ onOpenInvestigation }: {
  onOpenInvestigation?: (target: InvestigationTarget, ctx: InvestigationLinkContext) => void;
}) {
  const [runId, setRunId] = useState(() => {
    const linked = readInvestigationContext(window.location.search).run;
    return linked.state === 'valid' ? linked.runId : '';
  });
  const [asked, setAsked] = useState<Asked | null>(null);
  const [bound, setBound] = useState<{ runId: string; read: Read<Bindings> } | null>(null);
  const [selected, setSelected] = useState<CheckId>('seal');
  // The number of the newest check: an answer of an older one is dropped.
  const newest = useRef(0);
  const newestBind = useRef(0);
  const bindGate = useActionAvailability(FEATURE_CAPABILITY.evidenceBind);

  const rid = runId.trim();
  // An answer shows only under the run it was asked for.
  const mine = asked?.runId === rid ? asked : null;
  const seal = mine?.seal ?? IDLE;
  const completeness = mine?.completeness ?? IDLE;
  const bundle = mine?.bundle ?? IDLE;
  const bindings = bound?.runId === rid ? bound.read : IDLE;
  const busy = mine !== null && mine.checkedAt === null;
  const answer = mine ? answerOf(seal, completeness, bundle) : null;

  /** `again`: a retry, which may replace a check that still waits for another read. */
  const check = (again = false) => {
    if (!rid || (busy && !again)) return;
    const ticket = ++newest.current;
    if (parseRunParam(rid).state === 'valid') writeUrlParams({ run: rid }, 'replace');
    // Bindings listed before this check say nothing about the run as it is now.
    newestBind.current += 1;
    setBound(null);
    setAsked({ runId: rid, seal: RUNNING, completeness: RUNNING, bundle: RUNNING, checkedAt: null });
    const put = (part: Partial<Asked>) => {
      if (newest.current === ticket) setAsked((now) => now && { ...now, ...part });
    };
    void Promise.all([
      settle(api.capsuleVerify(rid)).then((s) => put({ seal: s })),
      settle(api.evidenceCompleteness(rid)).then((c) => put({ completeness: c })),
      settle(readBundle(rid)).then((b) => put({ bundle: b })),
    ]).then(() => put({ checkedAt: new Date() }));
  };

  const retry = () => check(true);

  const bind = () => {
    if (bindings.status === 'running') return;
    const asking = rid;
    const ticket = ++newestBind.current;
    setBound({ runId: asking, read: RUNNING });
    void settle(api.evidenceBind(asking)).then((read) => {
      if (newestBind.current === ticket) setBound({ runId: asking, read });
    });
  };

  const rows: { id: CheckId; name: string; mark: Mark }[] = [
    { id: 'seal', name: 'Seal', mark: sealMark(seal) },
    { id: 'completeness', name: 'Completeness', mark: completenessMark(completeness) },
    { id: 'bundle', name: 'Evidence bundle', mark: bundleMark(bundle) },
    { id: 'bindings', name: 'Control bindings', mark: bindingsMark(bindings) },
  ];
  const current = rows.find((r) => r.id === selected)!;

  return (
    <section aria-labelledby="run-evidence-title" className="rounded border border-[var(--color-border)] p-4 space-y-3">
      <h2 id="run-evidence-title" className="text-sm font-medium text-[var(--color-text)]">Evidence of a run</h2>
      <form className="flex flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); check(); }}>
        <label className="flex flex-col gap-1 text-2xs text-[var(--color-text-muted)] min-w-0">
          Run ID
          <input
            value={runId}
            onChange={(e) => setRunId(e.target.value)}
            autoComplete="off"
            className={`${FIELD_EDGE} w-72 max-w-full px-2 py-1 text-xs font-mono rounded bg-[var(--color-bg)] text-[var(--color-text)]`}
          />
        </label>
        {/* Not disabled while it runs: a disabled button would drop the keyboard focus. */}
        <Button type="submit" variant="primary" disabled={!rid} aria-disabled={busy || undefined}>
          {busy ? 'Checking…' : mine ? 'Check again' : 'Check this run'}
        </Button>
      </form>

      <div role="status" data-testid="run-evidence-result" data-tone={answer?.tone ?? 'neutral'} className="rounded bg-[var(--color-bg-sunken)] p-3 space-y-1">
        {!answer ? (
          <p className={TEXT}>
            <strong className="text-[var(--color-text)]">Not checked yet.</strong> Type a run ID and check it to see
            what its seal, completeness account and evidence bundle prove.
          </p>
        ) : (
          <>
            <p className="flex items-start gap-2 text-base font-medium text-[var(--color-text)] [overflow-wrap:anywhere]">
              <StatusMark tone={answer.tone} size={14} className="mt-1" />
              <span className="min-w-0">{answer.title}</span>
            </p>
            {answer.proves && <p className={TEXT}><strong className="text-[var(--color-text)]">Proves:</strong> {answer.proves}</p>}
            {answer.doesNotProve && <p className={TEXT}><strong className="text-[var(--color-text)]">Does not prove:</strong> {answer.doesNotProve}</p>}
            {answer.notes.map((note) => <p key={note} className={TEXT}>{note}</p>)}
            <p className="text-2xs text-[var(--color-text-faint)] [overflow-wrap:anywhere]">
              Run <code className="font-mono">{rid}</code>
              {mine?.checkedAt && `, checked at ${mine.checkedAt.toLocaleTimeString()}`}
            </p>
          </>
        )}
      </div>

      <div className="grid gap-3 md:grid-cols-[14rem_minmax(0,1fr)]">
        <ul aria-label="Checks" className="space-y-1 self-start">
          {rows.map((r) => (
            <li key={r.id}>
              <button
                type="button"
                aria-pressed={selected === r.id}
                onClick={() => setSelected(r.id)}
                className={clsx(
                  'w-full flex items-center gap-2 rounded border px-2 py-1.5 text-left text-xs',
                  selected === r.id
                    ? 'border-[var(--color-accent)] bg-[var(--color-bg-raised)]'
                    : 'border-[var(--color-border)] hover:bg-[var(--color-bg-raised)]',
                )}
              >
                <StatusMark tone={r.mark.tone} />
                <span className="flex-1 text-[var(--color-text)]">{r.name}</span>{' '}
                <span className="text-2xs text-[var(--color-text-muted)]">{r.mark.word}</span>
              </button>
            </li>
          ))}
        </ul>

        <div data-testid="run-evidence-detail" className="min-w-0 space-y-2">
          <h3 className="text-xs font-medium text-[var(--color-text)]">{current.name}: {current.mark.word}</h3>
          {selected === 'seal' && <SealDetail read={seal} runId={rid} onRetry={retry} />}
          {selected === 'completeness' && <CompletenessDetail read={completeness} runId={rid} onRetry={retry} />}
          {selected === 'bundle' && (
            <BundleDetail read={bundle} runId={mine?.runId ?? ''} onRetry={retry} onOpen={onOpenInvestigation} />
          )}
          {selected === 'bindings' && (
            <>
              <p className={TEXT}>
                Which capsule files stand behind each control of a profile. A list of links, not a check that a
                control is met. Nothing is written.
              </p>
              {/* Not disabled while it runs: a disabled button would drop the keyboard focus. */}
              <Button onClick={bind} disabled={!rid || !bindGate.enabled} aria-disabled={bindings.status === 'running' || undefined}>
                Bind (NIST AI RMF)
              </Button>
              <ActionGateNote availability={bindGate} />
              {bindings.status === 'failed' && <LoadError what="the control bindings" error={bindings.error} />}
              {bindings.status === 'done' && (bindings.value.ok ? (
                <p className={TEXT}>
                  {bindings.value.count} bindings against <code className="font-mono">{bindings.value.profile}</code>
                </p>
              ) : <LoadError what="the control bindings" error={bindings.value.error} />)}
              <Command line={novaCommand('nova evidence bind', { args: [orPlaceholder(rid, 'run_id')], options: [['--profile', 'nist-ai-rmf']] })} />
            </>
          )}
        </div>
      </div>

      <div className="space-y-1 border-t border-[var(--color-border)] pt-3">
        <h3 className="text-xs font-medium text-[var(--color-text)]">Commands that run in a terminal</h3>
        {TERMINAL_GROUPS.map((group) => (
          <details key={group.title}>
            <summary className="cursor-pointer text-xs text-[var(--color-text-muted)] hover:text-[var(--color-text)] py-1">
              {group.title} ({group.commands.length} commands)
            </summary>
            <ul className="space-y-3 py-2 pl-4">
              {group.commands.map((c) => (
                <li key={c.name} className="space-y-1">
                  <p className={TEXT}>{c.what}</p>
                  <p className={TEXT}><strong className="text-[var(--color-text)]">Copy only.</strong> {c.reason}</p>
                  <Command line={c.line(rid)} />
                </li>
              ))}
            </ul>
          </details>
        ))}
      </div>
    </section>
  );
}

/** What a check says while it has no answer; null once it has one. */
function Waiting({ read, what, cli, onRetry }: { read: Read<unknown>; what: string; cli: string; onRetry: () => void }) {
  if (read.status === 'failed') return <LoadError what={what} error={read.error} cli={cli} onRetry={onRetry} />;
  return (
    <>
      {read.status === 'running' ? <SkeletonRows rows={3} /> : <p className={TEXT}>Not run.</p>}
      <Command line={cli} />
    </>
  );
}

function SealDetail({ read, runId, onRetry }: { read: Read<CapsuleVerifyResult>; runId: string; onRetry: () => void }) {
  const cli = novaCommand('nova verify', { args: [pathWord(null)] });
  if (read.status !== 'done') return <Waiting read={read} what="the seal check" cli={cli} onRetry={onRetry} />;
  if (read.value.sealed === false) {
    return (
      <>
        <p className={removedSeal(read.value) ? 'text-xs text-[var(--color-status-failure)]' : TEXT}>
          {read.value.message ?? 'This capsule carries no seal, so there is nothing to check.'}
        </p>
        <Command line={cli} />
      </>
    );
  }
  return <TrustChecks result={read.value} runId={runId} />;
}

function CompletenessDetail({ read, runId, onRetry }: { read: Read<CompletenessAnswer>; runId: string; onRetry: () => void }) {
  const cli = novaCommand('nova evidence completeness', { args: [orPlaceholder(runId, 'run_id')] });
  if (read.status !== 'done') return <Waiting read={read} what="the completeness account" cli={cli} onRetry={onRetry} />;
  const { ok, assertion, error, seal_status, seal_reason } = read.value;
  const warning = brokenSeal(read.value) && (
    <p className="text-xs text-[var(--color-status-failure)] [overflow-wrap:anywhere]">
      The capsule’s seal does not verify ({seal_status}): {seal_reason}. The files these counts come from are
      not the ones it signed.
    </p>
  );
  if (!ok && warning) return <>{warning}<Command line={cli} /></>;
  if (!ok) return <LoadError what="the completeness account" error={error} cli={cli} onRetry={onRetry} />;
  const { records, lost } = completenessCounts(assertion);
  const streams = Object.entries((assertion?.event_counts ?? {}) as Record<string, number>).filter(([, n]) => n > 0);
  return (
    <>
      {warning}
      <p className={TEXT}>
        Capture’s own account of what it recorded. It is claimed, not checked: no drop counted does not mean
        nothing was lost.
      </p>
      <p className={TEXT}>{`${records} records counted. Capture level ${String(assertion?.capture_level ?? 'unknown')}.`}</p>
      {lost > 0 && <p className="text-xs text-[var(--color-status-pending)]">{`${lost} records dropped or unreadable.`}</p>}
      {streams.length > 0 && (
        <dl className="grid grid-cols-[minmax(0,1fr)_auto] gap-x-4 text-xs font-mono max-w-sm">
          {streams.map(([stream, n]) => (
            <div key={stream} className="contents">
              <dt className="text-[var(--color-text-muted)] break-all">{stream}</dt>
              <dd className="text-[var(--color-text)] text-right tabular-nums">{n}</dd>
            </div>
          ))}
        </dl>
      )}
      <details>
        <summary className="cursor-pointer text-xs text-[var(--color-text-muted)]">Assertion as JSON</summary>
        <pre tabIndex={0} className="whitespace-pre-wrap font-mono text-2xs text-[var(--color-text-muted)] bg-[var(--color-bg-sunken)] rounded p-2 max-h-48 overflow-auto">
          {JSON.stringify(assertion, null, 2)}
        </pre>
      </details>
      <Command line={cli} />
    </>
  );
}

function BundleDetail({ read, runId, onRetry, onOpen }: {
  read: Read<BundleAnswer>;
  runId: string;
  onRetry: () => void;
  onOpen?: (target: InvestigationTarget, ctx: InvestigationLinkContext) => void;
}) {
  const cli = bundleVerifyCommand();
  if (read.status !== 'done') return <Waiting read={read} what="the evidence bundle" cli={cli} onRetry={onRetry} />;
  const { bundle, count, searched, cut, unattributed, verdict, result } = read.value;
  const limits = (
    <>
      {cut && (
        <PartNotice shown="The list of bundles was cut." testId="evidence-bundles-part">
          {`The server sent the newest ${searched}; older bundles were not searched.`}
        </PartNotice>
      )}
      {unattributed > 0 && (
        <p className="text-xs text-[var(--color-status-pending)]">{attributionNote(unattributed)}</p>
      )}
    </>
  );
  let body: ReactNode;
  if ((!bundle || !verdict) && (cut || unattributed > 0)) {
    body = (
      <>
        <p className={TEXT}>Whether this run has an evidence bundle is not known here.</p>
        <Command line={cli} />
        <InvestigationLinks runId={runId} targets={['run']} onOpen={onOpen} />
      </>
    );
  } else if (!bundle || !verdict) {
    body = (
      <>
        <EmptyState variant="inline" message="This run has no evidence bundle yet. Export one to start." />
        <Command line={novaCommand('nova export-evidence', {
          args: [pathWord(null)],
          options: [['--output', placeholder('bundle.zip')], ['--key', placeholder('key.pem')]],
        })} />
        <p className={TEXT}>Or export it from the run itself:</p>
        <InvestigationLinks runId={runId} targets={['run']} onOpen={onOpen} />
      </>
    );
  } else {
    body = (
      <>
        <p className={TEXT}>
          Bundle <code className="font-mono">{bundle.bundle_id}</code>
          {cut ? ', the newest listed' : unattributed > 0 ? ', the newest signed for it'
            : count > 1 && `, the newest of ${count}`}
        </p>
        <p className={TEXT}>{verdict.message}</p>
        {result?.signer_fingerprints && result.signer_fingerprints.length > 0 && (
          <p className={TEXT}>Signer key: <code className="font-mono">{result.signer_fingerprints.join(', ')}</code></p>
        )}
        {verdict.status !== 'pass' && verdict.details.length > 0 && verdict.details !== result?.signer_fingerprints && (
          <ul className="list-disc pl-5 text-2xs font-mono text-[var(--color-text-muted)] [overflow-wrap:anywhere]">
            {verdict.details.map((d) => <li key={d}>{d}</li>)}
          </ul>
        )}
        <Command line={cli} />
      </>
    );
  }
  return <>{limits}{body}</>;
}
