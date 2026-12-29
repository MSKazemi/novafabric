/** A token count the provider did not send is shown as unknown, never as 0. */
import { describe, expect, it } from 'vitest';
import { measuredTokens, normalizeModelCall } from '@/lib/traceUtils';

const call = (input: unknown, output: unknown, usage?: unknown): Record<string, unknown> => ({
  'gen_ai.usage.input_tokens': input,
  'gen_ai.usage.output_tokens': output,
  ...(usage === undefined ? {} : { 'nova.usage': usage }),
});

describe('measuredTokens', () => {
  it.each([
    ['nothing reported', call(0, 0, {}), undefined, undefined],
    ['no output count', call(20, 0, { input_tokens: 20 }), 20, undefined],
    ['a stated zero', call(10, 0, { input_tokens: 10, output_tokens: 0 }), 10, 0],
    ['an embeddings reply', call(10, 0, { input_tokens: 10, total_tokens: 10 }), 10, 0],
    ['both reported', call(10, 5, { input_tokens: 10, output_tokens: 5 }), 10, 5],
    ['an imported call with one count', { 'gen_ai.usage.input_tokens': 9, 'nova.usage': { input_tokens: 9 } }, 9, undefined],
    ['an embeddings reply without an output field', { 'gen_ai.usage.input_tokens': 10, 'nova.usage': { input_tokens: 10, total_tokens: 10 } }, 10, 0],
    ['no count reported and no field', { 'nova.usage': {} }, undefined, undefined],
    ['a record of an older version', call(0, 0), 0, 0],
    ['a value that is not a number', call('7', null), undefined, undefined],
  ])('%s', (_name, raw, input, output) => {
    expect(measuredTokens(raw, 'input_tokens')).toBe(input);
    expect(measuredTokens(raw, 'output_tokens')).toBe(output);
    const normalized = normalizeModelCall(raw);
    expect([normalized.inputTokens, normalized.outputTokens]).toEqual([input, output]);
  });
});
