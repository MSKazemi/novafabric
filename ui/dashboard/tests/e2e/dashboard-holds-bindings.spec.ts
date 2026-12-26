/**
 * Holds tab with a retention binding that holds and a policy that cannot be read: neither reads
 * as "no holds", there is nothing to release, and the page fits 1440 and 390 px (axe).
 */
import { test, expect } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { gotoDashboard, mockApi } from './fixtures/dashboard';
import { pageLevelOverflow } from './fixtures/overflow';

const HELD = {
  total_active: 0,
  registries: [],
  binding_holds: [{ hold_id: 'binding:prod/keep-financial-records-7y', registry: 'prod', binding_id: 'keep-financial-records-7y' }],
  binding_holds_unknown: [{ registry: 'eu', binding_id: null, reason: 'the retention policy cannot be read' }],
};

for (const [width, height] of [[1440, 900], [390, 844]] as const) {
  test(`binding holds are shown and are not "no holds" at ${width}px`, async ({ page }, info) => {
    await page.setViewportSize({ width, height });
    await mockApi(page, { '/api/holds': { body: HELD } });
    await gotoDashboard(page, 'tab=holds');
    const main = page.locator('main');
    const list = main.getByRole('list', { name: 'Retention bindings with a legal hold' });
    await expect(list).toContainText('binding:prod/keep-financial-records-7y');
    await expect(list.getByRole('button')).toHaveCount(0);
    await expect(main).toContainText('eu: the retention policy cannot be read');
    await expect(main).not.toContainText(/no active (legal )?holds/i);
    expect((await pageLevelOverflow(page)).offenders).toEqual([]);
    const results = await new AxeBuilder({ page }).include('main').analyze();
    expect(results.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical')).toEqual([]);
    await info.attach(`holds-bindings-${width}`, { body: await page.screenshot(), contentType: 'image/png' });
  });
}
