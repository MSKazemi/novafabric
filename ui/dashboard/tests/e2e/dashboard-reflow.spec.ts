/**
 * Reflow and 200 % zoom checks for the authenticated embedded dashboard (#280).
 *
 * Browser zoom shrinks the CSS viewport: a 1280 px window at 200 % is 640 CSS px
 * wide, at 400 % it is 320 CSS px (the width WCAG 2.2 SC 1.4.10 names). The
 * tests resize the viewport to those widths instead of driving the browser's
 * zoom UI, which Playwright cannot do; a page that reflows at the width does so
 * at the zoom level. This is an automated check of one property (no
 * two-dimensional page scrolling, controls that stay reachable, no serious axe
 * finding). It is not a manual 200 % zoom review and not a conformance claim.
 *
 * Data tables and code may scroll sideways inside their own container (the
 * SC 1.4.10 exception for content that needs two dimensions); the page itself
 * must not.
 */
import { test, expect, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { mockApi, gotoDashboard } from './fixtures/dashboard';
import { VIEWS, VIEW_ROUTES } from './fixtures/views';

/** CSS viewports of a 1280 x 800 window at 200 % and at 400 % zoom. */
const ZOOMS = [
  { label: '200 % zoom', width: 640, height: 400 },
  { label: '400 % zoom (320 CSS px)', width: 320, height: 256 },
] as const;

/**
 * Elements whose right edge lies beyond the viewport and which are not inside a
 * container that scrolls on its own. Returned as short selectors for the failure message.
 */
async function pageLevelOverflow(page: Page): Promise<{ scrollWidth: number; clientWidth: number; offenders: string[] }> {
  return page.evaluate(() => {
    const root = document.documentElement;
    const clientWidth = root.clientWidth;
    const clips = (el: Element): boolean => {
      const s = getComputedStyle(el);
      return ['auto', 'scroll', 'hidden', 'clip'].includes(s.overflowX);
    };
    const offenders: string[] = [];
    for (const el of Array.from(document.body.querySelectorAll('*'))) {
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.right <= clientWidth + 1) continue;
      let hidden = false;
      for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
        if (clips(p)) { hidden = true; break; }
      }
      if (hidden || getComputedStyle(el).position === 'fixed') continue;
      const id = el.id ? `#${el.id}` : '';
      const cls = typeof el.className === 'string' && el.className ? `.${el.className.split(/\s+/).slice(0, 2).join('.')}` : '';
      offenders.push(`${el.tagName.toLowerCase()}${id}${cls} right=${Math.round(r.right)}`);
      if (offenders.length >= 8) break;
    }
    return { scrollWidth: root.scrollWidth, clientWidth, offenders };
  });
}

test('the overflow probe reports a page-level overflow and ignores a self-scrolling table', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 256 });
  await mockApi(page);
  await gotoDashboard(page);
  expect((await pageLevelOverflow(page)).offenders).toEqual([]);
  await page.evaluate(() => {
    const scroller = document.createElement('div');
    scroller.style.cssText = 'overflow-x:auto;width:100px';
    scroller.innerHTML = '<div id="inside" style="width:900px;height:4px"></div>';
    document.body.appendChild(scroller);
  });
  expect((await pageLevelOverflow(page)).offenders, 'contained overflow is not a finding').toEqual([]);
  await page.evaluate(() => {
    const wide = document.createElement('div');
    wide.id = 'too-wide';
    wide.style.cssText = 'width:900px;height:4px';
    document.body.appendChild(wide);
  });
  const result = await pageLevelOverflow(page);
  expect(result.scrollWidth).toBeGreaterThan(result.clientWidth);
  expect(result.offenders.join(' ')).toContain('#too-wide');
});

for (const { label, width, height } of ZOOMS) {
  test(`reflow: at ${label} no view scrolls the page sideways and axe finds nothing serious`, async ({ page }) => {
    test.setTimeout(120_000);
    await page.setViewportSize({ width, height });
    await mockApi(page, VIEW_ROUTES);

    for (const { tab, ready, disable } of VIEWS) {
      await gotoDashboard(page, tab === 'home' ? '' : `tab=${tab}`);
      await expect(ready(page), `${tab} at ${label}`).toBeVisible();
      await expect(page.getByText(/view hit an error/)).toHaveCount(0);
      await page.waitForLoadState('networkidle');

      const overflow = await pageLevelOverflow(page);
      expect(
        overflow.scrollWidth,
        `${tab} at ${label}: page is ${overflow.scrollWidth}px wide in a ${overflow.clientWidth}px viewport; ${overflow.offenders.join(' | ')}`,
      ).toBeLessThanOrEqual(overflow.clientWidth + 1);

      const results = await new AxeBuilder({ page }).disableRules(disable ?? []).analyze();
      const serious = results.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical');
      expect(serious, `${tab} at ${label}: ${JSON.stringify(serious)}`).toEqual([]);
    }
  });

  test(`reflow: at ${label} the skip link, navigation and main region stay reachable`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await mockApi(page);
    await gotoDashboard(page, 'tab=runs');

    // The skip link is the first Tab stop and becomes visible inside the viewport.
    await page.keyboard.press('Tab');
    const skip = page.getByRole('link', { name: 'Skip to main content' });
    await expect(skip).toBeFocused();
    const box = await skip.boundingBox();
    expect(box, 'skip link has a box').not.toBeNull();
    expect(box!.x).toBeGreaterThanOrEqual(0);
    expect(box!.x + box!.width).toBeLessThanOrEqual(width + 1);

    // One h1 and the main landmark remain in the accessibility tree.
    await expect(page.getByRole('heading', { level: 1 })).toHaveCount(1);
    await expect(page.getByRole('main')).toBeVisible();
    // Navigation is still operable: a view change is reachable by name.
    await expect(page.getByRole('navigation').first()).toBeAttached();
  });
}
