/**
 * A waterfall bar stands where the record says it started: offsets count from
 * the start of the run, and a row with no recorded start gets no bar.
 */
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import AgentSwimlane from '@/components/capsule/AgentSwimlane';
import TraceWaterfall from '@/components/capsule/TraceWaterfall';

afterEach(cleanup);

const at = (ms: number) => new Date(Date.UTC(2026, 11, 1) + ms).toISOString();
const ROOT = { span_id: 'S0', name: 'root', duration_ms: 1000, started_at: at(0) };
const child = (name: string, started_at?: string) => ({
  span_id: name, parent_span_id: 'S0', name, duration_ms: 100, started_at,
});

describe('trace waterfall positions', () => {
  it('counts from the start of the run, not from the first call', () => {
    render(<TraceWaterfall trace={[ROOT]} modelCalls={[]} toolCalls={[
      { tool_call_id: 'T1', tool_name: 'read', started_at: at(500), duration_ms: 10, status: 'success' },
    ]} />);
    expect(screen.getByTitle(/^read: .*\(offset 500ms\)/).style.left).toBe('50%');
  });

  it('leaves two spans that started together at the same place', () => {
    render(<TraceWaterfall trace={[ROOT, child('first', at(0)), child('second', at(0))]} modelCalls={[]} toolCalls={[]} />);
    expect(screen.getByTitle(/^second: .*\(offset 0ms\)/).style.left).toBe('0%');
  });

  it('draws no bar for a span with no recorded start', () => {
    render(<TraceWaterfall trace={[ROOT, child('untimed'), child('timed', at(200))]} modelCalls={[]} toolCalls={[]} />);
    expect(screen.queryByTitle(/^untimed: /)).toBeNull();
    expect(screen.getByText('start time not recorded')).toBeInTheDocument();
    expect(screen.getByTitle(/^timed: .*\(offset 200ms\)/)).toBeInTheDocument();
  });
});

describe('swimlane positions', () => {
  it('says which bars are not placed in time', () => {
    render(<AgentSwimlane modelCalls={[]} toolCalls={[
      { tool_call_id: 'T1', tool_name: 'read', started_at: at(0), duration_ms: 10, status: 'success' },
      { tool_call_id: 'T2', tool_name: 'send', duration_ms: 10, status: 'success' },
    ]} />);
    expect(screen.getByTestId('swimlane-untimed')).toHaveTextContent('1 call has no recorded start time');
    expect(screen.getByTitle(/send — .*start time not recorded/).className).toContain('border-dashed');
    expect(screen.getByTitle(/read — /).className).not.toContain('border-dashed');
  });

  it('does not let a long call with no start cover the timed bars', () => {
    render(<AgentSwimlane modelCalls={[]} toolCalls={[
      { tool_call_id: 'T1', tool_name: 'read', started_at: at(0), duration_ms: 10, status: 'success' },
      { tool_call_id: 'T2', tool_name: 'send', duration_ms: 5000, status: 'success' },
    ]} />);
    expect(Number.parseFloat(screen.getByTitle(/send — /).style.width)).toBeLessThan(100);
  });
});
