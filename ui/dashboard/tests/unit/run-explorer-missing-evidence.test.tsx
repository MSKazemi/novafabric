/**
 * The Run Explorer says what is missing from a run's evidence, and why.
 *
 * - Content the run's policy or OTLP ingest withheld reads "withheld", with the
 *   counts the record keeps; a value that was never recorded reads "none
 *   recorded" / "not recorded". Neither is shown as an empty or zero answer.
 * - A status or duration that is only a stand-in is not a failure and not 0 ms.
 * - Record lines the server could not read (`unparsed_lines`) are said on every
 *   view, and "no call failed" is qualified by them.
 * - A seal that does not verify (`findings`) is said on every view.
 * - An older server sends neither field: nothing is shown, and nothing claims
 *   the evidence was checked.
 *
 * Record shapes are what `capture/_content_projection.py`,
 * `capture/_tool_content_projection.py` and `otel/content_gate.py` write.
 */
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { FullCapsule, RunSummary } from '@/lib/api';
import { contentParts } from '@/components/dashboard/tabs/runs/eventContent';
import { buildRunEvents, firstObservedFailure, unreadLines } from '@/components/dashboard/tabs/runs/eventModel';
import EventInspector from '@/components/dashboard/tabs/runs/EventInspector';
import { RunFailureBanner } from '@/components/dashboard/tabs/runs/FailurePanels';
import RunInspector from '@/components/dashboard/tabs/runs/RunInspector';
import { NO_FAILED_EVENTS, firstFailureTarget } from '@/components/dashboard/tabs/runs/traceSync';
import type { DetailView } from '@/components/dashboard/tabs/runs/types';

const T = (ms: number) => new Date(Date.UTC(2026, 11, 24, 10, 0, 0) + ms).toISOString();
const CONTENT = 'io.novafabric.content';

const storedCall = {
  model_call_id: 'M1', started_at: T(0), duration_ms: 50, status: 'success', 'gen_ai.request.model': 'gpt-x',
  'gen_ai.request.messages': [{ role: 'user', content: 'hello there' }],
  'gen_ai.response.choices': [{ index: 0, message: { content: 'a private answer' } }],
};
const withheldCall = {
  model_call_id: 'M2', started_at: T(100), duration_ms: 70, status: 'success', 'gen_ai.request.model': 'gpt-x',
  'gen_ai.request.messages': [], 'gen_ai.response.choices': [],
  extensions: { [CONTENT]: {
    version: 1, retention: 'minimized', content_stored: false, alg: 'hmac-sha256', key_id: 'k1',
    messages: [{ role: 'system', chars: 1200, digest: 'AB' }, { role: 'user', chars: 34, digest: 'CD' }],
    choices: [{ index: 0, finish_reason: 'stop', chars: 9, digest: 'EF' }],
    withheld: [],
  } },
};
const withheldTool = {
  tool_call_id: 'T1', started_at: T(200), duration_ms: 5, status: 'error', tool_name: 'send_email',
  arguments: {}, result: null,
  error: { type: 'SMTPError', message: '(withheld)', traceback_ref: null },
  extensions: { [CONTENT]: {
    version: 1, retention: 'minimized', content_stored: false, alg: 'hmac-sha256', key_id: null,
    withheld: ['arguments', 'error.message'], omitted: 'content-digest key not provisioned',
  } },
};

function makeCapsule(over: Record<string, unknown> = {}, manifest: Record<string, unknown> = {}): FullCapsule {
  return {
    run_id: 'R1', capsule_path: '/c/R1', manifest: { run_id: 'R1', ...manifest },
    trace: [], lineage: [], assets: [], inputs: [], outputs: [],
    model_calls: [storedCall], transport_model_calls: [], tool_calls: [],
    ...over,
  } as unknown as FullCapsule;
}

