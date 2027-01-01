/**
 * The trace tabs do not turn a value the record lacks into a fact: no duration is
 * not "0ms", no status is not a failure, a cut text says it is cut, and spans that
 * are not drawn are counted. Content in the providers' list form does not crash them.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import AgentSwimlane from '@/components/capsule/AgentSwimlane';
import ConversationThread from '@/components/capsule/ConversationThread';
import TraceView from '@/components/capsule/TraceView';
import TraceWaterfall from '@/components/capsule/TraceWaterfall';
import { callOutcome, cutLabel, durationText, statedPrompt } from '@/components/capsule/callFacts';
import { normalizeModelCall, normalizeToolCall } from '@/lib/traceUtils';

const START = '2026-12-02T10:00:00.000Z';
const ROOT = { span_id: 'S0', name: 'nova.capture', duration_ms: 100, started_at: START };
const tool = (over: Record<string, unknown> = {}) => ({
  tool_call_id: 'T1', tool_name: 'read', started_at: START, status: 'success', duration_ms: 40, ...over,
});
const WITHHELD = {
  duration_ms: 0,
  extensions: { 'io.novafabric.content': { content_stored: false, withheld: ['duration_ms'] } },
};

describe('call facts', () => {
  it('tells a recorded zero from a missing and a withheld duration', () => {
    expect(durationText({ duration_ms: 0 })).toBe('0ms');
    expect(durationText({ duration_ms: 1500 })).toBe('1.50s');
    expect(durationText({})).toBe('duration not recorded');
    expect(durationText(WITHHELD)).toBe('duration withheld');
  });

  it('does not call a missing or withheld status a failure', () => {
    expect(callOutcome({})).toBe('unknown');
    expect(callOutcome({ status: '(withheld)' })).toBe('unknown');
    expect(callOutcome({ status: 'timeout' })).toBe('failed');
    expect(callOutcome({ status: 'success' })).toBe('ok');
    expect(callOutcome({ status: 'success' }, true)).toBe('failed');
  });

  it('says how much of a text is shown', () => {
    expect(cutLabel('result', 20, 20)).toBe('result');
    expect(cutLabel('result', 500, 3000, 2)).toBe('result (first 500 of 3,000 characters, part 1 of 2)');
  });
});

describe('a Langfuse prompt an imported call carries', () => {
  const call = (stated: Record<string, unknown>) => ({ 'otlp.unmapped': stated });

  it('is shown as a statement of the source', () => {
    const record = call({ 'langfuse.observation.prompt.name': 'movie-critic', 'langfuse.observation.prompt.version': 3 });
    const text = 'Langfuse prompt movie-critic, version 3 (stated by the source, not checked)';
    expect(statedPrompt(record)).toBe(text);
    render(<ConversationThread modelCalls={[{ model_call_id: 'M1', 'gen_ai.request.model': 'm', started_at: START, ...record }]} toolCalls={[]} />);
    expect(screen.getByText(text)).toBeTruthy();
  });

  it('says that a name was withheld, not that there is none', () => {
    expect(statedPrompt({
      'otlp.content_withheld': { 'langfuse.prompt.name': { chars: 900 } }, ...call({ 'langfuse.prompt.version': 2 }),
    })).toBe('Langfuse prompt (name withheld when the trace was ingested), version 2 (stated by the source, not checked)');
  });

  it('does not invent a version or a name', () => {
    expect(statedPrompt(call({ 'langfuse.observation.prompt.name': 'a', 'langfuse.prompt.version': 2 })))
      .toBe('Langfuse prompt a, version not stated (stated by the source, not checked)');
    expect(statedPrompt(call({ 'langfuse.prompt.version': 2 }))).toBeNull();
    expect(statedPrompt({})).toBeNull();
    expect(statedPrompt({ 'otlp.unmapped': null })).toBeNull();
  });
});

describe('a tool record that does not say whether it changes state', () => {
  it('is unknown, not "does not mutate"', () => {
    expect(normalizeToolCall({ tool_name: 't' }).mutates).toBeUndefined();
    expect(normalizeToolCall({ mutates: 'no' }).mutates).toBeUndefined();
    expect(normalizeToolCall({ mutates: false }).mutates).toBe(false);
  });

  it('is marked in the conversation', () => {
    render(<ConversationThread modelCalls={[]} toolCalls={[tool()]} />);
    expect(screen.getByText('mutation not recorded')).toBeTruthy();
  });

  it('is not marked when the record says', () => {
    render(<ConversationThread modelCalls={[]} toolCalls={[tool({ mutates: false })]} />);
    expect(screen.queryByText('mutation not recorded')).toBeNull();
  });
});

describe('captured content that is not a plain string', () => {
  const listed = [{ type: 'text', text: 'You are the Planner.' }];

  it('is read as text', () => {
    const call = normalizeModelCall({
      'gen_ai.request.messages': [{ role: 'system', content: listed }],
      'gen_ai.response.choices': [{ message: { content: { a: 1 } } }],
    });
    expect(call.agent).toBe('planner');
    expect(call.completionPreview).toBe('{"a":1}');
    expect(normalizeModelCall({ 'gen_ai.request.messages': 'hello' }).messages).toEqual([]);
    expect(normalizeToolCall({ result: { content: [null] } }).resultText).toBe('');
  });

  it('takes only plain values from a record, so an object is never drawn', () => {
    const odd = { a: 1 };
    expect(normalizeToolCall({ tool_call_id: 7, tool_name: odd, status: odd, transport: odd }))
      .toMatchObject({ id: '7', toolName: 'tool', status: 'unknown', transport: undefined });
    expect(normalizeModelCall({
      'gen_ai.system': odd, 'gen_ai.request.model': odd, 'gen_ai.request.temperature': odd, status: odd,
    })).toMatchObject({ system: '', model: 'LLM call', temperature: undefined, status: 'unknown' });
  });

  it('draws a span and a tool whose name is not a text under the stand-in name', () => {
    render(<TraceView trace={[ROOT, { span_id: 'S1', parent_span_id: 'S0', name: { a: 1 }, started_at: START }]}
      modelCalls={[]} toolCalls={[tool({ tool_name: { a: 1 } })]} />);
    expect(screen.getByText(/unknown \(1×/)).toBeInTheDocument();
  });

  it('does not take the trace down', () => {
    const calls = [{
      model_call_id: 'M1', started_at: START, status: 'success', duration_ms: 5,
      'gen_ai.request.messages': [{ role: 'system', content: listed }],
      'gen_ai.response.choices': [{ message: { content: [{ type: 'text', text: 'a list answer' }] } }],
    }];
    render(<ConversationThread modelCalls={calls} toolCalls={[]} />);
    expect(screen.getByText('a list answer')).toBeInTheDocument();
  });
});

describe('the trace tabs', () => {
  it('Waterfall: an unknown duration is not 0ms, and the average leaves it out', () => {
    render(<TraceView trace={[ROOT]} modelCalls={[]} toolCalls={[tool(), tool({ tool_call_id: 'T2', ...WITHHELD })]} />);
    expect(screen.queryByText('0ms', { selector: '.w-16' })).toBeNull();
    expect(screen.getByTitle('duration withheld')).toHaveTextContent('unknown');
    expect(screen.getByText(/2× · avg 40ms over 1/)).toBeInTheDocument();
  });

  it('Waterfall: counts the spans it does not draw', () => {
    render(<TraceWaterfall trace={[ROOT, { span_id: 'S9', parent_span_id: 'gone', name: 'lost' }]} modelCalls={[]} toolCalls={[]} />);
    expect(screen.getByTestId('trace-undrawn')).toHaveTextContent('1 of 2 spans is not drawn');
  });

  it('Waterfall: spans without a root are not "no spans"', () => {
    render(<TraceWaterfall trace={[{ span_id: 'S9', parent_span_id: 'gone' }]} modelCalls={[]} toolCalls={[]} />);
    expect(screen.queryByText(/No trace spans recorded/)).toBeNull();
    expect(screen.getByText(/1 span is recorded, but no root span/)).toBeInTheDocument();
  });

  it('Thread: a missing status and duration are said, and a cut result says it is cut', () => {
    render(<ConversationThread modelCalls={[]} toolCalls={[tool({
      status: undefined, duration_ms: undefined, result: { content: [{ type: 'text', text: 'x'.repeat(3000) }] },
    })]} />);
    expect(screen.getByText('outcome unknown')).toBeInTheDocument();
    expect(screen.getByText('duration not recorded')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button'));
    expect(screen.getByText('result (first 500 of 3,000 characters)')).toBeInTheDocument();
  });

  it('Swimlane: a missing status has its own colour', () => {
    render(<AgentSwimlane modelCalls={[]} toolCalls={[tool({ status: undefined })]} />);
    const bar = screen.getByTitle(/read — 40ms/);
    expect(bar.className).not.toContain('status-failure');
    expect(bar.className).not.toContain('status-success');
  });
});
