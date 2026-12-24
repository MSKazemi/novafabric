/**
 * Recorded replays and their outcome provenance (issue #269, second slice).
 *
 * Acceptance criteria pinned here:
 * - The fidelity verdict is shown exactly as `replay_result.yaml` records it; a result
 *   without one says so and is never shown as faithful, and an unknown verdict is shown
 *   verbatim with a neutral tone.
 * - `not_compared` and `equal: null` read "not compared", never "equal".
 * - A `faithful` verdict keeps its label but is not shown as a pass, and carries a caveat,
 *   when the result served no call, does not record a served count, or records calls not
 *   served or not observed (named with their counts).
 * - A `faithful` verdict recorded without an `observation` check (an earlier release, or a
 *   response with no check list) says so and is not shown as a pass.
 * - A response without `counts`, `calls` or check lists renders instead of crashing.
 * - Directories the server did not scan turn "none recorded" into "may not be listed".
 * - Each call is labelled served from the capsule / ran live / refused / unmatched, and
 *   an unknown placeholder is shown as recorded.
 * - Missing, oversized or unreadable per-call data is reported, never invented.
 * - The panel starts nothing: it has no button that runs a replay.
 */
import { render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import ReplayProvenance from '@/components/replay/ReplayProvenance';
import ReplayWorkspace from '@/components/replay/ReplayWorkspace';
import {
  checkOutcome,
  notServedRows,
  provenanceLabel,
  servedCount,
  verdictView,
  faithfulCaveats,
} from '@/components/replay/provenance';
import type { RecordedReplay, ReplayCallProvenance, ReplayabilityView, RunSummary } from '@/lib/api';

/** The required checks a current result records beside a `faithful` verdict. */
const OBSERVED = [
  'exit_code', 'stdout_normalized_sha256', 'file_effects', 'observation', 'outcome_evidence',
].map(name => ({ name, equal: true as boolean | null }));
/** The same, with one required check replaced. */
const without = (name: string, check?: Record<string, unknown>) =>
  [...OBSERVED.filter(c => c.name !== name), ...(check ? [{ name, ...check }] : [])] as typeof OBSERVED;

function call(overrides: Partial<ReplayCallProvenance> = {}): ReplayCallProvenance {
  return {
    stream: 'model', provenance: 'served', placeholder: null, call_id: 'm-1', name: 'gpt-4o-mini',
    provider: 'openai', surface: null, mutation_class: null, ...overrides,
  };
}

function replay(overrides: Partial<RecordedReplay> = {}): RecordedReplay {
  return {
    replay_id: 'RP1',
    replay_dir: '/home/u/.novafabric/replays/RP1',
    mode: 'mocked',
    status: 'success',
    start_time: '2026-12-01T10:00:00+00:00',
    end_time: '2026-12-01T10:00:02+00:00',
    exit_code: 0,
    divergence_reason: null,
    fidelity: {
      verdict: 'diverged',
      normalization: 'volatile-ids/1',
      checks: [
        { name: 'exit_code', equal: true },
        { name: 'live_calls', equal: false },
        { name: 'stderr_sha256', equal: false, advisory: true },
        { name: 'file_effects', equal: null },
      ],
    },
    counts: { model_calls_mocked: 1, tool_calls_mocked: 1, model_calls_live: 1, tool_calls_not_interceptable: 2 },
    calls: [
      call(),
      call({ call_id: 'm-live', provenance: 'live', placeholder: 'live', name: null, provider: 'mistral', surface: 'httpx' }),
      call({ stream: 'tool', call_id: 't-1', name: 'search', provider: null, mutation_class: 'read' }),
      call({ stream: 'tool', call_id: 't-2', provenance: 'refused', placeholder: 'refused', name: 'delete_file', provider: null, surface: 'mcp' }),
    ],
    calls_state: 'present',
    calls_not_listed: 0,
    calls_error: null,
    ...overrides,
  };
}

function view(replays: RecordedReplay[] | undefined, overrides: Partial<ReplayabilityView> = {}): ReplayabilityView {
  return {
    run_id: 'R1', current: null, current_error: null, recorded: null, recorded_state: 'absent',
    recorded_error: null, dashboard_modes: {}, recorded_replays: replays, recorded_replays_not_listed: 0,
    recorded_replays_error: null, ...overrides,
  };
}

describe('verdictView', () => {
  it('shows each recorded verdict verbatim', () => {
    for (const v of ['faithful', 'diverged', 'failed', 'not_compared']) {
      expect(verdictView(replay({ fidelity: { verdict: v, checks: OBSERVED } })).label).toBe(v);
    }
    expect(verdictView(replay({ fidelity: { verdict: 'faithful', checks: OBSERVED }, counts: { model_calls_mocked: 1, tool_calls_mocked: 0 } })).tone).toBe('success');
    expect(verdictView(replay({ fidelity: { verdict: 'not_compared' } })).tone).toBe('pending');
    expect(verdictView(replay({ fidelity: { verdict: 'diverged' } })).tone).toBe('danger');
  });

  it('never turns a missing verdict into faithful', () => {
    const forensic = verdictView(replay({ mode: 'forensic', fidelity: null }));
    expect(forensic.label).toBeNull();
    expect(forensic.tone).toBe('neutral');
    expect(forensic.meaning).toMatch(/only mocked replays compare/);
    const old = verdictView(replay({ fidelity: null }));
    expect(old.label).toBeNull();
    expect(old.meaning).toMatch(/not judged/);
    expect(verdictView(replay({ fidelity: { verdict: '' } })).label).toBeNull();
  });

  it('shows an unknown verdict as recorded, never as success', () => {
    const v = verdictView(replay({ fidelity: { verdict: 'unmeasured' } }));
    expect(v.label).toBe('unmeasured');
    expect(v.tone).toBe('neutral');
  });
});

const CLEAN = { model_calls_mocked: 1, tool_calls_mocked: 1, model_calls_live: 0, tool_calls_live: 0 };

describe('faithfulCaveats', () => {
  it('is a full pass only when calls were served and nothing else is reported', () => {
    const r = replay({ fidelity: { verdict: 'faithful', checks: OBSERVED }, counts: CLEAN });
    expect(faithfulCaveats(r)).toEqual([]);
    expect(verdictView(r).tone).toBe('success');
  });

  it('flags a faithful verdict over a replay that served no call', () => {
    const r = replay({ fidelity: { verdict: 'faithful', checks: OBSERVED }, counts: { model_calls_mocked: 0, tool_calls_mocked: 0 }, calls: [] });
    const caveats = faithfulCaveats(r);
    expect(caveats).toHaveLength(1);
    expect(caveats[0]).toMatch(/served no recorded model or tool call/);
    // The verdict itself is left exactly as recorded, but not shown as a pass.
    expect(verdictView(r).label).toBe('faithful');
    expect(verdictView(r).tone).toBe('pending');
  });

  it('names every not-served or not-observed counter reported beside a faithful verdict', () => {
    // The default fixture: 1 model call ran live, 2 tool calls on unintercepted surfaces.
    const r = replay({ fidelity: { verdict: 'faithful', checks: OBSERVED } });
    const caveats = faithfulCaveats(r);
    expect(caveats).toHaveLength(1);
    expect(caveats[0]).toMatch(/1 model calls ran live/);
    expect(caveats[0]).toMatch(/2 recorded tool calls on surfaces replay does not intercept/);
    expect(verdictView(r).tone).toBe('pending');
    // The gloss describes the verdict's checks only, never a claim about live calls.
    expect(verdictView(r).meaning).not.toMatch(/live|unintercepted/);
  });

  it('says the served count is not recorded when neither counters nor call rows say', () => {
    const r = replay({ fidelity: { verdict: 'faithful', checks: OBSERVED }, counts: {}, calls: [], calls_state: 'absent' });
    expect(servedCount(r)).toBeNull();
    expect(faithfulCaveats(r)).toEqual([expect.stringMatching(/^Served count not recorded/)]);
    expect(verdictView(r).tone).toBe('pending');
  });

  it('falls back to the call rows when the counters are not reported', () => {
    const r = replay({ fidelity: { verdict: 'faithful', checks: OBSERVED }, counts: {}, calls: [call({ provenance: 'live', placeholder: 'live' })] });
    expect(servedCount(r)).toBeNull();
    expect(faithfulCaveats(r)[0]).toMatch(/served no recorded model or tool call/);
  });

  it('says a faithful verdict recorded without an observation check lacks that evidence', () => {
    for (const checks of [undefined, [], [{ name: 'exit_code', equal: true }], [{ name: 'observation', equal: null }]]) {
      const r = replay({
        fidelity: { verdict: 'faithful', checks },
        counts: { model_calls_mocked: 1, tool_calls_mocked: 0 },
      });
      expect(faithfulCaveats(r)).toEqual([expect.stringMatching(/does not record that the replayed program was observed/)]);
      expect(verdictView(r).tone).toBe('pending');
      expect(verdictView(r).label).toBe('not_compared');
    }
  });

  it('states what a faithful verdict needs, and what it does not show', () => {
    const meaning = verdictView(replay({ fidelity: { verdict: 'faithful', checks: OBSERVED } })).meaning;
    expect(meaning).toMatch(/something beyond the exit code was compared/);
    expect(meaning).toMatch(/does not show that nothing reached the network/);
  });

  it('shows a result file that says faithful without every required comparison as not compared', () => {
    for (const fidelity of [
      { verdict: 'faithful', checks: without('file_effects', { equal: null }), unchecked: ['file_effects'] },
      { verdict: 'faithful', checks: without('file_effects', { equal: true, uncompared_files: 1 }) },
      { verdict: 'faithful', checks: without('outcome_evidence') },
      { verdict: 'faithful', checks: without('file_effects') },
    ]) {
      const shown = verdictView(replay({ fidelity, counts: CLEAN }));
      expect([shown.label, shown.tone]).toEqual(['not_compared', 'pending']);
      expect(shown.meaning).toMatch(/result file says faithful/);
      expect(shown.meaning).toMatch(/file_effects|outcome_evidence/);
    }
  });

  it('keeps faithful when every required comparison was made', () => {
    const shown = verdictView(replay({ fidelity: { verdict: 'faithful', checks: OBSERVED }, counts: CLEAN }));
    expect([shown.label, shown.tone]).toEqual(['faithful', 'success']);
  });

  it('does not claim an unchecked comparison for a replay that served no call', () => {
    const r = replay({
      fidelity: { verdict: 'faithful', checks: OBSERVED, unchecked: ['file_effects'] },
      counts: { model_calls_mocked: 0, tool_calls_mocked: 0 },
      calls: [],
    });
    const [served] = faithfulCaveats(r);
    expect(served).toMatch(/exit code, output\)/);
    expect(served).not.toMatch(/file effects/);
  });

  it('says faithful means every required comparison was made', () => {
    const meaning = verdictView(replay({ fidelity: { verdict: 'faithful', checks: OBSERVED } })).meaning;
    expect(meaning).toMatch(/every required comparison was made/);
  });

  it('lists an excluded temporary with its rule, and a verified absence of file effects', () => {
    const checks = without('file_effects', {
      equal: true, finding: 'no_file_effects',
      excluded: [{ path: 'out.tmp', rule: 'moved_to_compared_file', to: 'out.txt' }],
    });
    render(<ReplayProvenance view={view([replay({ fidelity: { verdict: 'faithful', checks } })])} loading={false} capsuleRef="" />);
    expect(screen.getByText(/no file effects recorded/)).toBeInTheDocument();
    expect(screen.getByText(/out\.tmp \(moved_to_compared_file\)/)).toBeInTheDocument();
  });

  it('never shows a stored faithful verdict with incomplete network coverage as a pass', () => {
    const fidelity = { verdict: 'faithful', checks: OBSERVED };
    for (const [coverage, gaps, shown] of [
      ['partial', ['grpc', 'unix_socket'], 'partial (grpc, unix_socket)'],
      ['partial', undefined, 'partial'],
      ['none', [], 'none'],
    ] as const) {
      const r = replay({
        fidelity, counts: CLEAN, network_observation_coverage: coverage,
        network_observation_gaps: gaps ? [...gaps] : undefined,
      });
      expect(faithfulCaveats(r)).toEqual([expect.stringContaining(`coverage was ${shown}:`)]);
      expect(verdictView(r).label).toBe('faithful'); // as recorded
      expect(verdictView(r).tone).toBe('pending');
      const { unmount } = render(<ReplayProvenance view={view([r])} loading={false} capsuleRef="" />);
      expect(screen.getByText(`network coverage: ${shown}`)).toBeInTheDocument();
      unmount();
    }
    const complete = replay({ fidelity, counts: CLEAN, network_observation_coverage: 'complete' });
    expect(faithfulCaveats(complete)).toEqual([]);
    expect(verdictView(complete).tone).toBe('success');
  });

  it('is empty for any verdict other than faithful', () => {
    expect(faithfulCaveats(replay({ fidelity: { verdict: 'diverged' }, counts: { model_calls_mocked: 0, tool_calls_mocked: 0 } }))).toEqual([]);
    expect(faithfulCaveats(replay({ fidelity: null }))).toEqual([]);
  });

  it('reads a response without counts or calls as not recorded, never crashing', () => {
    const partial = { ...replay({ fidelity: { verdict: 'faithful', checks: OBSERVED } }) } as Partial<RecordedReplay>;
    delete partial.counts;
    delete partial.calls;
    const r = partial as RecordedReplay;
    expect(servedCount(r)).toBeNull();
    expect(notServedRows(r)).toEqual([]);
    expect(faithfulCaveats(r)[0]).toMatch(/served no recorded|Served count not recorded/);
  });
});

