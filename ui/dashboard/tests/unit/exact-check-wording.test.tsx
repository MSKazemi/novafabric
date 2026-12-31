/**
 * `--mode exact` re-runs nothing: it checks preconditions. An eligible capsule was told it
 * "meets all requirements for exact replay", which promises a re-run with the same output.
 */
import { render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { ExactResultPane } from '@/components/dashboard/tabs/runs/ReplayResultPanes';
import { buildActionMeta } from '@/components/dashboard/tabs/runs/actionMeta';
import type { ReplayResult } from '@/components/dashboard/tabs/runs/types';
import type { RunSummary } from '@/lib/api';

const text = (result: Partial<ReplayResult>) =>
  render(<ExactResultPane result={{ env_warnings: [], ...result } as unknown as ReplayResult} />).container.textContent ?? '';

const CHECKED = ['a command to re-run', 'deterministic environment lock', 'seed on every model call',
  'tool-schema drift', 'unreadable'];

describe('an eligible capsule', () => {
  const shown = () => text({ exact_eligible: true, exact_reasons: [], duration_ms: 1 });

  it('is told what was checked, every condition of it', () => {
    const said = shown();
    for (const condition of CHECKED) expect(said).toContain(condition);
  });

  it('is told that nothing was re-run and that the output may still differ', () => {
    const said = shown();
    expect(said).toContain('Nothing was re-run');
    expect(said).toContain('may answer differently, even with a seed');
    expect(said).not.toMatch(/meets all requirements/);
  });
});

describe('a capsule that is not eligible', () => {
  it('is told that it fails the preconditions, not what a replay would do', () => {
    const said = text({ exact_eligible: false, exact_reasons: ['no seed'], duration_ms: 1 });
    expect(said).toContain('does not meet the preconditions for an exact re-run. 1 issue found.');
  });
});

describe('the question before the check', () => {
  it('names the same conditions and says that nothing is re-run', () => {
    const meta = buildActionMeta({ run: { run_id: 'r1' } as RunSummary, action: 'exact' });
    const said = JSON.stringify(meta);
    for (const condition of CHECKED) expect(said).toContain(condition);
    expect(said).toContain('Nothing is re-run');
  });
});
