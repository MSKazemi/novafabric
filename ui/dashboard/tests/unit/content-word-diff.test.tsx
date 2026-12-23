/**
 * Word differences of a pair's stored content (issue #270): shown only when
 * asked for, computed within stated limits, and never for content a record says
 * it did not store.
 */
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import ContentWordDiff from '@/components/diff/ContentWordDiff';
import { MAX_PARTS, MAX_PART_CHARS, compareContent } from '@/components/diff/contentDiff';
import { MAX_CELLS, diffWords } from '@/lib/wordDiff';

afterEach(cleanup);

const user = (content: unknown) => ({ role: 'user', content });
const model = (messages: unknown[], reply?: string, extra: Record<string, unknown> = {}) => ({
  model_call_id: 'MC-1',
  'gen_ai.request.messages': messages,
  'gen_ai.response.choices': reply === undefined ? [] : [{ index: 0, message: { role: 'assistant', content: reply } }],
  ...extra,
});
const tool = (args: unknown, result: unknown, extensions?: Record<string, unknown>) => ({
  tool_call_id: 'TC-1', arguments: args, result, ...(extensions ? { extensions } : {}),
});

const open = () => fireEvent.click(screen.getByRole('button', { name: 'Show word differences' }));
const section = () => screen.getByTestId('word-diff');
const marked = (tag: 'del' | 'ins') => Array.from(section().querySelectorAll(tag), el => el.textContent);
const words = (n: number, prefix: string) => Array.from({ length: n }, (_, i) => `${prefix}${i}`).join(' ');

describe('diffWords', () => {
  it('marks only the words that changed', () => {
    expect(diffWords('the quick fox', 'the slow fox')?.segments).toEqual([
      { type: 'same', text: 'the ' },
      { type: 'removed', text: 'quick' },
      { type: 'added', text: 'slow' },
      { type: 'same', text: ' fox' },
    ]);
  });

  it('costs nothing for the text two sides share at both ends', () => {
    const long = words(20_000, 'w');
    const result = diffWords(`${long} old ${long}`, `${long} new ${long}`);
    expect(result?.cells).toBe(1);
  });

  it('gives up, rather than guess, past the comparison limit', () => {
    expect(diffWords(words(2_000, 'a'), words(2_000, 'b'))).toBeNull();
    expect(MAX_CELLS).toBe(4_000_000);
  });
});

describe('word differences of a pair', () => {
  it('shows no content until asked, then marks what differs on each side', () => {
    render(<ContentWordDiff stream="model_calls" a={model([user('summarise the old report')], 'Done.')} b={model([user('summarise the new report')], 'Done.')} />);
    expect(screen.queryByText(/summarise/)).toBeNull();

    open();

    expect(marked('del')).toEqual([expect.stringContaining('old')]);
    expect(marked('ins')).toEqual([expect.stringContaining('new')]);
    expect(within(section()).getByRole('group', { name: 'Request message 1 (user), run A' })).toHaveTextContent('summarise the');
    expect(section()).toHaveTextContent('1 part has the same stored text.');
  });

  it.each([
    ['a capture that kept no message content', model([], undefined, { extensions: { 'io.novafabric.content': { content_stored: false } } }), 'its message content'],
    ['content withheld at ingest', model([], 'secret reply', { 'otlp.content_withheld': { 'gen_ai.input.messages': {} } }), 'the content of gen_ai.input.messages'],
  ])('compares nothing for %s', (_name, withheld, what) => {
    render(<ContentWordDiff stream="model_calls" a={withheld} b={model([user('visible in run B')], 'reply')} />);
    open();

    expect(section()).toHaveTextContent(`Run A did not store ${what}, so there is no word-by-word comparison.`);
    expect(section()).not.toHaveTextContent('visible in run B');
    expect(section()).not.toHaveTextContent('secret reply');
    expect(section().querySelectorAll('del, ins')).toHaveLength(0);
  });

  it.each([
    ['a', tool({}, null, { 'io.novafabric.content': { content_stored: false } })],
    ['b', tool(null, null, { 'io.novafabric.content': { content_stored: false, omitted: 'no-key' } })],
  ])('compares nothing for a tool record its content policy withheld (%s)', (_name, withheld) => {
    render(<ContentWordDiff stream="tool_calls" a={withheld} b={tool({ q: 'visible in run B' }, { y: 1 })} />);
    open();

    expect(section()).toHaveTextContent(/Run A did not store its arguments and result.*no word-by-word comparison\./);
    expect(section()).not.toHaveTextContent('visible in run B');
    expect(section()).not.toHaveTextContent('record holds none');
  });

  it('says a value one record does not hold instead of showing it as added', () => {
    render(<ContentWordDiff stream="tool_calls" a={tool({ url: 'https://example.test/a' }, { body: 'kept' })} b={tool({ url: 'https://example.test/b' }, null)} />);
    open();

    expect(marked('del').join('')).toContain('https://example.test/a');
    expect(section()).toHaveTextContent('Tool result: run B’s record holds none, so there is nothing to compare word by word.');
    expect(section()).not.toHaveTextContent('kept');
  });

  it('names a tool value kept only as a digest', () => {
    const digests = { 'io.novafabric.arguments_digest': 'sha256:1', 'io.novafabric.result_digest': 'sha256:2' };
    render(<ContentWordDiff stream="tool_calls" a={tool({}, null, digests)} b={tool({ q: 'x' }, { y: 1 })} />);
    open();

    expect(section()).toHaveTextContent('Tool arguments: run A did not store them, only their digest.');
    expect(section()).toHaveTextContent('Tool result: run A did not store it, only its digest.');
    expect(section().querySelectorAll('del, ins')).toHaveLength(0);
  });

  it('ignores the order of keys in structured values', () => {
    render(<ContentWordDiff stream="tool_calls" a={tool({ a: 1, b: 2 }, { ok: true })} b={tool({ b: 2, a: 1 }, { ok: true })} />);
    open();

    expect(section()).toHaveTextContent('No difference in the stored text compared here.');
    expect(section()).toHaveTextContent('2 parts have the same stored text.');
  });

  it('lists a message only one run has', () => {
    render(<ContentWordDiff stream="model_calls" a={model([user('one')])} b={model([user('one'), user('two')])} />);
    open();

    expect(section()).toHaveTextContent('Request message 2 (user): only in run B.');
  });

  it('shortens long unchanged stretches and says how much', () => {
    const long = words(500, 'w');
    render(<ContentWordDiff stream="model_calls" a={model([user(`${long} old`)])} b={model([user(`${long} new`)])} />);
    open();

    expect(section()).toHaveTextContent(/… [\d,]+ characters the same …/);
    expect(section().textContent!.length).toBeLessThan(long.length);
  });

  it('states the limit instead of comparing a text that is too large', () => {
    const huge = 'x '.repeat(MAX_PART_CHARS / 2 + 1);
    render(<ContentWordDiff stream="model_calls" a={model([user(huge)])} b={model([user(`${huge}y`)])} />);
    open();

    expect(section()).toHaveTextContent('Request message 1 (user): too large to compare word by word');
    expect(section()).toHaveTextContent('Limits: 100,000 characters per text');
    expect(section().querySelectorAll('del, ins')).toHaveLength(0);
  });

  it('draws a bounded number of differing parts and counts the rest', () => {
    const many = (suffix: string) => Array.from({ length: MAX_PARTS + 3 }, (_, i) => user(`message ${i} ${suffix}`));
    const result = compareContent('model_calls', model(many('a')), model(many('b')));

    expect(result.parts).toHaveLength(MAX_PARTS);
    expect(result.notShown).toBe(3);
  });
});
