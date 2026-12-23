/**
 * Issue #270 (fourth slice) — a long trace stays usable and stays truthful.
 *
 * A comparison can list thousands of aligned pairs, nearly all unchanged. The view
 * used to mount one table row per pair. Now a long run of unchanged pairs is one
 * "hidden" row with a button, while every changed, added and removed pair, the
 * first divergence, and every count stay exactly as the server reported them.
 *
 * Measurements here are counts (mounted rows) plus a generous wall-clock ceiling
 * for the pure shaping step; the real-browser budget lives under #261.
 */
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import AlignedDiffView from '@/components/diff/AlignedDiffView';
import { buildAlignedComparison, differenceKeys, type AlignedRow, type StreamKey } from '@/components/diff/alignedComparison';
import { COLLAPSE_MIN, REVEAL_CHUNK, collapseUnchanged } from '@/components/diff/collapseRows';

afterEach(cleanup);

const ZERO_SKIPPED = { a: { model_calls: 0, tool_calls: 0 }, b: { model_calls: 0, tool_calls: 0 } };

type Spec = Record<number, 'changed' | 'added' | 'removed'>;

function modelPairs(total: number, differing: Spec) {
  return Array.from({ length: total }, (_, i) => {
    const id = `MC-${i}`;
    const v = differing[i];
    if (v === 'added') return { added: true, model_call_id_b: id };
    if (v === 'removed') return { removed: true, model_call_id_a: id };
    if (v === 'changed') return { changed: true, model_call_id_a: id, model_call_id_b: id, response_changed: true };
    return { changed: false, model_call_id_a: id, model_call_id_b: id };
  });
}

function longResponse(total: number, differing: Spec, firstId?: string) {
  const first = Object.keys(differing).map(Number).sort((a, b) => a - b)[0];
  const fid = firstId ?? (first === undefined ? null : `MC-${first}`);
  return {
    run_a_id: 'RUN-A',
    run_b_id: 'RUN-B',
    report: {
      run_a_id: 'RUN-A',
      run_b_id: 'RUN-B',
      env_changes: [],
      model_call_pairs: modelPairs(total, differing),
      tool_call_pairs: [],
      output_changes: [],
      skipped_malformed_lines: ZERO_SKIPPED,
      first_divergence: fid === null ? null : {
        index: first, index_a: first, index_b: first, stream: 'model_calls', event_type: 'model_call',
        reason: differing[first], aspects: ['response'], record_id_a: fid, record_id_b: fid, timeline: 'per_stream',
      },
    },
    has_changes: Object.keys(differing).length > 0,
  };
}

function bodyRows(): HTMLTableRowElement[] {
  return Array.from(document.querySelectorAll<HTMLTableRowElement>('tbody tr[data-verdict]'));
}

