/**
 * Keyboard helpers for the browser specs: press Tab until a control has focus and
 * check that every stop on the way is on screen and drawn with a focus indicator.
 */
import { expect, type Locator, type Page } from '@playwright/test';

/** What a Tab stop looks like to a sighted keyboard user. */
interface FocusStop {
  where: string;
  onScreen: boolean;
  indicator: 'outline' | 'ring' | 'accent-border' | 'none';
}

/**
 * Read the focused element: where it is, whether it is on screen, and how its
 * focus is drawn. Runs in the page; `none` means nothing marks the focus.
 */
export function readFocus(page: Page): Promise<FocusStop | null> {
  return page.evaluate(() => {
    const el = document.activeElement as HTMLElement | null;
    if (!el || el === document.body || el === document.documentElement) return null;
    const r = el.getBoundingClientRect();
    const onScreen = r.width > 0 && r.height > 0
      && r.bottom > 0 && r.right > 0 && r.top < window.innerHeight && r.left < window.innerWidth;
    const s = getComputedStyle(el);
    let indicator: 'outline' | 'ring' | 'accent-border' | 'none' = 'none';
    if (s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) > 0) indicator = 'outline';
    // A Tailwind ring is a box-shadow with no offset and no blur, only spread.
    else if (/0px 0px 0px [1-9]/.test(s.boxShadow)) indicator = 'ring';
    else {
      const probe = document.createElement('span');
      probe.style.color = 'var(--color-accent)';
      document.body.appendChild(probe);
      const accent = getComputedStyle(probe).color;
      probe.remove();
      if (parseFloat(s.borderTopWidth) > 0 && s.borderTopColor === accent) indicator = 'accent-border';
    }
    const labelled = el.id ? document.querySelector(`label[for="${CSS.escape(el.id)}"]`)?.textContent : null;
    const name = (el.getAttribute('aria-label') ?? labelled ?? el.getAttribute('title') ?? el.textContent ?? '')
      .replace(/\s+/g, ' ').trim().slice(0, 60);
    const type = el instanceof HTMLInputElement ? `[type=${el.type}]` : '';
    const role = (el.getAttribute('role') ?? el.tagName.toLowerCase()) + type;
    return { where: `${role} "${name}"`, onScreen, indicator };
  });
}

/** What is wrong with a Tab stop, or null when a sighted keyboard user can see it. */
function stopProblem(stop: FocusStop | null): string | null {
  if (!stop) return 'focus fell to the page body';
  if (!stop.onScreen) return `focused ${stop.where} is not on screen`;
  if (stop.indicator === 'none') return `focused ${stop.where} has no visible focus indicator`;
  return null;
}

/** Fails on a Tab stop that is off screen or has no visible focus indicator. */
export function expectVisibleStop(stop: FocusStop | null, step: string) {
  expect(stopProblem(stop), step).toBeNull();
}

async function isFocused(target: Locator): Promise<boolean> {
  if ((await target.count()) === 0) return false;
  return target.first().evaluate((el) => el === document.activeElement);
}

/**
 * Press Tab (or Shift+Tab) until `target` has focus, checking that every stop
 * on the way is visible. Fails if the target is not reached within `max` stops.
 */
export async function tabTo(page: Page, target: Locator, step: string, { back = false, max = 160 } = {}) {
  // Every stop is checked; all problems on the way are reported together.
  const problems: string[] = [];
  for (let i = 1; i <= max; i += 1) {
    await page.keyboard.press(back ? 'Shift+Tab' : 'Tab');
    const problem = stopProblem(await readFocus(page));
    if (problem) problems.push(`stop ${i}: ${problem}`);
    if (await isFocused(target)) {
      expect(problems, `${step}: Tab stops a keyboard user cannot see`).toEqual([]);
      return;
    }
  }
  throw new Error(`${step}: not reached with ${back ? 'Shift+Tab' : 'Tab'} in ${max} stops\n${problems.join('\n')}`);
}
