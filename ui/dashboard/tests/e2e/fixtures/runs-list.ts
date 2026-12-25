/**
 * A Runs view with everything above the list present: 30 runs, failed runs, saved views and
 * run aggregates. Used by the specs that measure how much room the list has.
 */
import type { Page } from '@playwright/test';
import { makeRun, mockApi } from './dashboard';

const RUNS = Array.from({ length: 30 }, (_, i) => makeRun(i + 1));
const FAILED = RUNS.filter((r) => r.status === 'failed').map((r) => ({ ...r, status: 'failure' }));

const view = (id: string, name: string) => ({
  view_id: id, name, description: null, tags: ['dashboard:runs'],
  query: { select: ['count()'], where: ['status:error'] },
  created_at: '2026-07-20T09:00:00Z', updated_at: null, view_hash: 'sha256:abc123',
  dashboard: { f: '', scope: 'node', since: '2026-07-01', until: '', status: 'all', sort: 'oldest' },
  dashboard_unavailable_reason: null, cli_equivalent: `nova view run ${id}`,
});

const SUMMARY = {
  aggregate: { computable: true, notes: {} },
  since: null,
  until: null,
  totals: { run_count: 30, failed_count: 10, model_call_count: 60, tool_call_count: 30 },
  buckets: Array.from({ length: 9 }, (_, i) => ({
    bucket: `2026-07-2${i + 1}`, run_count: 3 + (i % 3), failed_count: 1,
    duration_ms_p95: 1400, duration_samples: 3,
  })),
};

/** Mocks the API of that view. With `morePages` the list has a next page, so it has a footer. */
export async function mockRunsList(page: Page, { morePages = false } = {}): Promise<void> {
  await mockApi(page, {
    '/api/views': { body: { views_dir: '/srv/nova/views', warnings: [], truncated: false, views: [view('weekly', 'weekly'), view('oldest', 'oldest first')] } },
    '/api/analytics/summary': { body: SUMMARY },
  });
  // The list and the "Failed runs first" panel ask the same route; the panel names a status.
  await page.route((url) => url.pathname === '/api/runs/search', (route) => {
    const status = new URL(route.request().url()).searchParams.get('status');
    const items = status === 'failure' ? FAILED.slice(0, 5) : status ? [] : RUNS;
    const more = morePages && !status;
    const total = status === 'failure' ? FAILED.length : more ? 233 : items.length;
    return route.fulfill({ json: { items, next_cursor: more ? 'page-2' : null, total_approx: total } });
  });
}

/**
 * The run rows a person sees without scrolling anything: whole rows inside the window and
 * inside every box that clips them.
 */
export async function visibleRunRows(page: Page): Promise<{ count: number; firstTop: number }> {
  return page.evaluate(() => {
    const rows = Array.from(document.querySelectorAll<HTMLElement>('[data-run-row]'))
      .map((button) => button.closest<HTMLElement>('[data-index]')!)
      .sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top);
    const whole = rows.filter((row) => {
      const box = row.getBoundingClientRect();
      let top = 0;
      let bottom = window.innerHeight;
      for (let p = row.parentElement; p; p = p.parentElement) {
        if (getComputedStyle(p).overflowY === 'visible') continue;
        const clip = p.getBoundingClientRect();
        top = Math.max(top, clip.top);
        bottom = Math.min(bottom, clip.bottom);
      }
      return box.height > 0 && box.top >= top - 0.5 && box.bottom <= bottom + 0.5;
    });
    return { count: whole.length, firstTop: rows.length ? Math.round(rows[0].getBoundingClientRect().top) : -1 };
  });
}
