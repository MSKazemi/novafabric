/**
 * Capsule explorer panels for the Runs inspector:
 *
 * - `CapsuleSummary`  — the at-a-glance strip (status, timing, call counts) and
 *                       the run's primary actions, so the explorer is
 *                       actionable without hunting through the list row.
 * - `IntegrityPanel`  — seal verification (`nova verify`, POST /api/runs/{id}/verify).
 *                       "Not sealed" and "verifier not configured" are stated as
 *                       what they are — never rendered as a pass or a failure.
 * - `LineageNeighbours` — the run's spool lineage edges (`nova run lineage`) as
 *                       navigable neighbours, each with a Compare action.
 */
import { useEffect, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { api, type CapsuleVerifyResult, type FullCapsule, type RunSummary } from '../../../../lib/api';
import { shareableUrl } from '../../../../lib/shareLink';
import StatusPill from '../../../ui/primitives/StatusPill';
import Button from '../../../ui/primitives/Button';
import CopyButton from '../../../ui/CopyButton';
import ActionGateNote, { useActionAvailability } from '../../../ui/ActionGateNote';
import { FEATURE_CAPABILITY } from '../../../../lib/featureGate';
import EmptyState from '../../../ui/EmptyState';
import { ErrorBox, Loading } from '../../helpers';
import type { RunAction } from './types';
import TrustChecks from '../../trust/TrustChecks';
import { CAPTURE_INCOMPLETE_VERDICT, MISSING_SEAL_WORDS, buildTrustChecks, logInclusionOk, missingSeal, trustVerdict } from '../../trust/checks';
import { CaptureIncompleteBadge, isCaptureIncomplete } from './CaptureIncomplete';
import { callCountText, callGapReason } from './captureGaps';
import SkippedLineageNote from './SkippedLineageNote';
import { totalOf } from './runPages';
import { commandWords } from '../../../../lib/runUtils';
import SealInvalidBadge from './SealInvalidBadge';
import SealStatusNotice from '../../../ui/SealStatusNotice';
import LoadError from '../../../ui/LoadError';
import { novaCommand } from '../../../../lib/shell';
import { disabledReason, readFailureText } from '../../../../lib/capabilityState';

function fmtDuration(ms: number | null | undefined): string {
  if (ms == null) return '—';
  if (ms < 1000) return `${ms} ms`;
  const s = ms / 1000;
  return s < 120 ? `${s.toFixed(1)} s` : `${(s / 60).toFixed(1)} min`;
}

function Fact({ label, value, mono = true }: { label: string; value: React.ReactNode; mono?: boolean }) {
  return (
    <div className="min-w-0">
      <dt className="text-2xs uppercase tracking-wider text-[var(--color-text-faint)]">{label}</dt>
      <dd className={clsx('text-xs text-[var(--color-text)] [overflow-wrap:anywhere]', mono && 'font-mono tabular-nums')}>{value}</dd>
    </div>
  );
}

export function CapsuleSummary({
  run,
  capsule,
  onAction,
}: {
  run: RunSummary;
  capsule: FullCapsule;
  onAction: (run: RunSummary, action: RunAction) => void;
}) {
  const m = capsule.manifest as Record<string, unknown>;
  // The manifest can hold any JSON value, and a mapping or list cannot be drawn.
  const pick = <T,>(key: keyof RunSummary & string): T | null => {
    const v = run[key] ?? m[key];
    return typeof v === 'object' ? null : ((v as T | undefined) ?? null);
  };
  const status = pick<string>('status');
  const created = pick<string>('created_at');
  const duration = pick<number>('duration_ms');
  const exit = pick<number>('exit_code');
  const modelCalls = (capsule.model_calls ? totalOf(capsule, 'model_calls') : pick<number>('model_call_count')) ?? 0;
  const toolCalls = (capsule.tool_calls ? totalOf(capsule, 'tool_calls') : pick<number>('tool_call_count')) ?? 0;
  const mutating = pick<number>('mutating_tool_count') ?? 0;
  const gaps = capsule.capture_gaps ?? run.capture_gaps;
  const gapReason = callGapReason(gaps);
  const command = commandWords(run.command?.length ? run.command : m.command);
  // Never a token-bearing link, even if start-up left ?token= in the address bar (#278).
  const link = typeof window === 'undefined' ? '' : shareableUrl(window.location.href);
  // Disabled, with the reason and the CLI equivalent, only when /api/version
  // says the evidence routes are not mounted (#283); the server still decides.
  const exportGate = useActionAvailability(FEATURE_CAPABILITY.runEvidenceExport);
  // A dry-run needs less scope than a forensic replay. Whoever may not dry-run may not
  // replay either, so the replay's note stands for both.
  const replayGate = useActionAvailability(FEATURE_CAPABILITY.runReplay);
  const dryRunGate = useActionAvailability(FEATURE_CAPABILITY.runDryRun);
  const replayOff = replayGate.enabled ? undefined : disabledReason(replayGate);
  const dryRunOff = dryRunGate.enabled ? undefined : disabledReason(dryRunGate);

  return (
    <section
      aria-label="Run summary"
      className="mb-3 rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-3 space-y-3"
    >
      <dl className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-6 gap-3">
        <Fact
          label="Status"
          value={isCaptureIncomplete(run, capsule)
            ? <CaptureIncompleteBadge recordedStatus={status} />
            : <StatusPill status={status} variant="label" />}
          mono={false}
        />
        <Fact label="Started" value={created ? new Date(created).toLocaleString() : '—'} />
        <Fact label="Duration" value={fmtDuration(duration)} />
        <Fact label="Exit code" value={exit ?? '—'} />
        <Fact label="Model calls" value={callCountText(modelCalls, gaps)} />
        <Fact label="Tool calls" value={mutating > 0 ? `${callCountText(toolCalls, gaps)} (${mutating} mutating)` : callCountText(toolCalls, gaps)} />
      </dl>
      {gapReason && <p role="note" className="text-2xs text-[var(--color-text-muted)]">{gapReason}</p>}
      {command.length > 0 && (
        <code className="block text-[10px] font-mono text-[var(--color-text-muted)] truncate" title={command.join(' ')}>
          $ {command.join(' ')}
        </code>
      )}
      <div className="flex items-center gap-1.5 flex-wrap" role="group" aria-label="Run actions">
        <Button
          size="sm"
          variant="secondary"
          onClick={() => onAction(run, 'dry-run')}
          disabled={!dryRunGate.enabled}
          title={dryRunOff}
          aria-describedby={dryRunOff ? 'run-replay-unavailable' : undefined}
        >Replay dry-run</Button>
        <Button
          size="sm"
          variant="secondary"
          onClick={() => onAction(run, 'replay')}
          disabled={!replayGate.enabled}
          title={replayOff}
          aria-describedby={replayOff ? 'run-replay-unavailable' : undefined}
        >Forensic replay</Button>
        <Button
          size="sm"
          variant="secondary"
          onClick={() => onAction(run, 'export')}
          disabled={!exportGate.enabled}
          title={exportGate.enabled ? undefined : disabledReason(exportGate)}
          aria-describedby={exportGate.enabled ? undefined : 'run-export-unavailable'}
        >Export evidence</Button>
        {link && <CopyButton text={link} label="Copy link" />}
      </div>
      <ActionGateNote id="run-replay-unavailable" availability={replayGate} />
      <ActionGateNote id="run-export-unavailable" availability={exportGate} />
    </section>
  );
}

/** `ok: null` is "not checked" (e.g. no RFC 3161 token present) — not a failure. */
type Check = { id?: string; label: string; ok: boolean | null | undefined };

export interface IntegrityHeadline {
  kind: 'verified' | 'partial' | 'failed' | 'no-verdict' | 'capture-incomplete';
  text: string;
}

/**
 * The one-line headline above the component checks. It reads "Seal verified"
 * only when the server's verdict is `valid: true` AND no component check
 * (signature, timestamp, log integrity) reported `false` AND the per-check
 * Trust Center verdict found no failed check — so the headline and the list
 * under it can never disagree. A component that is `null`/absent is "not
 * checked": it is never counted as a pass, and on its own it is not a failure.
 * Wording follows `trustVerdict` (trust/checks.ts).
 *
 * A run whose capture stopped before its final manifest (#273) never reads
 * "Seal verified": any headline but a failure becomes "Capture incomplete".
 */
export function integrityHeadline(
  r: CapsuleVerifyResult,
  checks: readonly Check[],
  captureIncomplete = false,
): IntegrityHeadline {
  const headline = sealHeadline(r, checks);
  return captureIncomplete && headline.kind !== 'failed'
    ? { kind: 'capture-incomplete', text: CAPTURE_INCOMPLETE_VERDICT.headline }
    : headline;
}

function sealHeadline(r: CapsuleVerifyResult, checks: readonly Check[]): IntegrityHeadline {
  const verdict = trustVerdict(r, buildTrustChecks(r));
  const tone = verdict.tone;
  const componentFailed = checks.some(c => c.ok === false);
  if (r.valid === true && !componentFailed && tone !== 'failed') {
    if (tone === 'neutral') return { kind: 'no-verdict', text: verdict.headline };
    // `nova verify` exits 0 while some checks rest on nothing the verifier trusts:
    // the headline must not read as if every check passed (issue #271).
    if (tone !== 'partial') return { kind: 'verified', text: 'Seal verified' };
    return buildTrustChecks(r).some(c => c.status === 'not_established' && !c.coverageGap)
      ? { kind: 'partial', text: 'Seal verified by nova verify’s default rules — not every check is established (see each check below)' }
      : { kind: 'partial', text: 'Seal verified, but not every file in the capsule is covered by it (see below)' };
  }
  if (r.valid === true) {
    return {
      kind: 'failed',
      text: 'Seal verification FAILED — the server reported the capsule valid, but a check below failed',
    };
  }
  if (r.valid === undefined && !componentFailed && tone !== 'failed') {
    return { kind: 'no-verdict', text: 'No verdict: the server did not return one.' };
  }
  return { kind: 'failed', text: 'Seal verification FAILED' };
}

export function IntegrityPanel({
  runId,
  verify = api.capsuleVerify,
  capsulePath,
  captureIncomplete = false,
}: {
  runId: string;
  verify?: (runId: string) => Promise<CapsuleVerifyResult>;
  /** The capsule directory, for the offline `nova verify` commands (issue #271). */
  capsulePath?: string | null;
  /** #273: the capture stopped before its final manifest; no result reads as verified. */
  captureIncomplete?: boolean;
}) {
  const [state, setState] = useState<{ busy: boolean; result: CapsuleVerifyResult | null; error: string | null }>({
    busy: false, result: null, error: null,
  });

  // A different run is a different verification — never show the last one's verdict.
  const currentRun = useRef(runId);
  // #280: the button is disabled while it runs, which drops keyboard focus to <body>;
  // when the answer lands it gets focus back (unless the user has moved on).
  const verifyButton = useRef<HTMLButtonElement>(null);
  const refocusVerify = useRef(false);
  useEffect(() => {
    currentRun.current = runId;
    // A verify abandoned by switching runs must not pull focus back later.
    refocusVerify.current = false;
    setState({ busy: false, result: null, error: null });
  }, [runId]);

  useEffect(() => {
    if (state.busy || !refocusVerify.current) return;
    refocusVerify.current = false;
    if (!document.activeElement || document.activeElement === document.body) verifyButton.current?.focus();
  }, [state.busy]);

  async function run() {
    const asked = runId;
    refocusVerify.current = document.activeElement === verifyButton.current;
    setState({ busy: true, result: null, error: null });
    try {
      const result = await verify(asked);
      // Verify on run A, switch to B before it returns: A's verdict must not land in B's
      // panel under B's id (review frontend-dashboard-11).
      if (currentRun.current !== asked) return;
      setState({ busy: false, result, error: null });
    } catch (e) {
      if (currentRun.current !== asked) return;
      setState({ busy: false, result: null, error: (e as Error).message });
    }
  }

  const r = state.result;
  // A server that verified returns the check fields even without a local
  // novaseal.yaml (`configured: false` = verified from the capsule alone, like
  // `nova verify`). Only an older server answers `configured: false` with no
  // checks at all — that one is "not verifiable here".
  const verified = !!r && r.sealed && r.signature_ok !== undefined;
  const checks: Check[] = r && verified
    ? [
        { id: 'signature', label: 'DSSE signature', ok: r.signature_ok },
        {
          id: 'timestamp-token',
          label: r.timestamp_trust === 'unanchored'
            ? 'RFC 3161 timestamp (token intact; TSA unanchored, time not trusted)'
            : 'RFC 3161 timestamp',
          ok: r.timestamp_ok,
        },
        { id: 'log-inclusion', label: 'Merkle log inclusion', ok: logInclusionOk(r) },
      ]
    : [];
  const headline = r && checks.length > 0 ? integrityHeadline(r, checks, captureIncomplete) : null;
  const reasons = new Map(r && verified ? buildTrustChecks(r).map(c => [c.id, c.reason]) : []);

  return (
    <section aria-label="Seal verification" className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
      <header className="flex items-center justify-between gap-3 flex-wrap">
        <div>
          <h3 className="text-xs font-medium text-[var(--color-text)]">Seal verification</h3>
          <p className="text-[10px] text-[var(--color-text-faint)] font-mono mt-0.5">
            nova verify — signature, timestamp and transparency-log inclusion
          </p>
        </div>
        <Button ref={verifyButton} size="sm" onClick={run} pending={state.busy}>
          {r ? 'Verify again' : 'Verify seal'}
        </Button>
      </header>
      {captureIncomplete && (
        <p className="text-xs text-[var(--color-status-pending)]" data-testid="integrity-capture-incomplete">
          <strong>Capture incomplete.</strong> The capture stopped before it wrote the final manifest, so{' '}
          <code className="font-mono">nova validate</code> fails this capsule. A seal check covers only the files
          that were written; no result below makes this a complete or verified capsule.
        </p>
      )}
      <div aria-live="polite">
        {state.busy && <Loading />}
        {state.error && <ErrorBox message={state.error} onRetry={run} />}
        {!state.busy && !state.error && !r && (
          <p className="text-xs text-[var(--color-text-muted)]">Not verified in this session.</p>
        )}
        {r && !r.sealed && (
          <p
            className={clsx('text-xs', r.tampered || r.inconsistent ? 'text-[var(--color-status-failure)]' : 'text-[var(--color-text-muted)]')}
            data-testid="integrity-verdict"
          >
            <strong>{`${MISSING_SEAL_WORDS[missingSeal(r)]}.`}</strong> {r.message ?? 'This capsule carries no seal, so there is nothing to verify.'}
          </p>
        )}
        {r && r.sealed && !verified && r.configured === false && (
          <p className="text-xs text-[var(--color-text-muted)]" data-testid="integrity-verdict">
            <strong>Sealed, but not verifiable here.</strong> {r.message}
          </p>
        )}
        {checks.length > 0 && (
          <div className="space-y-2">
            <p
              data-testid="integrity-verdict"
              data-headline={headline?.kind}
              className={clsx(
                'text-xs font-medium',
                headline?.kind === 'verified' || headline?.kind === 'partial'
                  ? 'text-[var(--color-status-success)]'
                  : headline?.kind === 'failed'
                    ? 'text-[var(--color-status-failure)]'
                    : headline?.kind === 'capture-incomplete'
                      ? 'text-[var(--color-status-pending)]'
                      : 'text-[var(--color-text-muted)]',
              )}
            >
              {headline?.text}
            </p>
            {r?.configured === false && (
              <p className="text-[10px] text-[var(--color-text-faint)]" data-testid="integrity-scope">
                Verified from the capsule alone: no novaseal.yaml on this host, so no local
                Merkle log and no operator trust anchors were consulted.
              </p>
            )}
            <ul className="space-y-1">
              {checks.map(c => (
                <li key={c.id} data-testid={`integrity-summary-${c.id}`} className="flex items-center gap-2 flex-wrap text-xs">
                  <StatusPill status={c.ok == null ? 'unknown' : c.ok ? 'passed' : 'failed'} variant="dot" />
                  <span>{c.label}</span>
                  <span className="text-[var(--color-text-faint)]">{c.ok == null ? 'not checked' : c.ok ? 'ok' : 'failed'}</span>
                  {c.ok == null && c.id && (
                    <span className="w-full pl-4 text-[10px] text-[var(--color-text-faint)]">{reasons.get(c.id)}</span>
                  )}
                </li>
              ))}
            </ul>
            {r?.errors && r.errors.length > 0 && (
              <ul className="list-disc pl-5 text-[10px] text-[var(--color-status-failure)]">
                {r.errors.map(e => <li key={e}>{e}</li>)}
              </ul>
            )}
          </div>
        )}
      </div>
      {/* Outside the live region: the per-check list is read on demand, not announced. */}
      {r && <TrustChecks result={r} runId={runId} capsulePath={capsulePath} captureIncomplete={captureIncomplete} />}
    </section>
  );
}

interface Edge { source_run_id?: string; target_run_id?: string; edge_type?: string; seal_invalid?: boolean }

export function LineageNeighbours({
  runId,
  onOpen,
  onCompareTo,
  load = api.runSpoolLineage,
}: {
  runId: string;
  onOpen: (runId: string) => void;
  onCompareTo?: (ids: string[]) => void;
  load?: (runId: string) => Promise<{ edges: Array<Record<string, unknown>>; count: number; skipped_lines?: number; seal_status?: string; seal_reason?: string }>;
}) {
  const [state, setState] = useState<{ loading: boolean; edges: Edge[] | null; error: string | null; skipped?: number; seal?: { seal_status?: string; seal_reason?: string } }>({
    loading: true, edges: null, error: null,
  });
  const [tick, setTick] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setState({ loading: true, edges: null, error: null });
    load(runId)
      .then(r => { if (!cancelled) setState({ loading: false, edges: r.edges as Edge[], error: null, skipped: r.skipped_lines, seal: r }); })
      .catch(e => { if (!cancelled) setState({ loading: false, edges: null, error: readFailureText(e) }); });
    return () => { cancelled = true; };
  }, [runId, load, tick]);

  return (
    <section aria-label="Lineage neighbours" className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
      <header>
        <h3 className="text-xs font-medium text-[var(--color-text)]">Lineage neighbours</h3>
        <p className="text-[10px] text-[var(--color-text-faint)] font-mono mt-0.5">
          {novaCommand('nova run lineage', { args: [runId] })}
        </p>
      </header>
      {state.loading && <Loading />}
      {state.error && <LoadError what="the lineage of this run" error={state.error} onRetry={() => setTick(t => t + 1)} />}
      <SealStatusNotice source={state.seal} />
      <SkippedLineageNote count={state.skipped} />
      {state.edges && state.edges.length === 0 && (
        <EmptyState
          variant="inline"
          message={state.skipped ? 'No lineage edges to show for this run.' : 'No lineage edges recorded for this run.'}
          hint="Edges are written by distributed (parent/worker) capsules and spool lineage."
        />
      )}
      {state.edges && state.edges.length > 0 && (
        <ul className="divide-y divide-[var(--color-border)]">
          {state.edges.map((e, i) => {
            const outgoing = e.source_run_id === runId;
            const other = (outgoing ? e.target_run_id : e.source_run_id) ?? '';
            return (
              <li key={`${other}-${e.edge_type}-${i}`} className="flex items-center gap-2 py-1.5 text-xs min-w-0">
                <span className="shrink-0 text-2xs font-mono uppercase text-[var(--color-text-faint)] w-16">
                  {outgoing ? 'to →' : '← from'}
                </span>
                <span className="shrink-0 text-2xs font-mono px-1.5 py-px rounded bg-[var(--color-bg-sunken)] border border-[var(--color-border)]">
                  {e.edge_type ?? 'contains'}
                </span>
                {e.seal_invalid && <SealInvalidBadge label="edge: seal invalid" />}
                <button
                  type="button"
                  disabled={!other}
                  onClick={() => onOpen(other)}
                  className="font-mono truncate text-[var(--color-accent)] hover:underline disabled:text-[var(--color-text-faint)] disabled:no-underline"
                  title={`Open ${other}`}
                >
                  {other || '(unknown run)'}
                </button>
                {onCompareTo && other && (
                  <Button size="sm" variant="ghost" className="ml-auto shrink-0" onClick={() => onCompareTo([runId, other])}>
                    Compare
                  </Button>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