describe('provenanceLabel and checkOutcome', () => {
  it('labels each provenance kind', () => {
    expect(provenanceLabel(call()).text).toBe('served from capsule');
    expect(provenanceLabel(call({ provenance: 'live' })).text).toBe('ran live');
    expect(provenanceLabel(call({ provenance: 'live' })).tone).toBe('danger');
    expect(provenanceLabel(call({ provenance: 'refused' })).text).toBe('refused');
    expect(provenanceLabel(call({ provenance: 'unmatched' })).text).toMatch(/not served/);
    expect(provenanceLabel(call({ provenance: 'unknown', placeholder: 'teleported' })).text).toBe('unknown: teleported');
  });

  it('reads equal: null as not compared, never equal', () => {
    expect(checkOutcome(null).text).toBe('not compared');
    expect(checkOutcome(undefined).text).toBe('not compared');
    expect(checkOutcome(true).text).toBe('equal');
    expect(checkOutcome(false).text).toBe('differs');
  });

  it('lists only the not-served counters the result reported', () => {
    const rows = notServedRows(replay());
    expect(rows.map(r => r.key)).toEqual(['model_calls_live', 'tool_calls_not_interceptable']);
  });
});

describe('ReplayProvenance', () => {
  it('shows the verdict, the checks and one row per call', () => {
    render(<ReplayProvenance view={view([replay()])} loading={false} capsuleRef="/runs/R1" />);
    const list = screen.getByRole('list', { name: 'Recorded replays' });
    expect(within(list).getByText('fidelity: diverged')).toBeInTheDocument();
    expect(within(list).getByText('not compared')).toBeInTheDocument();
    expect(within(list).getByText(/advisory — never decides the verdict/)).toBeInTheDocument();
    const table = within(list).getByRole('table');
    const rows = within(table).getAllByRole('row');
    expect(rows).toHaveLength(5); // header + 4 calls
    expect(within(rows[1]).getByText('served from capsule')).toBeInTheDocument();
    expect(within(rows[2]).getByText('ran live')).toBeInTheDocument();
    expect(within(rows[4]).getByText('refused')).toBeInTheDocument();
    expect(within(list).getByText(/nova diff \/runs\/R1 \/home\/u\/.novafabric\/replays\/RP1/)).toBeInTheDocument();
  });

  it('has no control that starts a replay', () => {
    render(<ReplayProvenance view={view([replay()])} loading={false} capsuleRef="/runs/R1" />);
    // The only interactive elements are the <details> disclosures.
    expect(screen.queryAllByRole('button').every(b => b.tagName === 'SUMMARY')).toBe(true);
    expect(document.querySelectorAll('button')).toHaveLength(0);
  });

  it('names what was not compared beside the verdict, also on a collapsed entry', () => {
    const r = replay({
      fidelity: { verdict: 'faithful', checks: without('file_effects', { equal: null }), unchecked: ['file_effects'] },
      counts: CLEAN,
    });
    render(<ReplayProvenance view={view([r])} loading={false} capsuleRef="" />);
    const summary = document.querySelector('summary')!;
    expect(summary).toHaveTextContent('fidelity: not_compared');
    expect(summary).not.toHaveTextContent('fidelity: faithful');
    expect(summary).toHaveTextContent('not compared: file_effects');
  });

  it('says when no replay is recorded and when the server does not report them', () => {
    const { rerender } = render(<ReplayProvenance view={view([])} loading={false} capsuleRef="" />);
    expect(screen.getByText(/No replay of this run has been recorded/)).toBeInTheDocument();
    rerender(<ReplayProvenance view={view(undefined)} loading={false} capsuleRef="" />);
    expect(screen.getByText(/does not report recorded replays/)).toBeInTheDocument();
  });

  it('reports a listing error as unknown, not as "none recorded"', () => {
    render(<ReplayProvenance view={view([], { recorded_replays_error: 'PermissionError: denied' })} loading={false} capsuleRef="" />);
    expect(screen.getByRole('alert')).toHaveTextContent(/Whether any exist is unknown/);
    expect(screen.queryByText(/No replay of this run has been recorded/)).toBeNull();
  });

  it('reports per-call data it could not read instead of inventing rows', () => {
    const r = replay({ calls: [], calls_state: 'over_limit', calls_error: 'model-calls.jsonl is 9 bytes, over the 8-byte bound' });
    render(<ReplayProvenance view={view([r])} loading={false} capsuleRef="" />);
    expect(screen.getByRole('alert')).toHaveTextContent(/Per-call provenance is unavailable: model-calls.jsonl/);
    expect(screen.queryByRole('table')).toBeNull();
    // No capsule path: no compare command.
    expect(screen.queryByText(/nova diff/)).toBeNull();
  });

  it('shows a result without a verdict as having none', () => {
    const r = replay({ mode: 'forensic', fidelity: null, calls: [], calls_state: 'absent', counts: {} });
    render(<ReplayProvenance view={view([r])} loading={false} capsuleRef="/runs/R1" />);
    expect(screen.getByText('no fidelity verdict')).toBeInTheDocument();
    expect(screen.queryByText(/faithful/)).toBeNull();
    expect(screen.getByText(/recorded only by mocked replays/)).toBeInTheDocument();
  });

  it('shows the zero-call caveat beside an unchanged faithful verdict', () => {
    const r = replay({ fidelity: { verdict: 'faithful', checks: OBSERVED }, counts: { model_calls_mocked: 0, tool_calls_mocked: 0 }, calls: [] });
    render(<ReplayProvenance view={view([r])} loading={false} capsuleRef="" />);
    expect(screen.getByText('fidelity: faithful')).toBeInTheDocument();
    const notes = screen.getAllByRole('note');
    expect(notes).toHaveLength(1);
    expect(notes[0]).toHaveTextContent(/covers only the process outcome/);
  });

  it('counts results and calls it did not list', () => {
    const r = replay({ calls_not_listed: 3 });
    render(<ReplayProvenance view={view([r], { recorded_replays_not_listed: 2 })} loading={false} capsuleRef="" />);
    expect(screen.getByText('3 more calls not listed here.')).toBeInTheDocument();
    expect(screen.getByText('2 older replays not listed.')).toBeInTheDocument();
  });
});

