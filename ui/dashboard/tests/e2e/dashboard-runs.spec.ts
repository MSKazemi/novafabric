/**
 * Runs tab — truncation honesty (journey 6) and error resilience (journey 7).
 *
 * ADR-0199 makes silent truncation a defect class: a bounded list MUST tell
 * the user how much more exists server-side. The Runs tab is fed by
 * `/api/runs/search`, whose `total_approx` drives both affordances asserted
 * here (the list header counter and the shared `TruncationNotice` footer).
 */
import { test, expect, type Page } from '@playwright/test';
import { REPLAY_DEADLINE_MS } from '../../src/lib/api';
import { pageLevelOverflow } from './fixtures/overflow';
import {
  mockApi,
  gotoDashboard,
  makeRun,
  nav,
  runSearchPage,
  revealTab,
  tabButton,
  urlParam,
} from './fixtures/dashboard';

test.describe('truncation honesty — ADR-0199 (journey 6)', () => {
  test('a page far smaller than total_approx surfaces "Showing N of ~M"', async ({ page }) => {
    const items = [makeRun(1), makeRun(2), makeRun(3)];
    await mockApi(page, {
      '/api/runs/search': {
        body: runSearchPage({ items, nextCursor: 'cursor-page-2', totalApprox: 12480 }),
      },
    });
    await gotoDashboard(page, 'tab=runs');

    // Footer affordance (TruncationNotice) — count, approximate marker, remainder.
    const notice = page.getByText(/Showing 3 of ~12[.,\s]?480/);
    await expect(notice).toBeVisible();
    await expect(page.getByText(/12[.,\s]?477 more/)).toBeVisible();
    // …and an escape hatch to the rest of the data.
    await expect(page.getByRole('button', { name: 'Load more' })).toBeVisible();

    // Header counter states the same truth next to the list title.
    await expect(page.getByText(/\(3 of ~12480\)/)).toBeVisible();
  });

  test('no truncation notice when the page is the whole result set', async ({ page }) => {
    const items = [makeRun(1), makeRun(2)];
    await mockApi(page, {
      '/api/runs/search': { body: runSearchPage({ items, nextCursor: null, totalApprox: 2 }) },
    });
    await gotoDashboard(page, 'tab=runs');

    await expect(page.getByText('python job_1.py')).toBeVisible();
    await expect(page.getByText(/Showing \d+ of/)).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Load more' })).toHaveCount(0);
  });

  test('Load more appends the next cursor page and the counter follows', async ({ page }) => {
    // First call: page 1 with a cursor. Second call: page 2, no cursor.
    let call = 0;
    await mockApi(page);
    await page.route(
      (url) => url.pathname === '/api/runs/search',
      (route) => {
        call += 1;
        const body =
          call === 1
            ? runSearchPage({ items: [makeRun(1), makeRun(2)], nextCursor: 'c2', totalApprox: 4 })
            : runSearchPage({ items: [makeRun(3), makeRun(4)], nextCursor: null, totalApprox: 4 });
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
      },
    );
    await gotoDashboard(page, 'tab=runs');

    await expect(page.getByText(/Showing 2 of ~4/)).toBeVisible();
    await expect(page.getByText('python job_4.py')).toHaveCount(0);

    await page.getByRole('button', { name: 'Load more' }).click();

    // Page 2 appended, and the notice retires once nothing is left server-side.
    await expect(page.getByText('python job_4.py')).toBeVisible();
    await expect(page.locator('main').getByText(/Showing \d+ of/)).toHaveCount(0);
    // A screen reader is told how much is shown now.
    await expect(page.getByTestId('announcer')).toHaveText('Showing 4 of ~4.');
    await expect(page.getByRole('button', { name: 'Load more' })).toHaveCount(0);
  });
});

test.describe('error resilience (journey 7)', () => {
  test('a 500 from the tab API shows an error state, and the user can navigate away', async ({ page }) => {
    await mockApi(page, {
      '/api/runs/search': { status: 500, body: { detail: 'index unavailable' } },
    });
    await gotoDashboard(page, 'tab=runs');

    // Failure is surfaced, not swallowed — with a retry affordance.
    const failed = page.getByRole('alert').filter({ hasText: 'Could not load the runs list' });
    await expect(failed).toContainText('index unavailable');
    await expect(failed.getByRole('button', { name: 'Retry' })).toBeVisible();
    // The shell itself survives: sidebar + breadcrumb still there.
    await expect(tabButton(page, 'Runs')).toHaveAttribute('aria-current', 'page');

    // The per-tab boundary is keyed on `tab`, so switching away remounts clean.
    // Groups collapse by default — reveal Registry's group before clicking.
    await revealTab(page, 'Registry');
    await tabButton(page, 'Registry').click();
    await expect(tabButton(page, 'Registry')).toHaveAttribute('aria-current', 'page');
    await expect(failed).toHaveCount(0);
    await expect.poll(() => urlParam(page, 'tab')).toBe('registry');

    // …and back again: the broken tab still renders its error, not a blank pane.
    await revealTab(page, 'Runs');
    await tabButton(page, 'Runs').click();
    await expect(failed).toBeVisible();
  });

  test('a 500 on a secondary endpoint does not take the tab down', async ({ page }) => {
    // Sidebar counts are best-effort: /api/stats failing must not break boot.
    await mockApi(page, { '/api/stats': { status: 500, body: { detail: 'stats offline' } } });
    await gotoDashboard(page, 'tab=runs');

    await expect(page.getByText('python job_1.py')).toBeVisible();
    await expect(tabButton(page, 'Runs')).toHaveAttribute('aria-current', 'page');
  });
});