describe('collapseUnchanged (pure)', () => {
  const row = (position: number, verdict: AlignedRow['verdict']): AlignedRow => ({
    key: `model_calls-${position}`, stream: 'model_calls', position, verdict, aspects: [], changedParams: [], notCompared: null,
    idA: `MC-${position}`, idB: `MC-${position}`, toolName: null, statusA: null, statusB: null,
    placeholderA: null, placeholderB: null, isFirstDivergence: false,
  });
  const make = (verdicts: AlignedRow['verdict'][]) => verdicts.map((v, i) => row(i, v));

  it('leaves a trace shorter than the threshold alone', () => {
    const rows = make(Array(COLLAPSE_MIN - 1).fill('unchanged'));
    const items = collapseUnchanged(rows, {});
    expect(items.every(i => i.kind === 'row')).toBe(true);
    expect(items).toHaveLength(rows.length);
  });

  it('collapses a run of at least COLLAPSE_MIN unchanged pairs into one gap with its range and count', () => {
    const rows = make(['changed', ...Array(COLLAPSE_MIN).fill('unchanged'), 'added']);
    const items = collapseUnchanged(rows, {});
    expect(items.map(i => i.kind)).toEqual(['row', 'gap', 'row']);
    const gap = items[1];
    expect(gap.kind === 'gap' && [gap.from, gap.to, gap.count]).toEqual([1, COLLAPSE_MIN, COLLAPSE_MIN]);
  });

  it('never hides a changed, added or removed pair, over many random verdict layouts', () => {
    let seed = 7;
    const rand = () => { seed = (seed * 1103515245 + 12345) & 0x7fffffff; return seed / 0x7fffffff; };
    for (let trial = 0; trial < 200; trial += 1) {
      const n = Math.floor(rand() * 400);
      const verdicts = Array.from({ length: n }, () => {
        const r = rand();
        return r < 0.02 ? 'changed' : r < 0.03 ? 'added' : r < 0.04 ? 'removed' : 'unchanged';
      }) as AlignedRow['verdict'][];
      const rows = make(verdicts);
      const items = collapseUnchanged(rows, {});
      const shownKeys = items.flatMap(i => (i.kind === 'row' ? [i.row.key] : []));
      expect(shownKeys.filter(k => rows.find(r => r.key === k)!.verdict !== 'unchanged'))
        .toEqual(rows.filter(r => r.verdict !== 'unchanged').map(r => r.key));
      const hidden = items.reduce((s, i) => s + (i.kind === 'gap' ? i.count : 0), 0);
      expect(shownKeys.length + hidden).toBe(rows.length);
    }
  });

  it('reveals a bounded chunk per request and keeps the rest hidden, in order', () => {
    const total = REVEAL_CHUNK * 2 + 10;
    const rows = make(['changed', ...Array(total).fill('unchanged'), 'changed']);
    const gapId = (collapseUnchanged(rows, {}).find(i => i.kind === 'gap') as { id: string }).id;
    const items = collapseUnchanged(rows, { [gapId]: REVEAL_CHUNK });
    const shown = items.filter(i => i.kind === 'row').length;
    expect(shown).toBe(2 + REVEAL_CHUNK);
    const gap = items.find(i => i.kind === 'gap');
    expect(gap && gap.kind === 'gap' && [gap.from, gap.count]).toEqual([1 + REVEAL_CHUNK, total - REVEAL_CHUNK]);
    // Revealing more than remains shows the whole run and drops the gap.
    const all = collapseUnchanged(rows, { [gapId]: total + 999 });
    expect(all.some(i => i.kind === 'gap')).toBe(false);
    expect(all).toHaveLength(rows.length);
  });
});

