/**
 * What the report says was not compared, beyond single pairs.
 *
 * `GET /api/diff` carries `records_not_captured`, `request_settings_not_compared`
 * and `request_settings_other_key` when they apply, and `nova diff` prints each as
 * a sentence (`diff/_format.py`). A view that leaves them out makes a comparison
 * with uncompared parts look complete.
 */
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import { adaptDiffReport } from '@/components/dashboard/tabs/DiffTab';
import AlignedDiffView from '@/components/diff/AlignedDiffView';
import { DiffSection } from '@/components/replay/ReplayViewer';

afterEach(cleanup);

/** `/api/diff` as the server sends it: each note is a top-level key, absent when empty. */
function response(notes: Record<string, unknown> = {}) {
  return {
    run_a_id: 'RUN-A',
    run_b_id: 'RUN-B',
    report: {
      run_a_id: 'RUN-A', run_b_id: 'RUN-B', env_changes: [], model_call_pairs: [],
      tool_call_pairs: [], output_changes: [], first_divergence: null,
      records_not_captured: {}, request_settings_not_compared: [], request_settings_other_key: [],
    },
    has_changes: false,
    complete: !notes.records_not_captured,
    content_not_comparable: 0,
    ...notes,
  };
}

const NOT_RECORDED = 'Request settings that a run did not record (an older capsule, a value with no JSON form such as a generator, or no digest key), not compared: ';
const OTHER_KEY = 'Request settings digested under different content-digest keys, not compared: ';
const SAME_KEY = '. To compare them, capture both runs with the same $NOVAFABRIC_HOME/content-digest.key (32 bytes, mode 0600).';

const VIEWS = [
  ['the aligned comparison', (raw: unknown) => <AlignedDiffView raw={raw} />],
  ['the structural diff', (raw: unknown) => <DiffSection report={adaptDiffReport(raw)} />],
] as const;

const texts = (testId: string) => screen.queryAllByTestId(testId).map(e => e.textContent);

describe.each(VIEWS)('%s', (_name, view) => {
  it('says which calls capture did not record, per side, in the words of nova diff', () => {
    render(view(response({
      // Sent b first: nova diff lists the sides in order.
      records_not_captured: {
        b: { report_unreadable: 1 },
        a: { model_calls: 2, model_calls_uncertain: 1, tool_calls: 1 },
      },
    })));
    expect(texts('records-not-captured')).toEqual([
      'Capture of run A (RUN-A) did not record up to 2 model call(s) (capture-health.json), so they were not compared.',
      'Capture of run A (RUN-A) did not record 1 tool call(s) (capture-health.json), so they were not compared.',
      'capture-health.json of run B (RUN-B) cannot be read, so it is not known whether calls were lost.',
    ]);
  });

  it('names the request settings that were not compared, and why', () => {
    render(view(response({
      request_settings_not_compared: ['system', 'tools'],
      request_settings_other_key: ['reasoning_effort'],
    })));
    expect(texts('request-settings-note')).toEqual([
      `${NOT_RECORDED}system, tools.`,
      `${OTHER_KEY}reasoning_effort${SAME_KEY}`,
    ]);
    expect(texts('records-not-captured')).toEqual([]);
  });

  it('adds nothing when the report carries none of the three', () => {
    render(view(response()));
    expect(texts('records-not-captured')).toEqual([]);
    expect(texts('request-settings-note')).toEqual([]);
  });
});