/**
 * #269 — replay error states through the real Runs tab. The toast follows the
 * replay's outcome: never a success toast for a refused, denied, timed-out or
 * unscored replay, and a 401/403 reads as a refusal, not as a replay that ran.
 * Only the replay POST paths `src/lib/api.ts` calls are mocked.
 */
test.describe('replay error states (#269)', () => {
  const RUN = 'run-001';
  const FORENSIC = `/api/runs/${RUN}/replay/forensic`;
  const SEMANTIC = `/api/runs/${RUN}/replay/semantic`;
  const capsule = {
    run_id: RUN, capsule_path: `/capsules/${RUN}`, manifest: { run_id: RUN },
    trace: [], model_calls: [], tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
  };

  /** The toast container renders each toast as a button named "<Tone>: <text>". */
  const successToasts = (page: Page) => page.getByRole('button', { name: /^Success:/ });

  /** Open run-001 by deep link, start one replay mode from its row, and confirm it. */
  async function confirmReplay(page: Page, mode: RegExp, dialogTitle: string, confirmLabel: string) {
    await gotoDashboard(page, `tab=runs&run=${RUN}`);
    // The selected row shows its actions; scope to that row so no other "replay" control matches.
    const row = page.locator(`[data-run-row="${RUN}"]`).locator('xpath=..');
    await row.getByRole('button', { name: mode }).click();
    const dialog = page.getByRole('dialog', { name: dialogTitle });
    await dialog.getByRole('button', { name: confirmLabel, exact: true }).click();
  }

  test('a 200 body of ok:false is an error toast, never a success toast or a result pane', async ({ page }) => {
    await mockApi(page, {
      [`/api/runs/${RUN}`]: { body: capsule },
      [FORENSIC]: { body: { ok: false, error: 'replay denied by policy' } },
    });
    await confirmReplay(page, /^replay$/i, 'Run forensic replay', 'Run forensic replay');

    await expect(page.getByRole('button', { name: /^Error: Forensic replay failed: replay denied by policy/ })).toBeVisible();
    await expect(successToasts(page)).toHaveCount(0);
    await expect(page.getByText(/✓\s*success/)).toHaveCount(0);
  });

  test('a 403 on the replay POST reads as a refusal by the server, not a replay that ran', async ({ page }) => {
    await mockApi(page, {
      [`/api/runs/${RUN}`]: { body: capsule },
      [FORENSIC]: { status: 403, body: { detail: 'replay is disabled for this token' } },
    });
    await confirmReplay(page, /^replay$/i, 'Run forensic replay', 'Run forensic replay');

    const toast = page.getByRole('button', {
      name: /^Error: Forensic replay refused by the server \(HTTP 403\): replay is disabled for this token/,
    });
    await expect(toast).toBeVisible();
    await expect(toast).not.toContainText(/failed|success/i);
    await expect(successToasts(page)).toHaveCount(0);
    // A 403 keeps the session: the dialog stays open, and behind it the shell is still there.
    await page.getByRole('dialog', { name: 'Run forensic replay' }).getByRole('button', { name: 'Cancel' }).click();
    await expect(nav(page)).toBeVisible();
  });

  test('a 401 mid-flight drops to the connect screen and never claims the replay ran', async ({ page }) => {
    await mockApi(page, {
      [`/api/runs/${RUN}`]: { body: capsule },
      [FORENSIC]: { status: 401, body: { detail: 'token revoked' } },
    });
    // One route's 401 does not sign out: the console asks /api/version first. Revoke
    // the token for that probe too, from the moment the replay is refused.
    let revoked = false;
    await page.route('**/replay/forensic', (route) => { revoked = true; return route.fallback(); });
    await page.route('**/api/version', (route) =>
      revoked ? route.fulfill({ status: 401, json: { detail: 'token revoked' } }) : route.fallback());
    await confirmReplay(page, /^replay$/i, 'Run forensic replay', 'Run forensic replay');

    await expect(page.getByText('Session expired — please reconnect with the current token.')).toBeVisible();
    await expect(page.getByRole('button', { name: /^Error: Forensic replay refused by the server \(HTTP 401\)/ })).toBeVisible();
    await expect(successToasts(page)).toHaveCount(0);
  });

  test('a replay POST that never answers says "timed out in the console" after the deadline, not "failed"', async ({ page }) => {
    // Fake timers so the 300 s deadline (REPLAY_DEADLINE_MS) can be reached without waiting it out.
    await page.clock.install();
    await mockApi(page, { [`/api/runs/${RUN}`]: { body: capsule } });
    // Registered after mockApi, so it wins for this path: the request is held, never answered.
    await page.route((url) => url.pathname === FORENSIC, () => { /* never answers */ });
    const sent = page.waitForRequest((req) => new URL(req.url()).pathname === FORENSIC);
    await confirmReplay(page, /^replay$/i, 'Run forensic replay', 'Run forensic replay');
    await sent;

    // Before the deadline: still waiting, and no outcome is claimed either way.
    await expect(page.getByRole('dialog', { name: 'Run forensic replay' }).getByRole('button', { name: /Working…/ })).toBeVisible();
    await expect(page.getByRole('button', { name: /^(Success|Error): Forensic replay/ })).toHaveCount(0);

    await page.clock.fastForward(REPLAY_DEADLINE_MS);

    const toast = page.getByRole('button', {
      name: /^Error: Forensic replay timed out in the console \(the server did not answer within 300 s\)/,
    });
    await expect(toast).toBeVisible();
    await expect(toast).toContainText('may still be running on the server');
    await expect(toast).not.toContainText(/failed/i);
    await expect(successToasts(page)).toHaveCount(0);
  });

  test('a completed semantic replay with no similarity score is not shown as passing or as 0%', async ({ page }) => {
    await mockApi(page, {
      [`/api/runs/${RUN}`]: { body: capsule },
      [SEMANTIC]: {
        body: {
          ok: true,
          result: {
            replay_id: 'rp-sem-0001', replay_of_run_id: RUN, mode: 'semantic', status: 'success',
            start_time: '2026-07-21T10:00:00Z', end_time: '2026-07-21T10:00:01Z', duration_ms: 12,
            policy_flags_used: [], env_warnings: [], model_calls_mocked: 0, tool_calls_mocked: 0,
            similarity_score: null, divergence_reason: 'no model calls to compare',
          },
        },
      },
    });
    await confirmReplay(page, /^semantic$/i, 'Semantic similarity analysis', 'Run semantic analysis');

    await expect(page.getByRole('button', {
      name: /^Info: Semantic replay: no similarity score — no model calls to compare/,
    })).toBeVisible();
    await expect(successToasts(page)).toHaveCount(0);

    // The result pane says no score was recorded; it never draws a missing score as 0%.
    await expect(page.getByText('No score', { exact: true })).toBeVisible();
    await expect(page.getByText(/recorded no similarity score \(no model calls to compare\)/)).toBeVisible();
    await expect(page.getByText(/semantically stable|Moderate variation|High variation/)).toHaveCount(0);
    await expect(page.getByText('Similarity gauge')).toHaveCount(0);
  });
});