const run: RunSummary = {
  run_id: 'R1', status: 'success', created_at: T(0), finished_at: T(3000), duration_ms: 3000,
  exit_code: 0, model_call_count: 1, tool_call_count: 0, mutating_tool_count: 0,
  command: ['python', 'agent.py'], novafabric_version: '0.118.0', capsule_path: '/c/R1',
};

function inspector(capsule: FullCapsule, view: DetailView = 'events', setDetailView = vi.fn(), selected = run) {
  return (
    <RunInspector
      selected={selected} capsule={capsule} detailError={null} runs={[selected]} isDistributed={false}
      detailView={view} setDetailView={setDetailView} replayResult={null}
      secretsState={null} childrenState={null} forensicsState={null}
      onSelect={() => {}} onAction={() => {}} selectedEventKey="" onSelectEvent={() => {}}
    />
  );
}

const detail = () => screen.getByRole('region', { name: 'Event detail' });
const texts = (stream: 'model' | 'tool', record: Record<string, unknown>) =>
  contentParts(stream, record).map(p => [p.label, p.state, p.text]);

describe('what a record holds of its content', () => {
  it('counts stored content and never repeats it', () => {
    expect(texts('model', storedCall)).toEqual([
      ['Request', 'stored', '1 message stored'], ['Response', 'stored', '1 choice stored'],
    ]);
    expect(texts('tool', { arguments: { to: 'a', body: 'b' }, result: { ok: true } })).toEqual([
      ['Arguments', 'stored', '2 fields stored'], ['Result', 'stored', '1 field stored'],
    ]);
  });

  it('says content was withheld by the policy, with the counts and whether a digest is kept', () => {
    expect(texts('model', withheldCall)).toEqual([
      ['Request', 'withheld', "withheld by the run's content policy: 2 messages, 1,234 characters; a keyed digest is kept"],
      ['Response', 'withheld', "withheld by the run's content policy: 1 choice, 9 characters; a keyed digest is kept"],
    ]);
    expect(texts('tool', withheldTool)).toEqual([
      ['Arguments', 'withheld', "withheld by the run's content policy; no digest (content-digest key not provisioned)"],
      // The policy names no withheld result: this call recorded none.
      ['Result', 'none-recorded', 'none recorded'],
    ]);
  });

  it('gives no size when the policy described only some of the messages', () => {
    const block = { ...withheldCall.extensions[CONTENT], messages_total: 400 };
    expect(contentParts('model', { ...withheldCall, extensions: { [CONTENT]: block } })[0].text)
      .toBe("withheld by the run's content policy: 400 messages; a keyed digest is kept");
  });

  it('does not call the response absent when the record could not be projected', () => {
    const block = { content_stored: false, messages: [], choices: [], omitted: 'projection failed' };
    const parts = contentParts('model', { ...withheldCall, extensions: { [CONTENT]: block } });
    expect(parts.map(p => p.state)).toEqual(['withheld', 'withheld']);
    expect(parts[1].text).toContain('how much there was is not recorded');
  });

  it('says what OTLP ingest withheld', () => {
    const record = { 'otlp.content_withheld': {
      'gen_ai.input.messages': { type: 'array', count: 3, chars: 88, digest: { digest: 'AB', key_id: 'k' } },
    } };
    expect(texts('model', record)).toEqual([
      ['Request', 'withheld', 'withheld when the trace was ingested: 3 messages, 88 characters; a keyed digest is kept'],
      ['Response', 'none-recorded', 'none recorded'],
    ]);
  });

  it('tells a digest-only, an oversized, an empty and an absent value apart', () => {
    expect(texts('tool', {
      arguments: {}, result: null,
      extensions: { 'io.novafabric.arguments_digest': 'sha256:x', 'io.novafabric.record_truncated': 'response' },
    })).toEqual([
      ['Arguments', 'digest-only', 'not stored; a digest is kept'],
      ['Result', 'over-limit', 'not stored: the response was over the recording size limit'],
    ]);
    expect(texts('tool', { arguments: {} })).toEqual([
      ['Arguments', 'none-recorded', 'recorded as empty'], ['Result', 'none-recorded', 'none recorded'],
    ]);
  });

  it('believes a record that is labelled "not stored" but holds the content', () => {
    const parts = contentParts('model', { ...storedCall, extensions: { [CONTENT]: { content_stored: false } } });
    expect(parts.map(p => p.state)).toEqual(['stored', 'stored']);
  });

  it('survives malformed markers', () => {
    for (const extensions of [null, 'x', { [CONTENT]: 'x' }, { [CONTENT]: { content_stored: false, messages: [null, 3], withheld: 7 } }]) {
      expect(contentParts('model', { extensions }).map(p => p.state)).toEqual(['none-recorded', 'none-recorded']);
      expect(contentParts('tool', { extensions }).map(p => p.state)).toEqual(['none-recorded', 'none-recorded']);
    }
  });
});

