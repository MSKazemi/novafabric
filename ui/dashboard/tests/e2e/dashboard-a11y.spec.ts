/**
 * Accessibility checks for the authenticated embedded dashboard (`/dashboard`),
 * not only the showcase pages that `a11y.spec.ts` covers (#280).
 *
 * The API is served from fixtures (`fixtures/dashboard.ts`), so no `nova serve`
 * process is needed. axe runs with NO rule suppressions here except on the
 * Lineage view, where React Flow's generated markup trips the same two rules
 * `a11y.spec.ts` documents. A violation is a finding to fix, not to disable.
 */
import { test, expect, type Locator, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { mockApi, gotoDashboard, tabButton } from './fixtures/dashboard';
import { keepPictures } from './fixtures/pictures';
import { MAIN_VIEWS, openMainView, THEMES as MAIN_THEMES } from './fixtures/main-views';
import { capsuleRoutes, WIDE_VIEWS, WIDE_VIEW_ROUTES } from './fixtures/wide-views';
import { DOCTOR_MISSING_EXTRA, OTLP_INSTALL, VIEWS, VIEW_ROUTES } from './fixtures/views';

/** Below "serious", but each was found on a real page and fixed: they must not come back. */
const ALSO_CHECKED = ['heading-order', 'empty-table-header', 'region'];

async function viewViolations(page: Page, disable: string[] = []) {
  const results = await new AxeBuilder({ page }).disableRules(disable).analyze();
  return results.violations
    .filter((v) => v.impact === 'serious' || v.impact === 'critical' || ALSO_CHECKED.includes(v.id))
    .map((v) => ({ id: v.id, targets: v.nodes.slice(0, 6).map((n) => `${n.target.join(' ')} -- ${n.failureSummary}`) }));
}

async function seriousViolations(page: Page, disable: string[] = []) {
  const results = await new AxeBuilder({ page }).disableRules(disable).analyze();
  const serious = results.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical');
  if (serious.length > 0) console.log('axe violations:', JSON.stringify(serious, null, 2));
  return serious;
}

/**
 * Viewport width x theme matrix (#280). One test per cell: the API mock is
 * installed once and every view is loaded in turn inside that cell, so the
 * spec runs 8 tests rather than 64. axe checks these sizes and themes only;
 * this is not a WCAG conformance claim. The 200% zoom case is not covered.
 */
const WIDTHS = [390, 768, 1024, 1440] as const;
const THEMES = ['light', 'dark'] as const;

for (const width of WIDTHS) {
  for (const theme of THEMES) {
    test(`a11y: ${width}px ${theme} theme, every view has no serious or critical axe violations`, async ({ page }) => {
      test.setTimeout(120_000);
      await page.setViewportSize({ width, height: 900 });
      await page.emulateMedia({ colorScheme: theme });
      // The explicit setting wins over the media query; set both so the cell is unambiguous.
      await page.addInitScript((t) => {
        try { localStorage.setItem('novafabric.theme', t); } catch { /* storage unavailable */ }
      }, theme);
      await mockApi(page, VIEW_ROUTES);

      for (const { tab, ready, disable } of VIEWS) {
        await gotoDashboard(page, tab === 'home' ? '' : `tab=${tab}`);
        await expect(ready(page), `${tab} at ${width}px ${theme}`).toBeVisible();
        await expect(page.getByText(/view hit an error/)).toHaveCount(0);
        await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
        await page.waitForLoadState('networkidle');
        expect(await viewViolations(page, disable), `${tab} at ${width}px ${theme}`).toEqual([]);
      }
    });
  }
}

// The cascade of tokens.css as a browser resolves it: a saved accent wins over the default in every
// theme, and brings its own text colour for a tint of the accent.
test('appearance: indigo without a choice, and a saved green accent stays green', async ({ page }) => {
  await mockApi(page);
  await gotoDashboard(page);
  const accents = () => page.evaluate(() => {
    const css = getComputedStyle(document.documentElement);
    return ['', '-on-tint'].map((t) => css.getPropertyValue(`--color-accent${t}`).trim());
  });
  const read = async (theme: string | null, scheme: 'light' | 'dark', accent: string | null) => {
    await page.emulateMedia({ colorScheme: scheme });
    await page.evaluate(([t, a]) => {
      for (const [k, v] of [['theme', t], ['accent', a]]) {
        if (v) localStorage.setItem(`novafabric.${k}`, v); else localStorage.removeItem(`novafabric.${k}`);
      }
    }, [theme, accent]);
    await page.reload();
    return accents();
  };
  // [saved theme, system theme]: the explicit light theme, the automatic one, the explicit dark one.
  for (const [theme, scheme] of [['light', 'dark'], [null, 'light']] as const) {
    expect(await read(theme, scheme, null)).toEqual(['#4f46e5', '#4338ca']);
    expect(await read(theme, scheme, 'green')).toEqual(['#2e6714', '#2e6714']);
  }
  expect(await read('dark', 'light', null)).toEqual(['#818cf8', '#818cf8']);
  expect(await read('dark', 'light', 'green')).toEqual(['#c4f0a8', '#c4f0a8']);
});

// The views whose panels only show with data in them: axe found skipped headings, scroll
// areas without keyboard access and an unnamed table column there, not on the views above.
// The tabs and the open run are separate tests, so that neither comes near the time limit.
const WITH_DATA = [
  { what: 'the views with data', views: WIDE_VIEWS.filter((v) => !v.query.includes('run=')) },
  { what: 'each view of an open run', views: WIDE_VIEWS.filter((v) => v.query.includes('run=')) },
];

for (const [width, theme] of [[390, 'light'], [1440, 'dark']] as const) {
  for (const { what, views } of WITH_DATA) {
    test(`a11y: ${width}px ${theme} theme, no axe finding in ${what}`, async ({ page }) => {
      test.setTimeout(120_000);
      await page.setViewportSize({ width, height: 900 });
      await page.emulateMedia({ colorScheme: theme });
      await page.addInitScript((t) => {
        try { localStorage.setItem('novafabric.theme', t); } catch { /* storage unavailable */ }
      }, theme);
      await mockApi(page, { ...VIEW_ROUTES, ...WIDE_VIEW_ROUTES, ...capsuleRoutes('run-001') });
      for (const { query, open, ready } of views) {
        await gotoDashboard(page, query);
        await open?.(page);
        await expect(ready(page), `${query} at ${width}px`).toBeVisible();
        await page.waitForLoadState('networkidle');
        expect(await viewViolations(page), `${query} at ${width}px ${theme}`).toEqual([]);
      }
    });
  }
}

/**
 * Text and controls that were cut off or covered on a small screen. 640 px is a
 * 1280 px window at 200 % zoom, 390 px a phone.
 */
for (const width of [390, 640] as const) {
  test.describe(`small screen, ${width}px`, () => {
    test.beforeEach(async ({ page }) => {
      await page.setViewportSize({ width, height: 800 });
      await mockApi(page, { ...VIEW_ROUTES, ...WIDE_VIEW_ROUTES });
    });

    const boxOf = async (l: Locator) => {
      const b = await l.boundingBox();
      expect(b, 'the element has a box').not.toBeNull();
      return b!;
    };

    test('Incidents: the title is readable and each header stands over its column', async ({ page }) => {
      await gotoDashboard(page, 'tab=incidents');
      const row = page.getByRole('row').nth(1);
      await expect(row).toContainText('Fixture incident');
      const headers = page.getByRole('row').first().getByRole('columnheader');
      const cells = row.getByRole('cell');
      expect((await boxOf(cells.first())).width).toBeGreaterThan(100);
      expect(await cells.count()).toBe(await headers.count());
      for (let i = 0; i < await headers.count(); i++) {
        const [h, c] = [await boxOf(headers.nth(i)), await boxOf(cells.nth(i))];
        expect(Math.abs(h.x - c.x), `column ${i}`).toBeLessThanOrEqual(1);
      }
    });

    test('Reports: "Run report" is inside the page', async ({ page }) => {
      await gotoDashboard(page, 'tab=reports');
      const b = await boxOf(page.getByRole('button', { name: /Run report|Loading/ }));
      expect(b.x + b.width).toBeLessThanOrEqual(width);
    });

    test('Compliance: the badges do not cover the title, and the fields stay in their card', async ({ page }) => {
      await gotoDashboard(page, 'tab=compliance');
      const title = await boxOf(page.getByRole('heading', { level: 2, name: 'Compliance' }));
      const badge = await boxOf(page.getByText('ADR-0054', { exact: true }).first());
      const apart = badge.y >= title.y + title.height || badge.x >= title.x + title.width;
      expect(apart, 'badge beside or below the title').toBe(true);
      const field = await boxOf(page.getByRole('combobox', { name: 'Deployment ID' }).first());
      expect(field.x + field.width).toBeLessThanOrEqual(width);
    });

    test('Commands: the command has room for its text', async ({ page }) => {
      await gotoDashboard(page, 'tab=commands');
      const code = page.locator('code').filter({ hasText: /^\s*nova / }).first();
      expect((await boxOf(code)).width).toBeGreaterThan(150);
    });

    test('Lineage: nothing lies over the mode buttons', async ({ page }) => {
      await gotoDashboard(page, 'tab=lineage');
      const all = page.getByRole('button', { name: 'All', exact: true });
      await expect(all).toBeVisible();
      await all.click({ trial: true });
      const legend = await boxOf(page.getByTestId('lineage-legend'));
      const mode = await boxOf(all);
      expect(mode.y + mode.height).toBeLessThanOrEqual(legend.y);
    });

    test('Trace: the bars and the durations have room', async ({ page }) => {
      await mockApi(page, { ...VIEW_ROUTES, ...WIDE_VIEW_ROUTES, ...capsuleRoutes('run-001') });
      await gotoDashboard(page, 'tab=runs&run=run-001&view=trace');
      const timeline = page.getByText('timeline', { exact: true });
      expect((await boxOf(timeline)).width).toBeGreaterThan(80);
      // The columns may scroll sideways in their own box.
      const dur = page.getByText('dur', { exact: true });
      await dur.scrollIntoViewIfNeeded();
      await expect(dur).toBeInViewport({ ratio: 1 });
    });

    test('Run files: the list of runs to compare with is not cut off', async ({ page }) => {
      await mockApi(page, { ...VIEW_ROUTES, ...WIDE_VIEW_ROUTES, ...capsuleRoutes('run-001') });
      await gotoDashboard(page, 'tab=runs&run=run-001');
      const open = page.getByRole('button', { name: 'Compare against…' });
      await open.click();
      const card = await boxOf(page.locator('section').filter({ has: open }).last());
      const field = await boxOf(page.getByRole('searchbox', { name: 'Filter runs to compare against' }));
      expect(field.x).toBeGreaterThanOrEqual(card.x);
      expect(field.x + field.width).toBeLessThanOrEqual(card.x + card.width);
    });

    test('Diff: a pair and a recent run show the short id, and do not leave their card', async ({ page }) => {
      await gotoDashboard(page, 'tab=diff');
      const recent = page.getByRole('button', { name: /^A: use .+ run-002 as run A$/ }).locator('xpath=..');
      await expect(recent).toContainText('run-002');
      await expect(recent).toContainText(/Jul/);
      const b = await boxOf(recent);
      expect(b.x + b.width).toBeLessThanOrEqual(width);
      const main = page.locator('#main-content');
      expect(await main.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    });

    test('Analytics: a chart is drawn at its own size, so its axis text is not scaled down', async ({ page }) => {
      const bucket = (day: number) => ({
        bucket: `2026-07-0${day}`, run_count: 8, failed_count: 1, model_call_count: 4, tool_call_count: 1,
        duration_ms_p50: 900, duration_ms_p95: 2400, duration_ms_max: 4100,
      });
      await mockApi(page, {
        ...VIEW_ROUTES,
        '/api/analytics/summary': {
          body: {
            buckets: [bucket(1), bucket(2)], since: '2026-07-01', until: null,
            totals: { run_count: 16, failed_count: 2, model_call_count: 8, tool_call_count: 2 },
          },
        },
      });
      await gotoDashboard(page, 'tab=analytics');
      const chart = page.getByRole('img', { name: 'Runs per day' });
      await expect(chart).toBeVisible();
      await expect.poll(() => chart.evaluate((el) => (el as SVGSVGElement).getScreenCTM()!.a)).toBeGreaterThan(0.95);
    });

    test('Home: the cards of one row start at the same height', async ({ page }) => {
      await gotoDashboard(page);
      const cards = page.locator('button:has(h2)');
      await expect(cards.nth(2)).toBeVisible();
      const tops = await cards.evaluateAll((els) => els.map((c) => {
        const [card, title] = [c.getBoundingClientRect(), c.querySelector('h2')!.getBoundingClientRect()];
        return Math.round(title.top - card.top);
      }));
      expect(tops.length).toBeGreaterThan(2);
      expect(new Set(tops).size, JSON.stringify(tops)).toBe(1);
    });

    // A screen-reader-only label in a table is positioned against the page unless its scroll
    // box is positioned, and then widens the page.
    test('the views with data do not scroll sideways', async ({ page }) => {
      test.setTimeout(60_000);
      await mockApi(page, { ...VIEW_ROUTES, ...WIDE_VIEW_ROUTES, ...capsuleRoutes('run-001') });
      for (const { query, open, ready } of WIDE_VIEWS) {
        await gotoDashboard(page, query);
        await open?.(page);
        await expect(ready(page), query).toBeVisible();
        const over = await page.locator('#main-content').evaluate((el) => el.scrollWidth - el.clientWidth);
        expect(over, query).toBeLessThanOrEqual(1);
      }
    });

    test('the collapsed sidebar shows its whole logo', async ({ page }) => {
      await gotoDashboard(page);
      const logo = await boxOf(page.getByLabel('Dashboard navigation').getByLabel('NovaFabric'));
      expect(logo.x).toBeGreaterThanOrEqual(0);
    });
  });
}

// The canvas is dark in both themes: the light theme's accent is under 3:1 on it, and React
// Flow's stylesheet removes the outline of a focused node.
for (const theme of ['light', 'dark'] as const) {
  test(`Lineage, ${theme} theme: a focused node shows a ring that stands out from the canvas`, async ({ page }) => {
    await page.addInitScript((t) => {
      try { localStorage.setItem('novafabric.theme', t); } catch { /* storage unavailable */ }
    }, theme);
    await mockApi(page, VIEW_ROUTES);
    await gotoDashboard(page, 'tab=lineage');
    const node = page.locator('.react-flow__node').first();
    await expect(node).toBeVisible();
    // The keyboard was used last, so focus is shown.
    await page.keyboard.press('Tab');
    await node.focus();
    const seen = await node.evaluate((el) => {
      const lum = (c: string) => {
        const [r, g, b] = c.match(/[\d.]+/g)!.map(Number).map((v) => v / 255).map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
        return 0.2126 * r + 0.7152 * g + 0.0722 * b;
      };
      const [ring, canvas] = [getComputedStyle(el), getComputedStyle(el.closest('.react-flow')!)];
      const [a, b] = [lum(ring.outlineColor), lum(canvas.backgroundColor)].sort((x, y) => y - x);
      return { style: ring.outlineStyle, ratio: (a + 0.05) / (b + 0.05), canvas: canvas.backgroundColor };
    });
    expect(seen.style).toBe('solid');
    expect(seen.ratio, JSON.stringify(seen)).toBeGreaterThanOrEqual(3);
  });
}

const EDGE_TYPES = [
  'consumed', 'produced_by', 'replayed_from', 'evaluated_by', 'derived_from', 'attested_by',
  'contains', 'delegated_to', 'spawned', 'depends_on', 'migration_source', 'member_of_session',
  'read_memory', 'wrote_memory',
];

for (const theme of THEMES) {
  test(`Lineage, ${theme} theme: every type of edge stands out from the canvas`, async ({ page }) => {
    await page.addInitScript((t) => {
      try { localStorage.setItem('novafabric.theme', t); } catch { /* storage unavailable */ }
    }, theme);
    const edges = EDGE_TYPES.map((edge_type, i) => ({
      edge_id: `E${i}`, edge_type, source: 'run:run-001', target: `run:run-10${i}`, capsule_run_id: 'run-001',
      confidence: 'declared', created_at: '2026-07-22T10:00:00Z', direction: 'forward',
      schema_version: '1', emitter: { name: 'nova', version: '0.95.0' },
    }));
    await mockApi(page, { ...VIEW_ROUTES, '/api/lineage/edges': { body: { count: edges.length, total: edges.length, edges } } });
    await gotoDashboard(page, 'tab=lineage');
    const paths = page.locator('.react-flow__edge-path');
    await expect(paths).toHaveCount(EDGE_TYPES.length);
    const ratios = await paths.evaluateAll((els) => {
      const lum = (c: string) => {
        const [r, g, b] = c.match(/[\d.]+/g)!.map(Number).map((v) => v / 255).map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
        return 0.2126 * r + 0.7152 * g + 0.0722 * b;
      };
      const canvas = lum(getComputedStyle(els[0].closest('.react-flow')!).backgroundColor);
      return els.map((el) => {
        const line = lum(getComputedStyle(el).stroke);
        return (Math.max(line, canvas) + 0.05) / (Math.min(line, canvas) + 0.05);
      });
    });
    expect(Math.min(...ratios), ratios.map((r) => r.toFixed(2)).join(' ')).toBeGreaterThanOrEqual(3);
  });
}

// 1280 x 800 at 200 % zoom: the dialog is taller than the window.
test('zoomed to 200 %, a tall dialog shows its title and its buttons', async ({ page }) => {
  await page.setViewportSize({ width: 640, height: 400 });
  await mockApi(page, VIEW_ROUTES);
  await gotoDashboard(page, 'tab=registry');
  await page.getByRole('button', { name: /Register asset/ }).first().click();
  const dialog = page.getByRole('dialog');
  for (const part of [dialog.getByRole('heading').first(), dialog.getByRole('button', { name: 'Cancel' })]) {
    await part.scrollIntoViewIfNeeded();
    await expect(part).toBeInViewport({ ratio: 1 });
  }
});

test('forced colors: focus ring and control borders resolve to system colors', async ({ page }) => {
  await page.emulateMedia({ forcedColors: 'active' });
  await mockApi(page);
  await gotoDashboard(page, 'tab=runs');

  await page.keyboard.press('Tab');
  const skip = page.getByRole('link', { name: 'Skip to main content' });
  await expect(skip).toBeFocused();
  const outline = await skip.evaluate((el) => {
    const s = getComputedStyle(el);
    return { style: s.outlineStyle, width: parseFloat(s.outlineWidth) };
  });
  expect(outline.style).not.toBe('none');
  expect(outline.width).toBeGreaterThanOrEqual(2);

  const border = await page.getByRole('navigation').locator('button').first().evaluate((el) => {
    const s = getComputedStyle(el);
    return { style: s.borderTopStyle, width: parseFloat(s.borderTopWidth) };
  });
  expect(border.style).not.toBe('none');
  expect(border.width).toBeGreaterThan(0);
});

test('forced colors: the support handoff keeps visible control borders (#312)', async ({ page }) => {
  await page.emulateMedia({ forcedColors: 'active' });
  await mockApi(page, VIEW_ROUTES);
  await gotoDashboard(page, 'tab=ops');

  const help = page.getByRole('region', { name: 'Local troubleshooting' });
  const copy = help.getByRole('button', { name: `Copy ${OTLP_INSTALL}`, exact: true });
  await expect(copy).toBeVisible();
  const border = await copy.evaluate((el) => {
    const s = getComputedStyle(el);
    return { style: s.borderTopStyle, width: parseFloat(s.borderTopWidth) };
  });
  expect(border.style).not.toBe('none');
  expect(border.width).toBeGreaterThan(0);
  await page.waitForLoadState('networkidle');
  expect(await seriousViolations(page)).toEqual([]);
});

// High contrast. In forced colors the browser paints the system's palette, except where the page
// keeps its own colours (SVG paint, `forced-color-adjust`): there a text can end up unreadable.
// A picture of each view is kept with the results, for what axe cannot measure.
for (const theme of MAIN_THEMES) {
  for (const view of MAIN_VIEWS.filter((v) => !v.shellOnly)) {
    test(`forced colors, ${theme}: the text of ${view.name} keeps its contrast`, async ({ page }, info) => {
      await page.emulateMedia({ forcedColors: 'active' });
      for (const width of [390, 1440]) {
        await openMainView(page, view, width, theme);
        await page.screenshot({ path: info.outputPath(`${view.name}-${width}-${theme}.png`) });
        const { violations, incomplete } = await new AxeBuilder({ page }).withRules(['color-contrast']).analyze();
        // Text in exactly the colour of its background is listed as "incomplete", not as a violation.
        const unseen = incomplete.flatMap((r) => r.nodes.filter((n) => n.any.some((c) => c.data?.messageKey === 'equalRatio')));
        const failed = [...violations.flatMap((v) => v.nodes), ...unseen];
        expect(failed.map((n) => `${n.target.join(' ')} -- ${n.failureSummary}`), `${width}px`).toEqual([]);
      }
    });
  }
}

/**
 * The one sign of "selected" (global.css), as a browser draws it: a bar on every control whose ARIA
 * state says it is selected, inside that control. That each such control has the state is checked
 * in tests/unit/selected-state.test.ts.
 */
const SELECTED = ["[aria-pressed='true']", "[aria-current='true']", "[aria-current='page']",
  "[role='radio'][aria-checked='true']", "[role='tab'][aria-selected='true']", "[role='option'][aria-selected='true']"].join(', ');

const selectedBars = (page: Page) => page.locator(SELECTED).evaluateAll((els) => els.filter((el) => el.getClientRects().length > 0).map((el) => {
  const s = getComputedStyle(el, '::after');
  const probe = document.body.appendChild(document.createElement('i'));
  probe.style.color = 'Highlight';
  const system = getComputedStyle(probe).color;
  probe.remove();
  return {
    name: el.getAttribute('aria-label') ?? el.textContent?.trim().slice(0, 40), content: s.content, position: s.position,
    line: s.borderBottomStyle, thick: parseFloat(s.borderBottomWidth), wide: parseFloat(s.width),
    fits: parseFloat(s.width) <= el.getBoundingClientRect().width, system: s.borderBottomColor === system,
  };
}));

for (const forced of [false, true]) {
  test(`selected controls show the same bar${forced ? ', in forced colors too' : ''}`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    if (forced) await page.emulateMedia({ forcedColors: 'active' });
    await mockApi(page, { ...VIEW_ROUTES, ...WIDE_VIEW_ROUTES, ...capsuleRoutes('run-001') });
    // At least so many on each view: the sidebar's own, and the ones of the view.
    for (const [query, least] of [['tab=registry', 2], ['tab=reports', 2], ['tab=runs&run=run-001', 5], ['tab=runs&run=run-001&view=trace', 5], ['tab=analytics', 2]] as const) {
      await gotoDashboard(page, query);
      await expect.poll(async () => (await selectedBars(page)).length, query).toBeGreaterThanOrEqual(least);
      for (const bar of await selectedBars(page)) {
        expect(bar, `${query}: ${bar.name}`).toMatchObject({ content: '""', position: 'absolute', line: 'solid', fits: true });
        expect(bar.thick, `${query}: ${bar.name}`).toBeGreaterThanOrEqual(forced ? 3 : 2);
        expect(bar.wide, `${query}: ${bar.name}`).toBeGreaterThan(4);
        if (forced) expect(bar.system, `${query}: ${bar.name} takes the system's highlight colour`).toBe(true);
      }
    }
  });
}

test('selecting a control moves nothing', async ({ page }) => {
  await mockApi(page, { ...VIEW_ROUTES, ...WIDE_VIEW_ROUTES });
  await gotoDashboard(page, 'tab=analytics');
  const ranges = page.getByRole('button', { name: /^\d+d$/ });
  const boxes = () => ranges.evaluateAll((els) => els.map((el) => {
    const { x, y, width, height } = el.getBoundingClientRect();
    return [x, y, width, height];
  }));
  await expect(ranges.first()).toBeVisible();
  const before = await boxes();
  const next = ranges.and(page.locator('[aria-pressed="false"]')).first();
  const name = (await next.textContent())!.trim();
  await next.click();
  await expect(page.getByRole('button', { name, exact: true })).toHaveAttribute('aria-pressed', 'true');
  expect(await boxes()).toEqual(before);
});

test('support handoff: opened from the keyboard, takes focus, Escape returns it to the trigger (#312)', async ({ page }, testInfo) => {
  await mockApi(page, {
    '/api/admin/tokens': { body: { tokens: [], session_token_fingerprint: 'fp-test' } },
    '/api/admin/roles': { body: { server_mode: false, roles: [], message: 'Roles are not configured in local mode.' } },
    '/api/doctor': { body: DOCTOR_MISSING_EXTRA },
  });
  await gotoDashboard(page, 'tab=admin');

  const trigger = page.getByRole('button', { name: 'nova doctor', exact: true });
  await expect(trigger).toBeVisible();
  await trigger.focus();
  await page.keyboard.press('Enter');

  // Focus lands inside the panel, on its heading.
  const help = page.getByRole('region', { name: 'Local troubleshooting' });
  await expect(help.getByRole('heading', { name: 'Troubleshoot locally' })).toBeFocused();
  await expect(help).toContainText('not a failed check');
  await keepPictures(page, testInfo, 'missing-extra');

  // Tab reaches the panel's own copy-only controls, with a visible focus ring.
  await page.keyboard.press('Tab');
  const copy = help.getByRole('button', { name: `Copy ${OTLP_INSTALL}`, exact: true });
  await expect(copy).toBeFocused();
  expect(await copy.evaluate((el) => getComputedStyle(el).outlineStyle)).not.toBe('none');

  // Escape hands focus back to the control that ran the check; the guidance stays.
  await page.keyboard.press('Escape');
  await expect(trigger).toBeFocused();
  await expect(help).toBeVisible();
});

test('the shell has one h1 naming the current view, a main landmark and a skip link', async ({ page }) => {
  await mockApi(page);
  await gotoDashboard(page, 'tab=runs');

  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Runs');
  await expect(page.getByRole('main')).toBeVisible();

  // First Tab from the top of the page lands on the skip link; activating it moves focus to main.
  await page.keyboard.press('Tab');
  const skip = page.getByRole('link', { name: 'Skip to main content' });
  await expect(skip).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('main')).toBeFocused();
});

