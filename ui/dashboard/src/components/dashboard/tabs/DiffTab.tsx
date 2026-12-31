import { lazy, Suspense, useState, useEffect, useCallback, useMemo, useRef, type ComponentProps, type RefObject } from 'react';
import { clsx } from 'clsx';
import { api } from '../../../lib/api';
import { askWhenFree } from '../../../lib/askWhenFree';
import type { RunSummary, FullCapsule } from '../../../lib/api';
import type { DiffReport } from '../../../lib/fixtures';
import { DiffSection } from '../../replay/ReplayViewer';
import TraceDiffGraph from '../../diff/TraceDiffGraph';
import AlignedDiffView from '../../diff/AlignedDiffView';
import PartNotice from '../../ui/PartNotice';
import LoadError from '../../ui/LoadError';
import { readFailureText } from '../../../lib/capabilityState';
import Button from '../../ui/primitives/Button';
import { DIFF_PAGE_ITEMS, MAX_PAGE_ITEMS, joinDiffPages, joinRunPages, nextOffset, pageOf } from '../../../lib/diffPage';
import { focusEventsViewWhenShown } from '../../replay/ReplayProvenance';
import type { OpenInvestigation } from '../../diff/RecordLink';
import {
  approximateStreamsOf,
  buildAlignedComparison,
  comparisonVerdict,
  describeDivergence,
  describePart,
  EARLIER_DIVERGENCE_NOTE,
  mayHaveDivergedEarlier,
  type ComparisonVerdictKind,
} from '../../diff/alignedComparison';
import { ErrorBox, Loading } from '../helpers';
import { runLabel } from '../../../lib/runUtils';
import RunName from '../../ui/RunName';
import { SuggestInput } from '../../ui/SuggestInput';
import { FIELD_EDGE } from '../../../lib/fieldClass';
import { forgetDiffPair, recallDiffPair, rememberDiffPair, useDiffPairUrl, type DiffPair } from '../../../lib/diffUrlState';
import { currentSignIn } from '../../../lib/signOutMemory';
import { notifyUrlStateChanged, useUrlState, writeUrlParams } from '../../../lib/useUrlState';
import MultiAlignedTable from '../../diff/MultiAlignedTable';
import TimelineView from '../../diff/TimelineView';
import { isRefusal, refusalText } from '../../../lib/freshness';
import { classifyRunLookupError } from '../../../lib/investigationContext';
import { shortId } from '../../../lib/shortId';
import OperationStatus from '@/components/ui/OperationStatus';

/**
 * What a failed `/api/diff` request is shown as (issue #270). Only the
 * HTTP status decides: a 401 or 403 reads "Access refused (<server reason>)", a 404
 * says a run was not found, anything else passes the server's message through. A
 * failure is never shown as an empty run list, an empty diff or "no differences".
 */
export function diffFailureMessage(e: unknown, what: string): string {
  const { kind, detail } = classifyRunLookupError(e);
  if (kind === 'denied') return refusalText(detail, what);
  if (kind === 'not-found') {
    return `Not found: a run in this comparison is not in the store (the ID may be stale or the capsule deleted), so nothing was compared. ${detail}`;
  }
  return detail;
}

const CALL_LISTS = ['model_calls', 'tool_calls'] as const;
const CHANGED_BETWEEN_PAGES = 'A run changed since this comparison was read, so its next part does not belong to what is shown. Compare the runs again.';

/** The next page of a comparison, added to the pages already held. */
async function nextDiffPage(raw: unknown, runA: string, runB: string, wanted: () => boolean): Promise<unknown> {
  const offset = nextOffset(raw, CALL_LISTS);
  if (offset === null) return raw;
  const joined = joinDiffPages(raw, await askWhenFree(() => api.diff(runA, runB, offset), wanted));
  if (!joined) throw new Error(CHANGED_BETWEEN_PAGES);
  return joined;
}

/** The next page of a run's records, when one of `lists` goes on; else the run as held. */
async function nextRunPage(capsule: FullCapsule, id: string, lists: readonly string[]): Promise<FullCapsule> {
  const offset = nextOffset(capsule, lists);
  if (offset === null) return capsule;
  const joined = joinRunPages(capsule, await api.getRun(id, { limit: DIFF_PAGE_ITEMS, offset }));
  if (!joined) throw new Error(`Run ${id} changed since its records were read. Compare the runs again.`);
  return joined;
}

/** Lines of a run's `trace.jsonl` the server left out of its records. */
function unreadTraceLines(capsule: FullCapsule): number {
  return capsule.unparsed_lines?.['trace.jsonl'] ?? 0;
}

/** Moves the focus to `target` when a notice leaves with the button that had it. */
function useFocusAfter(shown: boolean, target: RefObject<HTMLElement | null>) {
  const before = useRef(shown);
  useEffect(() => {
    const left = before.current && !shown;
    before.current = shown;
    if (left && document.activeElement === document.body) target.current?.focus({ preventScroll: true });
  }, [shown, target]);
}

function spansLoaded(side: 'A' | 'B', capsule: FullCapsule): string {
  const loaded = capsule.trace.length;
  const total = Math.max(loaded, capsule.page?.totals.trace ?? 0);
  return `run ${side} has ${loaded.toLocaleString('en-US')} of ${total.toLocaleString('en-US')} spans loaded`;
}

function ExitDot({ exitCode }: { exitCode: number | null }) {
  const ok = exitCode === 0 || exitCode === null;
  const label = !ok ? 'failed' : exitCode === 0 ? 'succeeded' : 'no exit code';
  // Round or square, so the outcome does not rest on colour alone.
  return <span role="img" aria-label={label} title={label} className={clsx('inline-block w-2 h-2 shrink-0', ok ? 'rounded-full bg-[var(--color-status-success)]' : 'bg-[var(--color-status-failure)]')} />;
}