test.describe('an action that writes, and that the server did not carry out', () => {
  const RUN = 'run-001';
  for (const { button, title, confirm, path } of [
    { button: /^export/i, title: 'Export signed evidence bundle', confirm: 'Export bundle', path: `/api/evidence/${RUN}` },
    { button: /^redact$/i, title: 'Re-scan & redact capsule', confirm: 'Re-scan & write proof', path: `/api/runs/${RUN}/redact` },
    { button: /^delete$/i, title: 'Delete capsule', confirm: 'Delete capsule', path: `/api/runs/${RUN}` },
  ]) {
    for (const [how, answer, said] of [
      ['a 200 body of ok:false', { status: 200, json: { ok: false, error: 'stopped by policy' } }, /^Error: \w+ failed: stopped by policy/],
      ['a 403', { status: 403, json: { detail: 'read-only credential' } }, /^Error: \w+ refused by the server \(HTTP 403\): read-only credential/],
    ] as const) {
      test(`${title}: ${how} is an error, never a success, and changes nothing`, async ({ page }) => {
        await mockApi(page, {
          [`/api/runs/${RUN}`]: {
            body: { run_id: RUN, capsule_path: `/capsules/${RUN}`, manifest: { run_id: RUN }, trace: [], model_calls: [], tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [] },
          },
        });
        let writes = 0;
        await page.route((url) => url.pathname === path, (route) => {
          if (route.request().method() === 'GET') return route.fallback();
          writes += 1;
          return route.fulfill(answer);
        });
        await gotoDashboard(page, `tab=runs&run=${RUN}`);
        const row = page.locator(`[data-run-row="${RUN}"]`).locator('xpath=..');
        await row.getByRole('button', { name: button }).click();
        // Nothing is sent before the confirmation.
        const dialog = page.getByRole('dialog', { name: title });
        await expect(dialog).toBeVisible();
        expect(writes).toBe(0);
        await dialog.getByRole('button', { name: confirm, exact: true }).click();

        await expect(page.getByRole('button', { name: said })).toBeVisible();
        await expect(page.getByRole('button', { name: /^Success:/ })).toHaveCount(0);
        expect(writes).toBe(1);
        await expect(page.locator(`[data-run-row="${RUN}"]`)).toBeVisible();
      });
    }
  }
});