test('command palette: combobox semantics, focus stays inside, focus returns on close', async ({ page }) => {
  await mockApi(page);
  await gotoDashboard(page);

  await page.keyboard.press('Control+k');
  const palette = page.getByRole('dialog', { name: 'Command palette' });
  const input = palette.getByRole('combobox', { name: 'Search commands' });
  await expect(input).toBeFocused();
  await expect(palette.getByRole('listbox')).toBeVisible();

  const firstId = await palette.getByRole('option').first().getAttribute('id');
  await expect(input).toHaveAttribute('aria-activedescendant', firstId ?? '');
  await page.keyboard.press('ArrowDown');
  await expect(palette.getByRole('option').nth(1)).toHaveAttribute('aria-selected', 'true');

  // Tab must not leave the modal.
  await page.keyboard.press('Tab');
  await expect(input).toBeFocused();

  expect(await seriousViolations(page)).toEqual([]);

  await page.keyboard.press('Escape');
  await expect(palette).toBeHidden();
});

test('keyboard help dialog takes focus and closes with Escape', async ({ page }) => {
  await mockApi(page);
  await gotoDashboard(page);

  await page.keyboard.press('?');
  const help = page.getByRole('dialog', { name: 'Keyboard shortcuts' });
  await expect(help).toBeVisible();
  await expect(help.getByRole('button', { name: 'Close' })).toBeFocused();
  expect(await seriousViolations(page)).toEqual([]);

  await page.keyboard.press('Escape');
  await expect(help).toBeHidden();
});

