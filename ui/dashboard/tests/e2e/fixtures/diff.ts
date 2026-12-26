/** A two-run comparison of run-001 and run-002 with every verdict in it (`GET /api/diff`). */
const ZERO = { a: { model_calls: 0, tool_calls: 0 }, b: { model_calls: 0, tool_calls: 0 } };

export const DIFF = {
  run_a_id: 'run-001',
  run_b_id: 'run-002',
  report: {
    run_a_id: 'run-001',
    run_b_id: 'run-002',
    env_changes: [],
    model_call_pairs: [
      { changed: false, model_call_id_a: 'MC-1', model_call_id_b: 'MC-1' },
      { changed: true, response_changed: true, model_call_id_a: 'MC-2', model_call_id_b: 'MC-2' },
      { added: true, model_call_id_b: 'MC-3' },
    ],
    tool_call_pairs: [{ removed: true, tool_name: 'fetch', tool_call_id_a: 'TC-1' }],
    output_changes: [],
    skipped_malformed_lines: ZERO,
    first_divergence: {
      index: 1, index_a: 1, index_b: 1, stream: 'model_calls', event_type: 'model_call',
      reason: 'changed', aspects: ['response'], record_id_a: 'MC-2', record_id_b: 'MC-2',
      timeline: 'per_stream',
    },
  },
  summary: { changed: 1, added: 1, removed: 1 },
  sections: { model_calls: { aligned: 2, changed: 1, added: 1, removed: 0 } },
  has_changes: true,
  skipped_malformed_lines: ZERO,
};