describe('AlignedDiffView on a long trace', () => {
  it('mounts a bounded number of rows for 5,000 pairs and keeps every difference and count', () => {
    const differing: Spec = { 2: 'changed', 2500: 'added', 4999: 'removed' };
    render(<AlignedDiffView raw={longResponse(5000, differing)} runA="RUN-A" runB="RUN-B" />);

    const rows = bodyRows();
    // Three differing rows plus the unchanged rows outside collapsed runs (here: 2 before the first change).
    expect(rows.filter(r => r.dataset.verdict !== 'unchanged')).toHaveLength(3);
    expect(rows.length).toBeLessThanOrEqual(20);

    // Counts describe the whole stream, not what is mounted.
    expect(screen.getByText(/5000 aligned pairs: 1 changed, 1 added, 1 removed, 4997 unchanged/)).toBeTruthy();

    // The first divergence is the server's, matched to its pair and still marked.
    const marked = rows.filter(r => r.getAttribute('aria-current') === 'step');
    expect(marked).toHaveLength(1);
    expect(marked[0].textContent).toContain('MC-2');
  });

  it('says how many unchanged pairs are hidden and where, instead of hiding them silently', () => {
    render(<AlignedDiffView raw={longResponse(1000, { 0: 'changed', 999: 'changed' })} runA="RUN-A" runB="RUN-B" />);
    const button = screen.getByRole('button', { name: /show .*of 998 hidden unchanged pairs.*#1.*#998/i });
    expect(button).toBeTruthy();
    expect(bodyRows()).toHaveLength(2);
  });

  it('reveals the hidden pairs a chunk at a time and keeps the rest hidden', () => {
    render(<AlignedDiffView raw={longResponse(1000, { 0: 'changed', 999: 'changed' })} runA="RUN-A" runB="RUN-B" />);
    fireEvent.click(screen.getByRole('button', { name: /show .*hidden unchanged pairs/i }));
    expect(bodyRows()).toHaveLength(2 + REVEAL_CHUNK);
    const again = screen.getByRole('button', { name: new RegExp(`of ${998 - REVEAL_CHUNK} hidden unchanged pairs`, 'i') });
    expect(again).toBeTruthy();
  });

  it('keeps every difference reachable with Next difference across the hidden runs', () => {
    const differing: Spec = { 0: 'changed', 400: 'added', 800: 'removed' };
    const raw = longResponse(1000, differing);
    render(<AlignedDiffView raw={raw} runA="RUN-A" runB="RUN-B" />);
    expect(differenceKeys(buildAlignedComparison(raw))).toHaveLength(3);
    const next = screen.getByRole('button', { name: /next difference/i });
    fireEvent.click(next);
    fireEvent.click(next);
    fireEvent.click(next);
    const focused = document.activeElement as HTMLElement;
    expect(focused.dataset.verdict).toBe('removed');
    expect(focused.textContent).toContain('MC-800');
    expect(screen.getByTestId('difference-announcement').textContent).toMatch(/Difference 3 of 3/);
  });

  it('shows a short trace in full, with no hidden-pairs row', () => {
    render(<AlignedDiffView raw={longResponse(COLLAPSE_MIN - 1, { 3: 'changed' })} runA="RUN-A" runB="RUN-B" />);
    expect(bodyRows()).toHaveLength(COLLAPSE_MIN - 1);
    expect(screen.queryByRole('button', { name: /hidden unchanged pairs/i })).toBeNull();
  });

  it('does not collapse a trace with no difference into a false "identical": the counts and verdict stay', () => {
    render(<AlignedDiffView raw={longResponse(300, {})} runA="RUN-A" runB="RUN-B" />);
    expect(screen.getByText(/300 aligned pairs: 0 changed, 0 added, 0 removed, 300 unchanged/)).toBeTruthy();
    expect(screen.getByText(/No differences: the server found no changed/)).toBeTruthy();
    expect(screen.getByRole('button', { name: /of 300 hidden unchanged pairs/i })).toBeTruthy();
  });

  it('an incomplete diff stays "incomplete" and is never turned into "no differences" by the hidden pairs', () => {
    const raw = longResponse(300, {});
    raw.report.skipped_malformed_lines = { a: { model_calls: 1, tool_calls: 0 }, b: { model_calls: 0, tool_calls: 0 } };
    render(<AlignedDiffView raw={raw} runA="RUN-A" runB="RUN-B" />);
    expect(screen.getByText(/Comparison incomplete/)).toBeTruthy();
    expect(screen.queryByText(/No differences: the server found/)).toBeNull();
  });

  it('"Show only differences" lists no gap rows and still says unchanged pairs are hidden', () => {
    render(<AlignedDiffView raw={longResponse(500, { 10: 'changed' })} runA="RUN-A" runB="RUN-B" />);
    fireEvent.click(screen.getByRole('checkbox', { name: /show only differences/i }));
    expect(screen.queryByRole('button', { name: /hidden unchanged pairs/i })).toBeNull();
    expect(bodyRows()).toHaveLength(1);
    expect(screen.getByText(/unchanged pairs hidden/)).toBeTruthy();
  });

  it('puts the gap button in the table body with a labelled cell, reachable by keyboard', () => {
    render(<AlignedDiffView raw={longResponse(200, { 0: 'changed' })} runA="RUN-A" runB="RUN-B" />);
    const button = screen.getByRole('button', { name: /hidden unchanged pairs/i });
    expect(button.closest('tbody')).toBeTruthy();
    expect(button.getAttribute('tabindex')).not.toBe('-1');
    const table = button.closest('table') as HTMLElement;
    expect(within(table).getAllByRole('row').length).toBeGreaterThan(1);
  });
});

describe('long-trace shaping cost', () => {
  it('shapes 100,000 pairs per stream well inside a generous ceiling (count-linear, no pairwise work)', () => {
    const total = 100_000;
    const differing: Spec = { 10: 'changed', 50_000: 'added', 99_999: 'removed' };
    const raw = longResponse(total, differing);
    const started = performance.now();
    const c = buildAlignedComparison(raw);
    const items = (['model_calls', 'tool_calls'] as StreamKey[]).map(s => collapseUnchanged(c.rows[s], {}));
    const elapsedMs = performance.now() - started;
    expect(c.rows.model_calls).toHaveLength(total);
    expect(c.firstDivergence.kind === 'found' && c.firstDivergence.rowKey).toBe('model_calls-10');
    // 3 differing + the 10 unchanged before the first one stay mounted; everything else is gap rows.
    expect(items[0].filter(i => i.kind === 'row').length).toBeLessThanOrEqual(15);
    // Measured at about 50 ms here (fixture generation included); the ceiling is 60x that so a slow CI VM does not flake.
    expect(elapsedMs).toBeLessThan(3000);
  });
});