describe('Replay workspace hook-up', () => {
  it('lists recorded replays from the same read, and starts nothing', async () => {
    const run: RunSummary = {
      run_id: 'R1', status: 'success', created_at: '2026-11-27T10:00:00Z', finished_at: null,
      duration_ms: 1000, exit_code: 0, model_call_count: 2, tool_call_count: 0, mutating_tool_count: 0,
      command: ['python', 'agent.py'], novafabric_version: '0.109.0', capsule_path: '/runs/R1',
    };
    const load = vi.fn(async () => view([replay()]));
    const onAction = vi.fn();
    render(<ReplayWorkspace run={run} capsulePath="/runs/R1" onAction={onAction} load={load} />);
    const region = await screen.findByRole('region', { name: 'Recorded replays' });
    expect(await within(region).findByText('fidelity: diverged')).toBeInTheDocument();
    expect(load).toHaveBeenCalledTimes(1);
    expect(onAction).not.toHaveBeenCalled();
  });
});

describe('ReplayProvenance: partial responses and scan bounds', () => {
  it('renders a result without counts, calls or check lists', () => {
    const partial = { ...replay({ fidelity: { verdict: 'faithful', checks: 'bad' as unknown as [] } }) } as Partial<RecordedReplay>;
    delete partial.counts;
    delete partial.calls;
    render(<ReplayProvenance view={view([partial as RecordedReplay])} loading={false} capsuleRef="" />);
    expect(screen.getByText('fidelity: not_compared')).toBeInTheDocument();
    expect(screen.getByText('Not reported by this result.')).toBeInTheDocument();
    expect(screen.getByText('The replay capsule records no model or tool call.')).toBeInTheDocument();
  });

  it('names the counters beside a faithful verdict in the panel', () => {
    render(<ReplayProvenance view={view([replay({ fidelity: { verdict: 'faithful', checks: OBSERVED } })])} loading={false} capsuleRef="" />);
    expect(screen.getByRole('note')).toHaveTextContent(/1 model calls ran live/);
  });

  it('says older replays may not be listed instead of "none recorded" when directories were not scanned', () => {
    render(<ReplayProvenance view={view([], { recorded_replays_dirs_not_scanned: 3 })} loading={false} capsuleRef="" />);
    expect(screen.queryByText(/No replay of this run has been recorded/)).toBeNull();
    expect(screen.getByRole('note')).toHaveTextContent(/3 older directories were not examined/);
    expect(screen.getByRole('note')).toHaveTextContent(/older replays of this run may not be listed/);
  });

  it('ignores a non-list recorded_replays instead of crashing', () => {
    const bad = view(undefined, { recorded_replays: 'nope' as unknown as RecordedReplay[] });
    render(<ReplayProvenance view={bad} loading={false} capsuleRef="" />);
    expect(screen.getByText(/does not report recorded replays/)).toBeInTheDocument();
  });
});
