/**
 * Waiting for a view that reads the server in several steps (a page, the next
 * page, then one row's detail) without a clock. `findBy*` and `waitFor` give up
 * after one second in all, which a busy machine spends on rendering alone.
 */
import { act } from '@testing-library/react';
import { vi } from 'vitest';

/** Turns in a row that must change nothing before the view counts as done. */
const QUIET_TURNS = 3;

/**
 * Lets a mounted view finish what it started. Each turn of the event loop runs
 * the answers, effects and renders that are pending; the view is done when it
 * stops asking the stubbed `fetch` and stops changing the page. A request that
 * is never answered is not waited for. Vitest's own test timeout bounds it.
 */
export async function settle(): Promise<void> {
  const fetch = vi.mocked(globalThis.fetch);
  let last = '';
  for (let quiet = 0; quiet < QUIET_TURNS;) {
    await act(async () => { await new Promise((turn) => setTimeout(turn, 0)); });
    const now = `${fetch.mock.calls.length}\n${document.body.innerHTML}`;
    quiet = now === last ? quiet + 1 : 0;
    last = now;
  }
}
