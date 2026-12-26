/**
 * Two rendered views use no design token that tokens.css does not declare, so removing a token
 * nothing reads cannot change how they look. A `var()` of a missing token paints nothing.
 */
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/lib/api', () => ({
  api: {
    getStats: () => new Promise(() => {}),
    listRuns: () => new Promise(() => {}),
    listEvidence: () => new Promise(() => {}),
    searchRuns: async () => ({ items: [], next_cursor: null, total_approx: 0 }),
    suggestFilterValues: async () => ({ dimension: '', values: [], truncated: false, since: '', until: '' }),
  },
  FILTER_DIMENSIONS: ['status', 'model'],
  getConnection: () => ({ token: null, base: '' }),
  openManagedRunStream: () => ({ close: () => {} }),
  ServeApiError: class ServeApiError extends Error {},
}));

import HomeTab from '@/components/dashboard/tabs/HomeTab';
import RunsTab from '@/components/dashboard/tabs/RunsTab';

const STYLES = join(process.cwd(), 'src/styles');
const declared = new Set(
  (readdirSync(STYLES, { recursive: true }) as string[])
    .filter((f) => f.endsWith('.css'))
    .flatMap((f) => [...readFileSync(join(STYLES, f), 'utf8').matchAll(/(?<![\w-])(--[\w-]+)\s*:/g)].map((m) => m[1]!)),
);

/** Tokens named by the classes and inline styles of the rendered page. */
function tokensRead(root: Element): string[] {
  const names = [root, ...root.querySelectorAll('*')].flatMap((el) =>
    [...`${el.getAttribute('class') ?? ''} ${el.getAttribute('style') ?? ''}`.matchAll(/(?:var)?\((--(?:color|text|radius|shadow|duration|ease|row|font)[\w-]*)/g)]
      .map((m) => m[1]!));
  return [...new Set(names)];
}

describe('rendered views read declared tokens only', () => {
  it.each([
    ['Home', () => <HomeTab onNavigate={() => {}} />, () => screen.findByText('System Health')],
    ['Runs', () => <RunsTab onFlash={() => {}} refreshTick={0} />, () => screen.findByRole('combobox', { name: 'Filter runs' })],
  ])('%s', async (_name, view, ready) => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ ok: true, version: '1' }))));
    window.history.replaceState({}, '', '/dashboard');
    const { container } = render(view());
    await ready();
    const read = tokensRead(container);
    expect(read.length).toBeGreaterThan(3);
    expect(read.filter((t) => !declared.has(t))).toEqual([]);
    vi.unstubAllGlobals();
  });
});