/** Lines the text of an element is drawn on (its text boxes, grouped by top edge). */
const textLines = (el: Element) => {
  const lines = new Set<number>();
  const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    // Text only for screen readers is laid out too, but nobody sees it on a line.
    if (node.parentElement!.closest('.sr-only')) continue;
    const range = document.createRange();
    range.selectNodeContents(node);
    for (const r of range.getClientRects()) if (r.width > 1) lines.add(Math.round(r.top / 4));
  }
  return lines.size;
};

/** How far a field's placeholder is wider than the room for it, in px (0 or less: read in full). */
const placeholderOverflow = (el: Element) => {
  const input = el as HTMLInputElement;
  const s = getComputedStyle(input);
  const ctx = document.createElement('canvas').getContext('2d')!;
  ctx.font = `${s.fontWeight} ${s.fontSize} ${s.fontFamily}`;
  return ctx.measureText(input.placeholder).width
    - (input.clientWidth - parseFloat(s.paddingLeft) - parseFloat(s.paddingRight));
};

test.describe('the header of the run list', () => {
  for (const { width, height } of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
    test(`at ${width}px: title, state and actions are not broken up, and the placeholders fit`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      // A long count and a stream that is not open: the widest usual header.
      await mockApi(page, {
        '/api/runs/search': { body: runSearchPage({ items: [makeRun(1)], nextCursor: 'c2', totalApprox: 12480 }) },
      });
      await gotoDashboard(page, 'tab=runs');
      const main = page.getByRole('main');
      const title = main.getByRole('heading', { name: /^Runs\s*\(1 of ~12480\)$/ });
      const freshness = main.locator('[data-freshness]');
      const age = freshness.getByText(/last updated/);
      const capture = main.getByRole('button', { name: 'Capture new run' });
      const refresh = main.getByRole('button', { name: '↻ refresh', exact: true });
      await expect(age).toBeVisible();

      for (const part of [title, freshness.getByRole('status'), age, capture, refresh]) {
        expect(await part.evaluate(textLines), await part.innerText()).toBe(1);
      }
      expect(await freshness.evaluate(textLines)).toBeLessThanOrEqual(2);

      const [t, f, c, r] = await Promise.all([title, freshness, capture, refresh].map(async (l) => (await l.boundingBox())!));
      expect(f.y, 'the state is under the title').toBeGreaterThanOrEqual(t.y + t.height);
      expect(Math.abs(f.x - t.x), 'and starts where the title starts').toBeLessThanOrEqual(1);
      expect(Math.abs(c.y - r.y), 'the two actions are on one line').toBeLessThanOrEqual(1);
      for (const action of [c, r]) {
        // WCAG 2.2 target size; the target-size spec measures wider screens only.
        expect(Math.min(action.width, action.height), 'an action is at least 24 px each way').toBeGreaterThanOrEqual(24);
      }
      const overflow = await pageLevelOverflow(page);
      expect(overflow.scrollWidth, overflow.offenders.join(' | ')).toBeLessThanOrEqual(overflow.clientWidth + 1);

      const search = main.getByRole('searchbox', { name: 'Search run_id or command' });
      const filter = main.getByRole('combobox', { name: 'Filter runs' });
      expect(await search.evaluate(placeholderOverflow)).toBeLessThanOrEqual(0);
      expect(await filter.evaluate(placeholderOverflow)).toBeLessThanOrEqual(0);
      // What the placeholders no longer say is text on the page and the fields' description.
      await expect(main.getByText('status:error -model:gpt-4o')).toBeVisible();
      await expect(search).toHaveAccessibleDescription(/Enter/);
      await expect(filter).toHaveAccessibleDescription(/Enter.*status:error -model:gpt-4o/);
    });
  }
});
