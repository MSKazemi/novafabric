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

async function seriousViolations(page: Page, disable: string[] = []) {
  const results = await new AxeBuilder({ page }).disableRules(disable).analyze();
  const serious = results.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical');
  if (serious.length > 0) console.log('axe violations:', JSON.stringify(serious, null, 2));
  return serious;
}

const EDGE = (id: string, source: string, target: string) => ({
  edge_id: id, edge_type: 'consumed', source, target, capsule_run_id: 'run-001',
  confidence: 'declared', created_at: '2026-07-22T10:00:00Z', direction: 'forward',
  schema_version: '1', emitter: { name: 'nova', version: '0.95.0' },
});

/** The install command `nova doctor --check-extras` prints for the otlp extra. */
const OTLP_INSTALL = "pip install 'novafabric[otlp]'";

/**
 * A doctor result whose checks are all ok but which reports one optional extra
 * as not installed: the Ops tab then shows the support handoff in its
 * `missing-extra` state (#312), with a copy-only install command.
 */
const DOCTOR_MISSING_EXTRA = {
  ok: true,
  checks: [{ name: 'capsule_dir', ok: true, detail: '/tmp/capsules' }],
  extras: [
    { name: 'otlp', installed: false, requires: ['opentelemetry-proto'], missing: ['opentelemetry-proto'], install: OTLP_INSTALL },
    { name: 'serve', installed: true, requires: ['fastapi'], missing: [], install: "pip install 'novafabric[serve]'" },
  ],
};

/** Data for the views whose routes the default fixture table does not answer. */
const VIEW_ROUTES = {
  '/api/doctor': { body: DOCTOR_MISSING_EXTRA },
  '/api/lineage/edges': {
    body: { count: 2, total: 2, edges: [EDGE('E1', 'asset:dataset/a', 'run:run-001'), EDGE('E2', 'run:run-001', 'asset:model/b')] },
  },
  '/api/audit': {
    body: {
      count: 1, next_cursor: null,
      entries: [{ ts: '2026-07-22T10:00:00Z', action: 'serve.start', result: 'ok', cli_equivalent: 'nova serve' }],
    },
  },
};

/**
 * Each view, and one element only that view renders once its data has loaded.
 * axe runs only after that element is visible: an error boundary, an error
 * banner or a loading fallback would otherwise pass the scan with nothing in it
 * (the shell's h1 names the view even then).
 */
const VIEWS: Array<{ tab: string; ready: (page: Page) => Locator; disable?: string[] }> = [
  { tab: 'home', ready: (p) => p.getByRole('heading', { name: 'System Health' }) },
  { tab: 'runs', ready: (p) => p.getByRole('button', { name: /python job_1\.py/ }) },
  { tab: 'evidence', ready: (p) => p.getByRole('region', { name: 'Evidence bundles' }) },
  { tab: 'compliance', ready: (p) => p.getByRole('tablist', { name: 'Compliance areas' }) },
  { tab: 'diff', ready: (p) => p.getByRole('searchbox', { name: 'Filter recent runs' }) },
  { tab: 'audit', ready: (p) => p.getByRole('row', { name: /serve\.start/ }) },
  // The local troubleshooting / support handoff panel (#312), in its missing-extra state.
  {
    tab: 'ops',
    ready: (p) => p.getByRole('region', { name: 'Local troubleshooting' })
      .getByRole('button', { name: `Copy ${OTLP_INSTALL}`, exact: true }),
  },
  // Same React Flow exemptions as a11y.spec.ts, scoped to the one view that renders it.
  {
    tab: 'lineage',
    ready: (p) => p.getByRole('region', { name: 'Lineage explorer' }),
    disable: ['duplicate-id-active', 'aria-prohibited-attr'],
  },
];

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
        expect(await seriousViolations(page, disable), `${tab} at ${width}px ${theme}`).toEqual([]);
      }
    });
  }
}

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

test('support handoff: opened from the keyboard, takes focus, Escape returns it to the trigger (#312)', async ({ page }) => {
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

test('reduced motion: the dashboard renders with prefers-reduced-motion', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await mockApi(page);
  await gotoDashboard(page, 'tab=runs');
  // The global CSS rule collapses transitions to ~0ms.
  const duration = await page.getByRole('navigation').evaluate((el) => {
    const btn = el.querySelector('button');
    return btn ? getComputedStyle(btn).transitionDuration : '0s';
  });
  expect(duration.split(',').every((d) => parseFloat(d) < 0.01)).toBe(true);
});
