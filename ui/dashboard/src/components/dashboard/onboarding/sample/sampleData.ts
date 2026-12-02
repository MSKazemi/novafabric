/**
 * Synthetic sample runs for the first-run sample mode (#265).
 *
 * Hand-written and deliberately unrealistic: run IDs start with `sample-` (a real run ID
 * is a 26-character ULID and can never take this form), the model and tools are named
 * `sample-*`, and no record carries a content hash, a seal or a signature, so nothing here
 * can be mistaken for, or checked as, a captured Run Capsule. Every record says
 * `sample: true`. This module is only imported by the lazily loaded sample explorer: it
 * never reaches the API client, the run store, the statistics or any export path.
 */

export interface SampleModelCall {
  readonly sample: true;
  readonly id: string;
  readonly model: string;
  readonly latencyMs: number;
  readonly inputTokens: number;
  readonly outputTokens: number;
}

export interface SampleToolCall {
  readonly sample: true;
  readonly id: string;
  readonly tool: string;
  readonly mutating: boolean;
  readonly outcome: 'ok' | 'error';
}

export interface SampleRun {
  readonly sample: true;
  readonly id: string;
  readonly command: string;
  readonly status: 'success' | 'failure';
  readonly exitCode: number;
  readonly durationMs: number;
  readonly summary: string;
  readonly modelCalls: readonly SampleModelCall[];
  readonly toolCalls: readonly SampleToolCall[];
}

/** Every sample run ID starts with this prefix. */
export const SAMPLE_ID_PREFIX = 'sample-';

/** True for an ID from this module; false for every real run ID (a ULID). */
export function isSampleId(id: string): boolean {
  return id.startsWith(SAMPLE_ID_PREFIX);
}

function freezeRun(run: SampleRun): SampleRun {
  run.modelCalls.forEach((c) => Object.freeze(c));
  run.toolCalls.forEach((c) => Object.freeze(c));
  Object.freeze(run.modelCalls);
  Object.freeze(run.toolCalls);
  return Object.freeze(run);
}

export const SAMPLE_RUNS: readonly SampleRun[] = Object.freeze([
  freezeRun({
    sample: true,
    id: 'sample-run-1',
    command: 'python sample_agent.py --task summarise',
    status: 'success',
    exitCode: 0,
    durationMs: 4200,
    summary: 'An agent reads a file, asks a model twice and writes a summary.',
    modelCalls: [
      { sample: true, id: 'sample-run-1/model-1', model: 'sample-model', latencyMs: 900, inputTokens: 420, outputTokens: 80 },
      { sample: true, id: 'sample-run-1/model-2', model: 'sample-model', latencyMs: 1300, inputTokens: 610, outputTokens: 150 },
    ],
    toolCalls: [
      { sample: true, id: 'sample-run-1/tool-1', tool: 'sample_read_file', mutating: false, outcome: 'ok' },
      { sample: true, id: 'sample-run-1/tool-2', tool: 'sample_write_file', mutating: true, outcome: 'ok' },
    ],
  }),
  freezeRun({
    sample: true,
    id: 'sample-run-2',
    command: 'python sample_agent.py --task summarise',
    status: 'success',
    exitCode: 0,
    durationMs: 6100,
    summary: 'The same command a second time: one more model call, so it is slower. Compare it with sample-run-1.',
    modelCalls: [
      { sample: true, id: 'sample-run-2/model-1', model: 'sample-model', latencyMs: 950, inputTokens: 420, outputTokens: 95 },
      { sample: true, id: 'sample-run-2/model-2', model: 'sample-model', latencyMs: 1400, inputTokens: 640, outputTokens: 170 },
      { sample: true, id: 'sample-run-2/model-3', model: 'sample-model', latencyMs: 1700, inputTokens: 830, outputTokens: 60 },
    ],
    toolCalls: [
      { sample: true, id: 'sample-run-2/tool-1', tool: 'sample_read_file', mutating: false, outcome: 'ok' },
      { sample: true, id: 'sample-run-2/tool-2', tool: 'sample_write_file', mutating: true, outcome: 'ok' },
    ],
  }),
  freezeRun({
    sample: true,
    id: 'sample-run-3',
    command: 'python sample_agent.py --task publish',
    status: 'failure',
    exitCode: 1,
    durationMs: 1800,
    summary: 'A tool call fails and the workload exits with status 1.',
    modelCalls: [
      { sample: true, id: 'sample-run-3/model-1', model: 'sample-model', latencyMs: 800, inputTokens: 300, outputTokens: 40 },
    ],
    toolCalls: [
      { sample: true, id: 'sample-run-3/tool-1', tool: 'sample_http_post', mutating: true, outcome: 'error' },
    ],
  }),
]);