describe('stand-in values', () => {
  it('reads a withheld status as unknown, not failed', () => {
    const m = buildRunEvents(makeCapsule({ model_calls: [{ ...withheldCall, status: '(withheld)' }] }));
    expect(m.events[0].outcome).toBe('unknown');
    expect(firstObservedFailure(m.events)).toBeNull();
  });

  it('does not show the 0 that stands in for a withheld duration, and keeps a real 0', () => {
    const block = { ...withheldCall.extensions[CONTENT], withheld: ['duration_ms'] };
    const c = makeCapsule({ model_calls: [
      { ...withheldCall, duration_ms: 0, extensions: { [CONTENT]: block } },
      { ...withheldCall, model_call_id: 'M3', started_at: T(300), duration_ms: 0 },
    ] });
    expect(buildRunEvents(c).events.map(e => e.durationMs)).toEqual([null, 0]);
    render(<EventInspector capsule={c} />);
    expect(detail()).toHaveTextContent(/Duration\s*recorded\s*withheld by the run's content policy/);
    expect(detail()).not.toHaveTextContent('0 ms');
  });
});

describe('Events view', () => {
  it('shows a successful run whose content is stored without any gap', () => {
    render(<EventInspector capsule={makeCapsule()} />);
    expect(detail()).toHaveTextContent('1 message stored');
    expect(detail()).not.toHaveTextContent('hello there');
    expect(screen.queryByRole('list', { name: 'Evidence gaps' })).toBeNull();
    expect(screen.queryByText('content not stored')).toBeNull();
  });

  it('opens a failed call on its withheld arguments and message, in words', () => {
    render(<EventInspector capsule={makeCapsule({ model_calls: [storedCall, withheldCall], tool_calls: [withheldTool] })} />);
    expect(detail()).toHaveTextContent('send_email');
    expect(detail()).toHaveTextContent("SMTPError: message withheld by the run's content policy");
    expect(detail()).toHaveTextContent('no digest (content-digest key not provisioned)');
    expect(screen.getByRole('list', { name: 'Evidence gaps' }))
      .toHaveTextContent('2 of 3 events did not store all of their content');
    const rows = screen.getAllByRole('option');
    expect(rows.map(r => within(r).queryByText('content not stored') !== null)).toEqual([false, true, true]);
  });

  it('does not say "none recorded" for a run whose records are damaged or gone', () => {
    const none = { model_calls: [], transport_model_calls: [], tool_calls: [] };
    const { rerender } = render(<EventInspector capsule={makeCapsule({ ...none, unparsed_lines: { 'model-calls.jsonl': 4 } })} />);
    expect(screen.getByText('No event of this run could be read: its call records are damaged.')).toBeInTheDocument();
    rerender(<EventInspector capsule={makeCapsule({ ...none, capsule_available: false })} />);
    expect(screen.getByText('The capsule files are not on disk, so the events of this run cannot be listed.')).toBeInTheDocument();
    expect(screen.queryByText(/were recorded for this run/)).toBeNull();
  });
});

describe('record lines the server could not read', () => {
  const damaged = makeCapsule({ unparsed_lines: { 'tool-calls.jsonl': 2, 'model-calls.jsonl': 1, 'trace.jsonl': 3 } });

  it.each<DetailView>(['inspect', 'trace', 'events'])('is said above the %s view, per file', view => {
    render(inspector(damaged, view));
    const notice = screen.getByTestId('evidence-unread');
    expect(notice).toHaveAttribute('role', 'status');
    expect(notice).toHaveTextContent('6 record lines of this run could not be read and are not shown:');
    expect(notice).toHaveTextContent('1 in model-calls.jsonl, 2 in tool-calls.jsonl, 3 in trace.jsonl');
    expect(notice).toHaveTextContent('the first failure shown may not be the first one');
  });

  it('qualifies "no call failed", which it no longer says alone', () => {
    const t = firstFailureTarget(damaged);
    expect(t).toEqual({
      kind: 'none', message: `${NO_FAILED_EVENTS} 3 call records could not be read, so a failed call may be missing.`,
    });
    render(<RunFailureBanner run={{ ...run, status: 'failure', exit_code: 1 }} capsule={damaged} />);
    expect(screen.getByTestId('run-failure-banner')).toHaveTextContent(
      'No recorded model or tool call has a non-success status. 3 call records could not be read, so a failed call may be missing.',
    );
  });

  it('does not doubt the calls when only trace lines are missing', () => {
    const c = makeCapsule({ unparsed_lines: { 'trace.jsonl': 1 } });
    render(inspector(c));
    expect(screen.getByTestId('evidence-unread')).toHaveTextContent('1 record line of this run could not be read and is not shown');
    expect(screen.getByTestId('evidence-unread')).not.toHaveTextContent('A call may be missing');
    expect(firstFailureTarget(c)).toEqual({ kind: 'none', message: NO_FAILED_EVENTS });
  });

  it('ignores a malformed count', () => {
    expect(unreadLines(makeCapsule({ unparsed_lines: { a: 0, b: -1, c: 'x', d: null } }))).toEqual([]);
    expect(unreadLines(makeCapsule({ unparsed_lines: ['x'] }))).toEqual([]);
  });
});

describe('a run whose seal does not verify', () => {
  const tampered = makeCapsule({
    findings: [{ code: 'seal_invalid', message: 'capsule R1: seal verification failed (reason: digest_mismatch)' }],
  });

  it('is an alert above the events, with the server reason and the way to Integrity', async () => {
    const setDetailView = vi.fn();
    render(inspector(tampered, 'events', setDetailView));
    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('The seal of this run failed verification. Do not rely on the values shown.');
    expect(alert).toHaveTextContent('reason: digest_mismatch');
    expect(screen.getByRole('listbox', { name: 'Run events in recorded order' })).toBeInTheDocument();
    await userEvent.setup().click(within(alert).getByRole('button', { name: 'Open Integrity' }));
    expect(setDetailView).toHaveBeenCalledWith('integrity');
  });

  it('does not call an unknown finding a broken seal', () => {
    render(inspector(makeCapsule({ findings: [{ code: 'something_new', message: 'a later check' }] })));
    expect(screen.getByRole('alert')).toHaveTextContent('The server reports a problem with this run.');
    expect(screen.getByRole('alert')).toHaveTextContent('a later check');
    expect(screen.getByRole('alert')).not.toHaveTextContent('seal');
  });
});

describe('an older server', () => {
  it('sends neither field: no notice, and no claim that the evidence is whole', () => {
    render(inspector(makeCapsule()));
    expect(screen.queryByTestId('evidence-unread')).toBeNull();
    expect(screen.queryByTestId('evidence-findings')).toBeNull();
    expect(screen.getByRole('region', { name: 'Run events' })).toHaveTextContent('This view does not check the seal');
  });
});
