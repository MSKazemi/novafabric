/** Finds what makes a page scroll sideways. */
import type { Page } from '@playwright/test';

/**
 * Elements whose right edge lies beyond the viewport and which are not inside a
 * container that scrolls on its own. Returned as short selectors for the failure message.
 */
export async function pageLevelOverflow(page: Page): Promise<{ scrollWidth: number; clientWidth: number; offenders: string[] }> {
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