function suggestPairs(runs: RunSummary[]): Array<[RunSummary, RunSummary]> {
  const pairs: Array<[RunSummary, RunSummary]> = [];
  const used = new Set<string>();
  const groups = new Map<string, RunSummary[]>();
  for (const r of runs) {
    const pyArg = [...r.command].reverse().find(a => a.endsWith('.py')) ?? '';
    const parts = pyArg.split('/');
    const key = parts.length >= 2 ? parts[parts.length - 2] : pyArg;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key)!.push(r);
  }
  for (const [, group] of groups) {
    if (group.length >= 2) {
      const [x, y] = group;
      if (!used.has(x.run_id) && !used.has(y.run_id)) {
        pairs.push([x, y]);
        used.add(x.run_id);
        used.add(y.run_id);
      }
    }
    if (pairs.length >= 3) break;
  }
  if (pairs.length === 0 && runs.length >= 2) pairs.push([runs[0], runs[1]]);
  return pairs;
}

type RawModelPair = {
  changed?: boolean; added?: boolean; removed?: boolean;
  request_changed?: boolean; response_changed?: boolean; provider_changed?: boolean;
  params_changed?: boolean; changed_params?: string[];
  content_changed?: boolean; content_not_comparable?: string;
  model_call_id_a?: string; model_call_id_b?: string;
};
type ModelChange = { field: string; before: string; after: string; severity: string };

/** What changed in one aligned model-call pair, from the server's booleans (no content). */
function modelPairChanges(p: RawModelPair): ModelChange[] {
  const mark = (field: string, severity = 'major'): ModelChange =>
    ({ field, before: 'run A', after: 'run B', severity });
  if (p.added) return [{ field: 'call added', before: '—', after: 'present in run B', severity: 'major' }];
  if (p.removed) return [{ field: 'call removed', before: 'present in run A', after: '—', severity: 'major' }];
  const out: ModelChange[] = [];
  if (p.provider_changed) out.push(mark('provider'));
  if (p.request_changed && !p.provider_changed && !p.params_changed) out.push(mark('request'));
  for (const name of p.changed_params ?? []) out.push(mark(`param ${name}`, 'minor'));
  if (p.response_changed) out.push(mark('response'));
  if (p.content_changed) out.push(mark('content'));
  if (out.length === 0 && p.changed) out.push(mark('call'));
  return out;
}

/**
 * Shape the `/api/diff` response for the diff view.
 *
 * Counts come from the server's canonical `summary` / `sections` — the same verdict
 * `nova diff --assert-no-regressions` uses — when present. Model-call pairs carry
 * booleans (`changed`, `added`, `removed`, `request_changed`, `response_changed`,
 * …), never a `changes` array: reading one reported every model-call change, and
 * every added or removed call, as nothing (review frontend-dashboard-02).
 */
export function adaptDiffReport(raw: unknown): DiffReport {
  const wrapper = (raw as Record<string, unknown>) ?? {};
  const r = ((wrapper.report as Record<string, unknown> | undefined) ?? wrapper) as Record<string, unknown>;
  const envChanges = (r.env_changes as Array<{ field: string; before: unknown; after: unknown; severity?: string }>) ?? [];
  const modelPairs = (r.model_call_pairs as RawModelPair[]) ?? [];
  type RawToolPair = { changed?: boolean; added?: boolean; removed?: boolean; result_changed?: boolean; tool_name?: string; tool_call_id_a?: string; tool_call_id_b?: string };
  const toolPairs = (r.tool_call_pairs as RawToolPair[]) ?? [];
  const outChanges = (r.output_changes as Array<{ path: string; before_hash: string | null; after_hash: string | null; severity?: string }>) ?? [];

  const modelChanged = modelPairs.filter(p => p.changed).length;
  const modelAdded = modelPairs.filter(p => p.added).length;
  const modelRemoved = modelPairs.filter(p => p.removed).length;
  // The pairs may be one page of a long comparison: then only the server can count.
  const toolChanged = toolPairs.filter(p => p.changed).length;
  const toolAdded = toolPairs.filter(p => p.added).length;
  const toolRemoved = toolPairs.filter(p => p.removed).length;
  const derived = {
    changed: envChanges.length + modelChanged + toolChanged + outChanges.length,
    added: modelAdded + toolAdded,
    removed: modelRemoved + toolRemoved,
  };
  const canonical = wrapper.summary as { changed?: number; added?: number; removed?: number } | undefined;
  const summary = canonical && typeof canonical.changed === 'number'
    ? { changed: canonical.changed, added: canonical.added ?? 0, removed: canonical.removed ?? 0 }
    : derived;
  const approximate = approximateStreamsOf(wrapper.approximate_alignment ?? r.approximate_alignment);
  const sections = (wrapper.sections as Record<string, Record<string, number>> | undefined) ?? {};
  const sectionCounts = sections.model_calls;
  const totals = pageOf(wrapper)?.totals;
  // Notes on what was not compared, copied as sent; absent ones stay absent.
  const notes = Object.fromEntries(
    (['records_not_captured', 'request_settings_not_compared', 'request_settings_other_key'] as const)
      .flatMap(key => { const value = wrapper[key] ?? r[key]; return value ? [[key, value]] : []; }),
  ) as Pick<DiffReport, 'records_not_captured' | 'request_settings_not_compared' | 'request_settings_other_key'>;

  return {
    schema_version: '0.1.0',
    run_a_id: String(r.run_a_id ?? wrapper.run_a_id ?? ''),
    run_b_id: String(r.run_b_id ?? wrapper.run_b_id ?? ''),
    summary,
    ...(approximate.length > 0 ? { approximate_alignment: approximate } : {}),
    ...(totals && nextOffset(wrapper, CALL_LISTS) !== null && typeof wrapper.content_not_comparable === 'number'
      ? { not_compared_total: wrapper.content_not_comparable } : {}),
    ...notes,
    sections: {
      environment: { changes: envChanges.map(c => ({ field: c.field, before: c.before, after: c.after, severity: c.severity ?? 'minor' })) },
      model_calls: {
        aligned: sectionCounts?.aligned ?? modelPairs.filter(p => !p.added && !p.removed).length,
        changed: sectionCounts?.changed ?? modelChanged,
        added: sectionCounts?.added ?? modelAdded,
        removed: sectionCounts?.removed ?? modelRemoved,
        pairs: modelPairs.map((p, i) => ({
          index: i,
          a_call_id: p.model_call_id_a ?? '',
          b_call_id: p.model_call_id_b ?? '',
          changes: modelPairChanges(p),
          ...(p.content_not_comparable ? { not_compared: p.content_not_comparable } : {}),
        })),
        ...(totals ? { pairs_total: totals.model_calls } : {}),
      },
      tool_calls: {
        aligned: sections.tool_calls?.aligned ?? toolPairs.filter(p => !p.added && !p.removed).length,
        changed: sections.tool_calls?.changed ?? toolChanged,
        added: sections.tool_calls?.added ?? toolAdded,
        removed: sections.tool_calls?.removed ?? toolRemoved,
        pairs: toolPairs,
        ...(totals ? { pairs_total: totals.tool_calls } : {}),
      },
      outputs: { changes: outChanges },
    },
  };
}