test('single-key shortcuts can be turned off (WCAG 2.1.4)', async ({ page }) => {
  await mockApi(page);
  await gotoDashboard(page);

  await page.getByRole('button', { name: 'Appearance' }).click();
  await page.getByRole('checkbox', { name: /Single-key shortcuts/ }).uncheck();
  await page.keyboard.press('Escape');

  await page.keyboard.press('g');
  await page.keyboard.press('c');
  await expect(tabButton(page, 'Home')).toHaveAttribute('aria-current', 'page');

  // Ctrl+K is not a single-key shortcut and keeps working.
  await page.keyboard.press('Control+k');
  await expect(page.getByRole('dialog', { name: 'Command palette' })).toBeVisible();
});

test('reduced motion: nothing on the page moves, and without the setting it does', async ({ page }) => {
  await mockApi(page);
  await gotoDashboard(page, 'tab=runs');
  /** The longest transition or repeating animation of any element, in seconds. */
  const longest = () => page.evaluate(() => {
    let max = 0;
    for (const el of document.querySelectorAll('*')) {
      const s = getComputedStyle(el);
      const animated = s.animationName !== 'none' ? s.animationDuration : '0s';
      for (const d of `${s.transitionDuration},${animated}`.split(',')) max = Math.max(max, parseFloat(d));
    }
    return max;
  });
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  // The control: with nothing to stop, the check below could not fail.
  expect(await longest()).toBeGreaterThan(0.05);
  await page.emulateMedia({ reducedMotion: 'reduce' });
  expect(await longest()).toBeLessThan(0.01);
});
