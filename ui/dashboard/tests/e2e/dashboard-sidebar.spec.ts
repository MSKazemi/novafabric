/**
 * Sidebar layout: the left panel must be wide enough for its own content, and
 * the hover shortcut hint must not paint on top of it.
 *
 * jsdom cannot catch either of these — it has no layout engine, so `scrollWidth`
 * and `getBoundingClientRect()` are meaningless there. Both regressions were
 * found by measuring in a real browser and are pinned here the same way.
 *
 * The bug: the `g x` shortcut hint was absolutely positioned at `right-2` and
 * faded in on hover, while the row's badge/count sat in flow at that same
 * right edge. Measured on the deployed v0.101.0 build: 14px of overlap on all
 * 36 rows; widening the sidebar to w-60 did not fix it (still 8px on the 19
 * rows with a badge or count), because the badge always ends 12px from the
 * row's edge and the hint 8px. The hint now has its own in-flow slot after the
 * badge (`data-shortcut-hint`), invisible until hover.
 */
import { test, expect } from '@playwright/test';
import { TOKEN, mockApi, nav } from './fixtures/dashboard';

test.describe('sidebar layout', () => {
  test('the expanded sidebar is wide enough for its content', async ({ page }) => {
    await mockApi(page);
    await page.goto(`/dashboard?token=${TOKEN}`);
    await expect(nav(page)).toBeVisible();

    const aside = page.locator('aside[aria-label="Dashboard navigation"]');
    const width = await aside.evaluate((el) => el.getBoundingClientRect().width);

    // w-60 = 15rem = 240px. The old w-52 (208px) left no gap between a row's
    // badge and the hover hint.
    expect(width).toBeGreaterThanOrEqual(240);
  });

  test('no sidebar text is truncated at the default width', async ({ page }) => {
    await mockApi(page);
    await page.goto(`/dashboard?token=${TOKEN}`);
    await expect(nav(page)).toBeVisible();

    const aside = page.locator('aside[aria-label="Dashboard navigation"]');
    // Expand every group so all labels are laid out.
    const headers = aside.locator('nav > div > button:first-child');
    for (let i = 0; i < (await headers.count()); i++) {
      const h = headers.nth(i);
      if ((await h.getAttribute('aria-expanded')) === 'false') await h.click();
    }

    const clipped = await aside.evaluate((el) =>
      [...el.querySelectorAll<HTMLElement>('span, code')]
        .filter((c) => c.children.length === 0 && (c.textContent ?? '').trim())
        .filter((c) => c.scrollWidth - c.clientWidth > 1)
        .map((c) => ({ text: (c.textContent ?? '').trim(), over: c.scrollWidth - c.clientWidth })),
    );

    expect(clipped).toEqual([]);
  });

  test('the hover shortcut hint never overlaps visible row content', async ({ page }) => {
    await mockApi(page);
    await page.goto(`/dashboard?token=${TOKEN}`);
    await expect(nav(page)).toBeVisible();

    const aside = page.locator('aside[aria-label="Dashboard navigation"]');
    const headers = aside.locator('nav > div > button:first-child');
    for (let i = 0; i < (await headers.count()); i++) {
      const h = headers.nth(i);
      if ((await h.getAttribute('aria-expanded')) === 'false') await h.click();
    }

    const rows = aside.locator('nav button[title]'); // tab rows carry a title; headers do not
    const total = await rows.count();
    expect(total).toBeGreaterThan(10);

    const collisions: unknown[] = [];
    let withBadge = 0;
    for (let i = 0; i < total; i++) {
      const row = rows.nth(i);
      const hint = row.locator('[data-shortcut-hint]');
      // Every row has exactly one hint, and hovering really shows it: a check
      // that skipped hidden or missing hints would pass with nothing measured.
      await expect(hint).toHaveCount(1);
      await expect(hint).toHaveText(/^g \S$/);
      await row.hover();
      await expect(hint).toHaveCSS('opacity', '0.6');

      const hit = await row.evaluate((btn) => {
        const kids = [...btn.children] as HTMLElement[];
        const hintEl = kids.find((c) => c.hasAttribute('data-shortcut-hint'))!;
        const a = hintEl.getBoundingClientRect();
        let others = 0;
        for (const c of kids) {
          if (c === hintEl) continue;
          const cs = getComputedStyle(c);
          if (cs.position === 'absolute') continue; // the active-row marker, no text
          if (parseFloat(cs.opacity) < 0.01) continue; // faded out on purpose
          if (!(c.textContent ?? '').trim()) continue;
          others++;
          // Compare against the painted glyphs, not the flex box: a `flex-1`
          // label spans the row even when its text is short.
          const r = document.createRange();
          r.selectNodeContents(c);
          const glyphs = r.getBoundingClientRect();
          r.detach();
          const box = glyphs.width > 0 ? glyphs : c.getBoundingClientRect();
          const overlap = Math.min(a.right, box.right) - Math.max(a.left, box.left);
          if (overlap > 0) {
            return { others, hit: { row: (btn.textContent ?? '').trim(), over: (c.textContent ?? '').trim(), overlap } };
          }
        }
        return { others, hit: null };
      });
      if (hit.others > 1) withBadge++; // label + badge/count
      if (hit.hit) collisions.push(hit.hit);
    }

    expect(collisions).toEqual([]);
    // The rows the old layout broke (a badge or a count next to the label) were
    // really measured: 19 of them with the fixture counts.
    expect(withBadge).toBeGreaterThanOrEqual(19);
  });

  // Not the overlap guard (the test above is; the old absolutely positioned
  // hint moved nothing either). This pins the other half of the fix's
  // contract: showing the hint must not hide, insert or reflow row content.
  test('showing the hover hint does not reflow the row', async ({ page }) => {
    await mockApi(page);
    await page.goto(`/dashboard?token=${TOKEN}`);
    await expect(nav(page)).toBeVisible();

    const aside = page.locator('aside[aria-label="Dashboard navigation"]');
    // Seal carries a badge (SoD); `g s` opens its group and selects it.
    await page.keyboard.press('g');
    await page.keyboard.press('s');
    const row = aside.getByRole('button', { name: /^Seal/ });
    await expect(row).toBeVisible();

    const boxes = () =>
      row.evaluate((btn) =>
        [...btn.children].map((c) => {
          const r = c.getBoundingClientRect();
          return [Math.round(r.left), Math.round(r.width)];
        }),
      );
    await page.mouse.move(0, 0);
    const before = await boxes();
    await row.hover();
    await expect(row.locator('[data-shortcut-hint]')).toHaveCSS('opacity', '0.6');
    expect(await boxes()).toEqual(before);
  });

  test('a keyboard-focused row shows its shortcut hint', async ({ page }) => {
    await mockApi(page);
    await page.goto(`/dashboard?token=${TOKEN}`);
    await expect(nav(page)).toBeVisible();

    const aside = page.locator('aside[aria-label="Dashboard navigation"]');
    await page.keyboard.press('g');
    await page.keyboard.press('s');
    const row = aside.getByRole('button', { name: /^Seal/ });
    await expect(row).toBeVisible();
    await page.mouse.move(0, 0); // nothing hovered: only focus can show the hint
    const hint = row.locator('[data-shortcut-hint]');
    await expect(hint).toHaveCSS('opacity', '0');

    await row.focus(); // after keyboard input, so the browser treats it as :focus-visible
    await expect(row).toBeFocused();
    expect(await row.evaluate((el) => el.matches(':focus-visible'))).toBe(true);
    await expect(hint).toHaveCSS('opacity', '0.6');
  });

  test('the auto-opened group closes again when you navigate out of it', async ({ page }) => {
    // Keyboard navigation only — no group header is ever clicked, so Overview
    // stays under the sidebar's control and must tidy itself away. This is the
    // property dashboard-shell.spec.ts used to assert before `revealTab`'s
    // header-clicking made that test's Overview user-owned.
    await mockApi(page);
    await page.goto(`/dashboard?token=${TOKEN}`);
    await expect(nav(page)).toBeVisible();

    const aside = page.locator('aside[aria-label="Dashboard navigation"]');
    await expect(aside.getByRole('button', { name: 'Home' })).toBeVisible();

    // `g` then `g` → Registry, which lives in 'Govern & Promote'.
    await page.keyboard.press('g');
    await page.keyboard.press('g');

    await expect(aside.getByRole('button', { name: 'Registry' })).toHaveAttribute('aria-current', 'page');
    // Overview released: its rows leave the DOM entirely.
    await expect(aside.getByRole('button', { name: 'Home' })).toHaveCount(0);
  });

  test('every group, including the one holding the active tab, can be collapsed', async ({ page }) => {
    await mockApi(page);
    await page.goto(`/dashboard?token=${TOKEN}`);
    await expect(nav(page)).toBeVisible();

    const aside = page.locator('aside[aria-label="Dashboard navigation"]');
    // 'Home' is active on boot and lives in Overview, which starts expanded.
    const overview = aside.locator('nav > div > button:first-child').first();
    await expect(overview).toHaveAttribute('aria-expanded', 'true');
    await expect(aside.getByRole('button', { name: 'Analytics' })).toBeVisible();

    await overview.click();

    await expect(overview).toHaveAttribute('aria-expanded', 'false');
    await expect(aside.getByRole('button', { name: 'Analytics' })).toHaveCount(0);
  });
});