interface MultiDiffResult {
  runId: string;
  report: DiffReport | null;
  /** The raw `/api/diff` response: the card's verdict and first divergence read it. */
  raw: unknown;
  error: string | null;
  busy: boolean;
  expanded: boolean;
}

// ---- component ----

/** Columns beyond this stop being readable; more runs keep the cards. */
const MAX_TABLE_RUNS = 5;

function DiffView({ initialIds, onOpenInvestigation }: {
  initialIds?: string[];
  /** Opens a run or event as a new history entry, so Back returns to the comparison. */
  onOpenInvestigation?: OpenInvestigation;
} = {}) {
  const openFromDiff = useMemo<OpenInvestigation | undefined>(() => onOpenInvestigation && ((target, ctx) => {
    onOpenInvestigation(target, ctx);
    if (target === 'events') focusEventsViewWhenShown(document.activeElement);
  }), [onOpenInvestigation]);
  // A/B live in the URL (?run_a=&run_b=, ids only) so the pair is linkable and Back/Forward work.
  const [pair, setPair] = useDiffPairUrl();
  const a = pair.a;
  const b = pair.b;
  const pairRef = useRef(pair);
  pairRef.current = pair;
  const setA = useCallback((v: string | ((prev: string) => string)) => {
    const next = typeof v === 'function' ? v(pairRef.current.a) : v;
    pairRef.current = { ...pairRef.current, a: next };
    setPair(pairRef.current);
  }, [setPair]);
  const setB = useCallback((v: string) => {
    pairRef.current = { ...pairRef.current, b: v };
    setPair(pairRef.current);
  }, [setPair]);
  // A committed choice of both runs (suggested pair, swap) is one history entry.
  const setBoth = useCallback((nextA: string, nextB: string) => {
    pairRef.current = { a: nextA, b: nextB };
    setPair(pairRef.current, { push: true });
  }, [setPair]);
  // The pair the on-screen report belongs to, so Back/Forward cannot leave a stale report.
  const [shownPair, setShownPair] = useState<{ a: string; b: string } | null>(null);
  const [report, setReport] = useState<DiffReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [runs, setRuns] = useState<RunSummary[] | null>(null);
  // Why the run list could not be loaded (#270): shown instead of an empty picker.
  const [runsError, setRunsError] = useState<string | null>(null);
  const [runsTick, setRunsTick] = useState(0);
  const [capsuleA, setCapsuleA] = useState<FullCapsule | null>(null);
  const [capsuleB, setCapsuleB] = useState<FullCapsule | null>(null);
  const [traceExpanded, setTraceExpanded] = useState(false);
  // Why a run's records are missing beside a comparison that was answered.
  const [recordsNotice, setRecordsNotice] = useState<string | null>(null);
  const [runSearch, setRunSearch] = useState('');
  const [autoRun, setAutoRun] = useState(false);
  const didAutoRunRef = useRef(false);
  const [multiResults, setMultiResults] = useState<MultiDiffResult[] | null>(null);
  // The baseline the N-run cards were computed against; the A field may change after.
  const [multiBaseline, setMultiBaseline] = useState('');
  // The raw `/api/diff` response, for the aligned A/B view (issue #270). It is shown
  // only beside `report`, so every place that clears `report` hides it too.
  const [rawDiff, setRawDiff] = useState<unknown>(null);
  // The first answer of the comparison shown: it stays while further pages are added.
  const [firstAnswer, setFirstAnswer] = useState<unknown>(null);
  // A further page is being read, and why the last one could not be.
  const [loadingPart, setLoadingPart] = useState<'calls' | 'trace' | null>(null);
  const [partError, setPartError] = useState<{ of: 'calls' | 'trace'; text: string } | null>(null);
  const traceToggle = useRef<HTMLButtonElement>(null);
  // What is on screen now, so that a page nobody waits for any more is dropped.
  const reportRef = useRef(report);
  reportRef.current = report;
  const partRun = useRef(0);
  useEffect(() => () => { partRun.current += 1; }, []);
  const runDiffers = useMemo(() => rawDiff != null && buildAlignedComparison(rawDiff).hasChanges, [rawDiff]);

  // Back on this tab: run the last comparison again. Only its two ids were kept,
  // so what is shown is what the server answers now.
  useEffect(() => {
    const stored = recallDiffPair();
    if (initialIds?.length) return;
    // Without ids handed in, a pair in the URL is a view being returned to (Back
    // from a run): ask for it again. It wins over the last session's pair.
    if (pairRef.current.a && pairRef.current.b) { setAutoRun(true); return; }
    if (!stored || pairRef.current.a || pairRef.current.b) return;
    setA(stored.a);
    setB(stored.b);
    setAutoRun(true);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // `held` are records already on screen (a swap would read them again otherwise).
  const runDiff = useCallback(async (runA: string, runB: string, held: Record<string, FullCapsule | null> = {}) => {
    setError(null); setBusy(true); setReport(null);
    setCapsuleA(null); setCapsuleB(null); setTraceExpanded(false);
    setRawDiff(null); setFirstAnswer(null); setRecordsNotice(null);
    partRun.current += 1; setLoadingPart(null); setPartError(null);
    const askedIn = currentSignIn();
    try {
      const r = await api.diff(runA, runB);
      // Each run's records can be tens of megabytes (#270): asked for only once
      // the comparison is answered (a refused one needs none), one run at a
      // time, once per run.
      const refused: string[] = [];
      const records = async (id: string) => held[id] ?? await api.getRun(id, { limit: DIFF_PAGE_ITEMS }).catch((e: unknown) => {
        const { status, detail } = classifyRunLookupError(e);
        // Too large for the server, or changed while it was read: both say so.
        if (status === 413 || status === 409) refused.push(`Run ${id}: ${detail}`);
        return null;
      });
      const ca = await records(runA);
      const cb = runB === runA ? ca : await records(runB);
      const notice = refused.length ? refused.join(' ') : null;
      setRecordsNotice(notice);
      const adapted = adaptDiffReport(r);
      setReport(adapted);
      setShownPair({ a: runA, b: runB });
      setRawDiff(r);
      setFirstAnswer(r);
      if (ca) setCapsuleA(ca);
      if (cb) setCapsuleB(cb);
      if (askedIn === currentSignIn()) rememberDiffPair({ a: runA, b: runB });
    } catch (e) {
      // The report, aligned view and capsules were cleared above, so a refusal or a
      // missing run is shown alone, never next to a diff or a verdict.
      setError(diffFailureMessage(e, 'both runs'));
      forgetDiffPair();
    } finally { setBusy(false); }
  }, []);

  // Reads further pages of what is shown, one request at a time. `calls` reads one
  // page of the comparison and of each run's records; `trace` reads both runs to
  // the end of their traces, since part of a trace cannot be compared.
  const loadPart = useCallback(async (what: 'calls' | 'trace') => {
    const asked = report;
    if (!asked || !shownPair) return;
    const mine = ++partRun.current;
    const wanted = () => partRun.current === mine && reportRef.current === asked;
    setLoadingPart(what); setPartError(null);
    try {
      let raw = rawDiff;
      if (what === 'calls') {
        raw = await nextDiffPage(rawDiff, shownPair.a, shownPair.b, wanted);
        if (!wanted()) return;
      }
      let failure: string | null = null;
      const lists = what === 'calls' ? CALL_LISTS : ['trace'];
      const read = async (held: FullCapsule | null, id: string) => {
        let capsule = held;
        try {
          while (capsule && wanted()) {
            const next = await nextRunPage(capsule, id, lists);
            if (next === capsule) break;
            capsule = next;
            if (what === 'calls') break;
          }
        } catch (e) {
          if (isRefusal(e)) throw e;
          failure = `Run ${id}: ${classifyRunLookupError(e).detail}`;
        }
        return capsule;
      };
      const nextA = await read(capsuleA, shownPair.a);
      const nextB = shownPair.a === shownPair.b ? nextA : await read(capsuleB, shownPair.b);
      if (!wanted()) return;
      setCapsuleA(nextA);
      setCapsuleB(nextB);
      setPartError(failure === null ? null : { of: what, text: failure });
      // The button that asked for the spans leaves once they are all here.
      if (what === 'trace' && failure === null && document.activeElement?.closest('[data-testid="trace-part"]')) {
        traceToggle.current?.focus({ preventScroll: true });
      }
      if (raw !== rawDiff) {
        setRawDiff(raw);
        setReport(adaptDiffReport(raw));
      }
    } catch (e) {
      if (!wanted()) return;
      if (isRefusal(e)) {
        // The pages shown so far may no longer be read either: the refusal stands alone.
        setReport(null); setRawDiff(null); setFirstAnswer(null); setRecordsNotice(null);
        setCapsuleA(null); setCapsuleB(null);
        setError(diffFailureMessage(e, 'both runs'));
      } else setPartError({ of: what, text: diffFailureMessage(e, 'both runs') });
    } finally {
      if (partRun.current === mine) setLoadingPart(null);
    }
  }, [report, shownPair, rawDiff, capsuleA, capsuleB]);

  // Counts the N-run comparisons started or dismissed, so that a superseded one
  // sends no further request and writes no result.
  const multiRunRef = useRef(0);
  const [multiPart, setMultiPart] = useState<{ loading: boolean; error: string | null }>({ loading: false, error: null });
  const dropMultiRun = useCallback(() => {
    multiRunRef.current += 1;
    setMultiPart({ loading: false, error: null });
    setMultiResults(null);
  }, []);
  useEffect(() => () => { multiRunRef.current += 1; }, []);

  // One comparison at a time: a server limits how many it answers at once (#270).
  const runMultiDiff = useCallback(async (baseline: string, comparisons: string[]) => {
    const mine = ++multiRunRef.current;
    const wanted = () => multiRunRef.current === mine;
    setMultiPart({ loading: false, error: null });
    setMultiBaseline(baseline);
    setMultiResults(comparisons.map(id => ({
      runId: id, report: null, raw: null, error: null, busy: true, expanded: true,
    })));
    for (const [index, cId] of comparisons.entries()) {
      if (!wanted()) return;
      let done: Partial<MultiDiffResult>;
      try {
        // The cards show no run records, so none are asked for.
        const r = await askWhenFree(() => api.diff(baseline, cId), wanted);
        done = { report: adaptDiffReport(r), raw: r };
      } catch (e) {
        done = { error: diffFailureMessage(e, 'both runs') };
      }
      if (!wanted()) return;
      setMultiResults(prev => prev?.map((item, i) => (i === index ? { ...item, ...done, busy: false } : item)) ?? null);
    }
  }, []);

  // The next page of every several-run comparison that is shown in part.
  const loadMultiPart = useCallback(async () => {
    const mine = multiRunRef.current;
    const wanted = () => multiRunRef.current === mine;
    setMultiPart({ loading: true, error: null });
    const failed: string[] = [];
    for (const [index, m] of (multiResults ?? []).entries()) {
      if (!wanted()) break;
      if (nextOffset(m.raw, CALL_LISTS) === null) continue;
      try {
        const raw = await nextDiffPage(m.raw, multiBaseline, m.runId, wanted);
        if (!wanted()) break;
        setMultiResults(prev => prev?.map((item, i) => (i === index ? { ...item, raw, report: adaptDiffReport(raw) } : item)) ?? null);
      } catch (e) {
        if (isRefusal(e) && wanted()) {
          const refusal = { raw: null, report: null, error: diffFailureMessage(e, 'both runs') };
          setMultiResults(prev => prev?.map((item, i) => (i === index ? { ...item, ...refusal } : item)) ?? null);
        } else failed.push(`Run ${index + 2}: ${diffFailureMessage(e, 'both runs')}`);
      }
    }
    if (wanted()) setMultiPart({ loading: false, error: failed.length > 0 ? failed.join(' ') : null });
  }, [multiResults, multiBaseline]);

  useEffect(() => {
    dropMultiRun();
    setRunsError(null);
    api.listRuns().then(r => {
      const sorted = [...r.runs].sort((x, y) => (y.created_at ?? '').localeCompare(x.created_at ?? ''));
      setRuns(sorted);
      if (initialIds && initialIds.length >= 2) {
        const [first, ...rest] = initialIds;
        if (rest.length === 1) {
          setA(first);
          setB(rest[0]);
          setAutoRun(true);
        } else {
          runMultiDiff(first, rest);
        }
      } else {
        setA(prev => {
          if (prev) return prev;
          const pairs = suggestPairs(sorted);
          if (pairs.length > 0) setTimeout(() => setB(pairs[0][1].run_id), 0);
          return pairs.length > 0 ? pairs[0][0].run_id : (sorted[0]?.run_id ?? '');
        });
      }
    }).catch((e: unknown) => {
      // A refused, expired or failed list load is said, never left as an empty
      // picker (#270). A refusal also drops a list loaded before it.
      // A 404 here is not "a run in this comparison", so the run wording is not used.
      if (classifyRunLookupError(e).kind === 'denied') setRuns(null);
      setRunsError(readFailureText(e));
    });
  // Re-run when the set of IDs changes (join gives a stable string key), or on Retry
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialIds?.join(','), runMultiDiff, runsTick]);

  // Auto-fire the diff once both values are settled and autoRun is armed
  useEffect(() => {
    if (autoRun && a && b && !busy && !didAutoRunRef.current) {
      didAutoRunRef.current = true;
      setAutoRun(false);
      runDiff(a, b);
    }
  }, [autoRun, a, b, busy, runDiff]);

  // From several runs to a pair: one history entry, so Back returns to the runs.
  const leaveMulti = useCallback((next: DiffPair) => {
    dropMultiRun();
    pairRef.current = next;
    setPair(next, { push: true, endsRunList: true });
    notifyUrlStateChanged();
  }, [dropMultiRun, setPair]);

  const openPair = useCallback((runId: string) => {
    leaveMulti({ a: multiBaseline, b: runId });
    // The button leaves with the view; focus stays in the page (#280).
    document.getElementById('main-content')?.focus({ preventScroll: true });
    runDiff(multiBaseline, runId);
  }, [leaveMulti, multiBaseline, runDiff]);

  const onQuery = useCallback(async (e: React.FormEvent) => {
    e.preventDefault();
    // A pair asked for by hand replaces the several-run view and its address.
    if (multiResults) leaveMulti({ a, b });
    runDiff(a, b);
  }, [a, b, multiResults, leaveMulti, runDiff]);

  // The answers as the table reads them.
  const multiRuns = useMemo(() => (multiResults ?? []).map(m => ({
    runId: m.runId,
    busy: m.busy,
    comparison: m.raw != null ? buildAlignedComparison(m.raw, { runA: multiBaseline, runB: m.runId }) : null,
  })), [multiResults, multiBaseline]);

  const multiParts = multiRuns.flatMap((run, i) => (run.comparison?.part ? [`run ${i + 2}: ${describePart(run.comparison.part)}`] : []));
  // As many records of the baseline as pairs are loaded, within what one page may hold.
  const multiLoaded = Math.min(MAX_PAGE_ITEMS, Math.max(DIFF_PAGE_ITEMS, ...(multiResults ?? []).map(m => {
    const page = pageOf(m.raw);
    return page ? page.offset + page.limit : 0;
  })));
  const multiView = useRef<HTMLParagraphElement>(null);
  useFocusAfter(multiParts.length > 0, multiView);
  // Every pair is loaded, but reading a run's records failed on the way.
  const recordsPart = report !== null && nextOffset(rawDiff, CALL_LISTS) === null
    && [capsuleA, capsuleB].some(c => nextOffset(c, CALL_LISTS) !== null);
  const pairView = useRef<HTMLDivElement>(null);
  useFocusAfter(recordsPart, pairView);
  const busyMulti = multiResults?.some(m => m.busy) ?? false;

  // Swap A and B. With a comparison on screen it is re-run the other way round,
  // so the view never shows A→B results under B→A labels.
  const swapRuns = useCallback(() => {
    const nextA = b;
    const nextB = a;
    setBoth(nextA, nextB);
    setError(null);
    if (report && nextA && nextB) {
      runDiff(nextA, nextB, { [a]: capsuleA, [b]: capsuleB });
      return;
    }
    setReport(null);
    forgetDiffPair();
  }, [a, b, report, capsuleA, capsuleB, runDiff, setBoth]);

  // Back/Forward (or any URL change) to a different pair drops the report of the old one.
  useEffect(() => {
    if (!report || !shownPair) return;
    if (shownPair.a === a && shownPair.b === b) return;
    setReport(null);
    setRawDiff(null);
    setCapsuleA(null);
    setCapsuleB(null);
    setError(null);
    forgetDiffPair();
  }, [a, b, report, shownPair]);

  const pairs = runs ? suggestPairs(runs) : [];
  const recent = runs
    ? runs.filter(r => {
        const q = runSearch.trim().toLowerCase();
        if (!q) return true;
        return r.run_id.toLowerCase().includes(q) || runLabel(r).toLowerCase().includes(q);
      }).slice(0, 20)
    : [];

  return (
    <div className="space-y-4">
      {/* N-run multi-diff view — shown when 3+ runs are pushed in from RunsTab */}
      {multiResults && (
        <div className="space-y-3">
          <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 flex items-center justify-between gap-4 flex-wrap">
            <div>
              <p ref={multiView} tabIndex={-1} className="text-xs font-semibold text-[var(--color-text-muted)] uppercase tracking-wider mb-0.5">
                N-run comparison — {multiResults.length + 1} runs
              </p>
              <p className="text-[10px] font-mono text-[var(--color-text-faint)]">
                Baseline: <code className="text-[var(--color-accent)]">{shortId(multiBaseline, 16)}</code>
                {' · '}{multiResults.length} run{multiResults.length !== 1 ? 's' : ''} compared against it
              </p>
            </div>
            <button
              type="button"
              onClick={() => {
                leaveMulti({ a: multiBaseline, b: '' });
                // The button leaves with the view; focus stays in the page (#280).
                document.getElementById('main-content')?.focus({ preventScroll: true });
              }}
              className="shrink-0 text-[10px] font-mono text-[var(--color-text-faint)] hover:text-[var(--color-text)] border border-[var(--color-border)] rounded px-2 py-1"
            >
              <span aria-hidden="true">←</span> 2-run mode
            </button>
          </div>
          <p role="status" className="sr-only">
            {`${multiResults.filter(m => m.report).length} of ${multiResults.length} runs compared with the baseline.`}
            {multiResults.some(m => m.error) && ` ${multiResults.filter(m => m.error).length} could not be compared.`}
            {multiParts.length > 0 ? ` Only part of the calls is shown: ${multiParts.join('; ')}.` : multiLoaded > DIFF_PAGE_ITEMS && ' All calls shown.'}
          </p>
          {multiParts.length > 0 && (
            <PartNotice
              shown={`Only part of the calls is shown (${multiParts.join('; ')}).`}
              more={busyMulti ? undefined : { ...multiPart, load: () => void loadMultiPart() }}
            >
              Each run&apos;s verdict, counts and first divergence are of its whole comparison.
            </PartNotice>
          )}
          {multiResults.length >= 2 && multiResults.length <= MAX_TABLE_RUNS - 1 ? (
            <>
              <MultiAlignedTable key={multiBaseline} baseline={multiBaseline} runs={multiRuns} onOpenPair={openPair} onOpenInvestigation={openFromDiff} />
              <TimelineView
                // More pairs need more of the baseline's records: they are read when it is opened again.
                key={`time ${multiBaseline} ${multiLoaded}`}
                baseline={multiBaseline}
                runs={multiRuns}
                names={multiRuns.map((_, i) => `Run ${i + 2}`)}
                records={() => api.getRun(multiBaseline, { limit: multiLoaded })}
              />
            </>
          ) : multiResults.length >= MAX_TABLE_RUNS && (
            <p className="text-xs text-[var(--color-text-muted)]">
              {`The aligned table holds up to ${MAX_TABLE_RUNS} runs; all ${multiResults.length + 1} are compared in the cards below.`}
            </p>
          )}
          {multiResults.map((m, idx) => (
            <MultiDiffCard
              key={m.runId}
              baseline={multiBaseline}
              result={m}
              onToggle={() => setMultiResults(prev => prev?.map((x, i) => i === idx ? { ...x, expanded: !x.expanded } : x) ?? null)}
            />
          ))}
        </div>
      )}

      <form onSubmit={onQuery} className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 grid sm:grid-cols-[1fr_1fr_auto] gap-3">
        <SuggestInput
          aria-label="Run A"
          value={a}
          onChange={v => { setA(v); setReport(null); forgetDiffPair(); }}
          suggestions={runs?.map(r => r.run_id) ?? []}
          placeholder="run_a"
          className={`${FIELD_EDGE} w-full rounded-md bg-[var(--color-bg)] px-3 py-2 font-mono text-sm focus:outline-none`}
          required
        />
        <SuggestInput
          aria-label="Run B"
          value={b}
          onChange={v => { setB(v); setReport(null); forgetDiffPair(); }}
          suggestions={runs?.map(r => r.run_id) ?? []}
          placeholder="run_b"
          className={`${FIELD_EDGE} w-full rounded-md bg-[var(--color-bg)] px-3 py-2 font-mono text-sm focus:outline-none`}
          required
        />
        <div className="flex gap-2">
          <button
            type="button"
            onClick={swapRuns}
            disabled={busy || (!a && !b)}
            aria-label="Swap run A and run B"
            className="px-3 py-2 rounded-md text-sm font-medium border border-[var(--color-border-strong)] text-[var(--color-text)] hover:bg-[var(--color-bg-sunken)] disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-accent)]"
          >
            <span aria-hidden="true">⇄</span> Swap
          </button>
          <button type="submit" disabled={busy || !a || !b} className="px-4 py-2 rounded-md text-sm font-medium bg-[var(--color-accent)] text-[var(--color-accent-fg)] hover:bg-[var(--color-accent-hover)] disabled:opacity-60">
            {busy ? 'Diffing…' : 'Diff'}
          </button>
          <OperationStatus busy={busy} name="Diff" done={!error} />
        </div>
      </form>

      {runsError && <LoadError what="the run list" error={runsError} onRetry={() => setRunsTick(t => t + 1)} variant="bordered" />}

      {pairs.length > 0 && (
        <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4">
          <p className="text-[11px] font-medium text-[var(--color-text-muted)] mb-2 uppercase tracking-wide">Suggested pairs</p>
          <div className="space-y-1.5">
            {pairs.map(([ra, rb], i) => {
              const selected = a === ra.run_id && b === rb.run_id;
              // The selected row is tinted with the accent; faint text on that tint is just
              // under 4.5:1 in the dark theme (#280), so the selected row uses muted text.
              const quiet = selected ? 'text-[var(--color-text-muted)]' : 'text-[var(--color-text-faint)]';
              return (
              <button key={i} type="button"
                aria-pressed={selected}
                onClick={() => { setBoth(ra.run_id, rb.run_id); setReport(null); setError(null); forgetDiffPair(); }}
                className={clsx(
                  'relative w-full text-left flex items-center gap-2 px-3 py-2 rounded border text-xs font-mono transition-colors',
                  selected
                    ? 'border-[var(--color-accent)] bg-[color-mix(in_oklab,var(--color-accent)_10%,transparent)]'
                    : 'border-[var(--color-border)] hover:bg-[var(--color-bg-sunken)]',
                )}>
                <ExitDot exitCode={ra.exit_code} />
                <RunName run={ra} quiet={quiet} />
                <span className={clsx(quiet, 'shrink-0')}>vs</span>
                <ExitDot exitCode={rb.exit_code} />
                <RunName run={rb} quiet={quiet} />
              </button>
              );
            })}
          </div>
        </div>
      )}

      {(runs ?? []).length > 0 && (
        <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4">
          <div className="flex items-center gap-2 mb-2">
            <p className="text-[11px] font-medium text-[var(--color-text-muted)] uppercase tracking-wide shrink-0">Recent runs</p>
            <input
              aria-label="Filter recent runs"
              type="search"
              value={runSearch}
              onChange={e => setRunSearch(e.target.value)}
              placeholder="Filter runs…"
              className={`${FIELD_EDGE} flex-1 text-[10px] rounded bg-[var(--color-bg-sunken)] px-2 py-1 font-mono focus:outline-none`}
            />
          </div>
          <div className="max-h-52 overflow-y-auto space-y-0.5 pr-1">
            {recent.map(r => (
              <div key={r.run_id} className="relative flex items-center gap-2 px-2 py-1.5 rounded text-xs font-mono hover:bg-[var(--color-bg-sunken)]">
                <ExitDot exitCode={r.exit_code} />
                <RunName run={r} />
                <button type="button" aria-label={`A: use ${runLabel(r)} ${r.run_id} as run A`} aria-pressed={a === r.run_id} onClick={() => { setA(r.run_id); setReport(null); forgetDiffPair(); }}
                  className={clsx('px-1.5 py-0.5 rounded text-[10px] border transition-colors shrink-0', a === r.run_id ? 'border-[var(--color-accent)] bg-[var(--color-accent)] text-[var(--color-accent-fg)]' : 'border-[var(--color-border)] hover:border-[var(--color-accent)] hover:text-[var(--color-accent)]')}>A</button>
                <button type="button" aria-label={`B: use ${runLabel(r)} ${r.run_id} as run B`} aria-pressed={b === r.run_id} onClick={() => { setB(r.run_id); setReport(null); forgetDiffPair(); }}
                  className={clsx('px-1.5 py-0.5 rounded text-[10px] border transition-colors shrink-0', b === r.run_id ? 'border-[var(--color-accent)] bg-[var(--color-accent)] text-[var(--color-accent-fg)]' : 'border-[var(--color-border)] hover:border-[var(--color-accent)] hover:text-[var(--color-accent)]')}>B</button>
              </div>
            ))}
          </div>
        </div>
      )}

      {error && <ErrorBox message={error} />}
      {report && recordsNotice && <ErrorBox message={recordsNotice} />}
      {recordsPart && (
        <PartNotice
          shown="Some records of the two runs are not loaded."
          more={{ load: () => void loadPart('calls'), loading: loadingPart !== null, error: partError?.of === 'calls' ? partError.text : null }}
        >
          All pairs are shown; the fields of a pair need its records.
        </PartNotice>
      )}
      {report && rawDiff != null && (
        <div ref={pairView} tabIndex={-1} className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-5">
          {/* The capsules feed the selected pair's field detail (#270, third slice). */}
          <AlignedDiffView
            raw={rawDiff}
            comparisonKey={firstAnswer}
            recordsA={capsuleA}
            recordsB={capsuleB}
            onOpenInvestigation={openFromDiff}
            more={{ load: () => void loadPart('calls'), loading: loadingPart !== null, error: partError?.of === 'calls' ? partError.text : null }}
          />
        </div>
      )}
      {report && (
        <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-5">
          <DiffSection report={report} />
        </div>
      )}

      {/* Trace diff graph — appears after a successful diff */}
      {report && shownPair && capsuleA && capsuleB && (
        <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] overflow-hidden">
          <button
            type="button"
            ref={traceToggle}
            aria-expanded={traceExpanded}
            onClick={() => setTraceExpanded(e => !e)}
            className="w-full flex items-center justify-between px-5 py-3 text-sm hover:bg-[var(--color-bg-sunken)] transition-colors"
          >
            <span className="font-medium text-[var(--color-text)]">Trace comparison</span>
            <span aria-hidden="true" className="text-xs text-[var(--color-text-faint)]">{traceExpanded ? '▲ collapse' : '▼ expand'}</span>
          </button>
          {traceExpanded && (
            <div className="px-5 pb-5 border-t border-[var(--color-border)]">
              <div className="pt-4">
                {nextOffset(capsuleA, ['trace']) !== null || nextOffset(capsuleB, ['trace']) !== null ? (
                  // A tree with spans missing would show them as added or removed.
                  <div className="space-y-2 text-xs text-[var(--color-text)]" data-testid="trace-part">
                    <p>
                      {`Not compared yet: ${spansLoaded('A', capsuleA)}, ${spansLoaded('B', capsuleB)}. Spans are compared as whole trees, so all of them are needed.`}
                    </p>
                    <button
                      type="button"
                      aria-disabled={loadingPart !== null}
                      onClick={() => { if (loadingPart === null) void loadPart('trace'); }}
                      className="rounded border border-[var(--color-border-strong)] px-2.5 py-1 text-xs font-medium hover:bg-[var(--color-bg-sunken)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-accent)]"
                    >
                      {loadingPart !== null ? 'Loading…' : 'Load all spans and compare'}
                    </button>
                    {partError?.of === 'trace' && <p role="alert" className="text-[var(--color-status-failure)]">{partError.text}</p>}
                  </div>
                ) : (
                  <TraceDiffGraph
                    runAId={shownPair.a}
                    runBId={shownPair.b}
                    traceA={capsuleA.trace}
                    traceB={capsuleB.trace}
                    runDiffers={runDiffers}
                    unreadLines={unreadTraceLines(capsuleA) + unreadTraceLines(capsuleB)}
                  />
                )}
              </div>
            </div>
          )}
        </div>
      )}

      <p className="text-[10px] text-[var(--color-text-faint)] font-mono">
        CLI equivalent: <code>nova diff &apos;&lt;run-a&gt;&apos; &lt;run-b&gt;</code>
      </p>
    </div>
  );
}

const VERDICT_BADGE_TONE: Record<ComparisonVerdictKind, string> = {
  no_differences: 'text-[var(--color-status-success)] border-[color-mix(in_oklab,var(--color-status-success)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-success)_6%,transparent)]',
  differs: 'text-[var(--color-status-pending)] border-[color-mix(in_oklab,var(--color-status-pending)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-pending)_6%,transparent)]',
  partial: 'text-[var(--color-status-failure)] border-[color-mix(in_oklab,var(--color-status-failure)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-failure)_6%,transparent)]',
};

function MultiDiffCard({
  baseline,
  result,
  onToggle,
}: {
  baseline: string;
  result: MultiDiffResult;
  onToggle: () => void;
}) {
  // The badge reads the server's verdict (`has_changes`, skipped record lines),
  // like the aligned view: "no differences" only for a complete comparison that
  // found none, never "identical" from a count the UI added up.
  const comparison = useMemo(
    () => (result.raw != null ? buildAlignedComparison(result.raw, { runA: baseline, runB: result.runId }) : null),
    [result.raw, baseline, result.runId],
  );
  const verdict = comparison ? comparisonVerdict(comparison) : null;
  const fd = comparison?.firstDivergence ?? null;
  return (
    <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] overflow-hidden">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={result.expanded}
        className="w-full flex items-center justify-between px-4 py-3 text-sm hover:bg-[var(--color-bg-sunken)] transition-colors"
      >
        <div className="flex items-center gap-2 min-w-0">
          <span className="text-[10px] font-mono text-[var(--color-text-faint)] uppercase tracking-wider shrink-0">vs</span>
          <code className="font-mono text-xs text-[var(--color-text)] truncate">{shortId(result.runId, 16)}</code>
          {result.busy && (
            <span className="text-[10px] font-mono text-[var(--color-text-faint)]">diffing…</span>
          )}
          {result.error && (
            <span className="text-[10px] text-[var(--color-status-failure)]">error</span>
          )}
          {verdict && (
            <span data-verdict={verdict.kind} className={clsx('shrink-0 text-[10px] font-mono px-1.5 py-px rounded border', VERDICT_BADGE_TONE[verdict.kind])}>
              {verdict.label}
            </span>
          )}
        </div>
        <span aria-hidden="true" className="text-xs text-[var(--color-text-faint)] shrink-0 ml-2">
          {result.expanded ? '▲' : '▼'}
        </span>
      </button>
      {result.expanded && (
        <div className="border-t border-[var(--color-border)] p-4 space-y-1">
          {result.busy && (
            <p className="text-xs font-mono text-[var(--color-text-faint)]">
              Comparing {shortId(baseline, 8)} → {shortId(result.runId, 8)}
            </p>
          )}
          {result.error && (
            <p className="text-sm text-[var(--color-status-failure)]">Error: {result.error}</p>
          )}
          {fd && (
            <p className="text-xs text-[var(--color-text-muted)] mb-2" data-testid="multi-first-divergence">
              First divergence:{' '}
              {fd.kind === 'found' && describeDivergence(fd.detail)}
              {fd.kind === 'none' && 'none in model or tool calls'}
              {fd.kind === 'not_derivable' && `not derivable. ${fd.why}`}
              {comparison && mayHaveDivergedEarlier(comparison) && ` ${EARLIER_DIVERGENCE_NOTE}`}
            </p>
          )}
          {result.report && <DiffSection report={result.report} />}
        </div>
      )}
    </div>
  );
}

// Its own chunk: a comparison does not pay for it.
const DriftView = lazy(() => import('./diff/DriftView'));

/** The Diff tab: the comparison of runs, or with `?sub=drift` the drift of behaviour. */
export default function DiffTab(props: ComponentProps<typeof DiffView>) {
  const [sub] = useUrlState('sub', '');
  const show = (next: 'drift' | null) => {
    writeUrlParams({ sub: next }, 'push');
    notifyUrlStateChanged();
    // The button pressed leaves with its view.
    document.getElementById('main-content')?.focus({ preventScroll: true });
  };
  if (sub === 'drift') {
    return (
      <Suspense fallback={<Loading />}>
        <DriftView onBack={() => show(null)} />
      </Suspense>
    );
  }
  return (
    <div className="space-y-4">
      <div className="flex justify-end">
        <Button size="sm" onClick={() => show('drift')}>Check for drift</Button>
      </div>
      <DiffView {...props} />
    </div>
  );
}
