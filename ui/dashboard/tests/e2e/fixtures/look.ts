/** Checks that a change of the design tokens does not change what a screen looks like. */
import { expect, type Locator, type Page } from '@playwright/test';

/**
 * The element takes its colour from the state token `state`, and that colour is the one of `base`:
 * what it looked like when it named `base` itself.
 */
export async function expectStateColour(element: Locator, state: string, base: string): Promise<void> {
  const colour = () => element.evaluate((node) => getComputedStyle(node).color);
  await expect(element).toBeVisible();
  const baseColour = await element.evaluate((node, name) => {
    const probe = node.appendChild(document.createElement('i'));
    probe.style.color = `var(${name})`;
    const value = getComputedStyle(probe).color;
    probe.remove();
    return value;
  }, base);
  await expect.poll(colour).toBe(baseColour);
  const root = element.page().locator('html');
  await root.evaluate((html, name) => html.style.setProperty(name, 'rgb(1, 2, 3)'), state);
  await expect.poll(colour).toBe('rgb(1, 2, 3)');
  await root.evaluate((html, name) => html.style.removeProperty(name), state);
  await expect.poll(colour).toBe(baseColour);
}

/**
 * Nothing on this screen reads the removed tokens: with wild values for them, in both densities,
 * no element moves or changes colour or timing. `control` shows that the probe sees a token that is read.
 */
export async function expectTokensUnread(page: Page): Promise<void> {
  const result = await page.evaluate(() => {
    const look = () => [...document.querySelectorAll('body, body *')].map((el) => {
      const s = getComputedStyle(el);
      const r = el.getBoundingClientRect();
      return [r.x, r.y, r.width, r.height, s.color, s.backgroundColor, s.borderTopColor,
        s.transitionTimingFunction, s.animationTimingFunction].join('|');
    });
    const add = (css: string) => {
      const style = document.head.appendChild(document.createElement('style'));
      style.textContent = css;
      return style;
    };
    const changedBy = (css: string) => {
      const before = look();
      const style = add(css);
      const after = look();
      style.remove();
      return before.filter((row, i) => row !== after[i]).length;
    };
    const html = document.documentElement;
    const density = html.getAttribute('data-density');
    // A running transition would still report the old value, and hide a change.
    const still = add('*, *::before, *::after { transition-duration: 0s !important; }');
    const removed = [null, 'compact'].map((value) => {
      if (value) html.setAttribute('data-density', value);
      else html.removeAttribute('data-density');
      return changedBy(':root { --row-h: 400px !important; --color-surface-active: rgb(255, 0, 0) !important; --ease: steps(2) !important; }');
    });
    // `!important`: the light theme's rules are more specific than `:root`.
    const control = changedBy(':root { --color-text: rgb(255, 0, 0) !important; --color-text-muted: rgb(255, 0, 0) !important; }');
    if (density) html.setAttribute('data-density', density);
    else html.removeAttribute('data-density');
    still.remove();
    return { removed, control };
  });
  expect(result.removed).toEqual([0, 0]);
  expect(result.control).toBeGreaterThan(0);
}
