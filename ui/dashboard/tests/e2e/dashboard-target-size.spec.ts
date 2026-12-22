/**
 * WCAG 2.2 AA 2.5.8 "Target Size (Minimum)" on the Runs view.
 *
 * axe's `target-size` rule is switched off by default, so none of the other axe
 * specs checks it. It is enabled here, for the views listed below, with no
 * suppression: a pointer target smaller than 24 x 24 CSS px that is not spaced
 * 24 px clear of its neighbours is a finding to fix. This is one WCAG 2.2
 * success criterion on the views listed here, not a conformance claim.
 */
import { test, expect, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { mockApi, gotoDashboard } from './fixtures/dashboard';
import { VIEWS, VIEW_ROUTES } from './fixtures/views';

const CHECKED = ['runs'] as const;

async function targetSizeViolations(page: Page) {
  const results = await new AxeBuilder({ page }).withRules(['target-size']).analyze();
  return results.violations.map((v) => ({
    id: v.id,
    targets: v.nodes.map((n) => `${n.target.join(' ')} -- ${n.any.map((c) => c.message).join('; ')}`),
  }));
}

for (const width of [768, 1024] as const) {
  for (const name of CHECKED) {
    test(`target size: ${name} view at ${width}px has no target under 24 px`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await mockApi(page, VIEW_ROUTES);
      const view = VIEWS.find((v) => v.tab === name)!;
      await gotoDashboard(page, `tab=${name}`);
      await expect(view.ready(page)).toBeVisible();
      await page.waitForLoadState('networkidle');
      expect(await targetSizeViolations(page), `${name} at ${width}px`).toEqual([]);
    });
  }
}
