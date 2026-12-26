/**
 * The Capture tab's static text matches what `nova capture` does: what it records, the screens
 * the dashboard has, and a starter Dockerfile NovaFabric can be installed in.
 */
import { act, cleanup, render } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    listRuns: async () => ({ runs: [] }),
    listAdapters: async () => ({ adapters: [] }),
  },
}));

import CaptureTab from '@/components/dashboard/tabs/CaptureTab';

/** Renders the tab, lets its first reads settle, and returns its text. */
const page = async () => {
  const view = await act(async () => render(<CaptureTab />));
  return view.container.textContent ?? '';
};

afterEach(cleanup);

describe('Capture tab static claims', () => {
  it.each([
    ['the hierarchy view as not built', /hierarchy view is planned/i],
    ['full semantic-convention coverage', /Full OTel/i],
    ['that every model or tool call is recorded', /All (LLM model|tool\/function) calls/],
    ['GPU details nothing collects', /GPU/],
    ['output kept as a digest only', /stdout\/stderr digest/],
    ['a Python too old to install NovaFabric', /python:3\.(9|10|11)\b/],
  ])('does not claim %s', async (_what, claim) => {
    expect(await page()).not.toMatch(claim);
  });

  it('points to the parent/child tree on the Runs tab', async () => {
    expect(await page()).toMatch(/Runs tab loads this tree/);
  });
});
