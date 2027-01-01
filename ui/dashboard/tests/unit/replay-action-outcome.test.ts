/**
 * #269 — a replay toast follows the real outcome. The Runs tab showed a
 * success-toned "Forensic replay failure" and "Semantic analysis complete" for
 * an aborted replay; a replay POST had no deadline; and a 200 body of
 * `{ ok: false }` was read as a result. Never a success toast for a denied,
 * failed or incomplete replay.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { api, REPLAY_DEADLINE_MS, TOKEN_KEY, BASE_KEY } from '@/lib/api';
import { replayActionFlash, replayActionErrorText } from '@/components/dashboard/tabs/runs/replayOutcome';
import type { ReplayResult } from '@/components/dashboard/tabs/runs/types';

const result = (over: Partial<ReplayResult> = {}): ReplayResult => ({
  replay_id: '01JREPLAYIDXXXXXXXXXXXXXXX',
  replay_of_run_id: 'RUN',
  mode: 'forensic',
  status: 'success',
  start_time: '2026-12-12T00:00:00Z',
  end_time: '2026-12-12T00:00:01Z',
  duration_ms: 1000,
  policy_flags_used: [],
  env_warnings: [],
  model_calls_mocked: 0,
  tool_calls_mocked: 0,
  ...over,
});

describe('replayActionFlash: forensic replay', () => {
  it('a completed replay is a success toast', () => {
    const f = replayActionFlash('replay', result({ status: 'success', exit_code: 0 }));
    expect(f.tone).toBe('success');
    expect(f.text).toContain('Forensic replay');
  });

  it.each(['failure', 'aborted', 'dry_run', '', 'something-new'])('status %j is an error toast', status => {
    const f = replayActionFlash('replay', result({ status }));
    expect(f.tone).toBe('error');
  });

  it('a failed replay names its exit code', () => {
    const f = replayActionFlash('replay', result({ status: 'failure', exit_code: 3 }));
    expect(f.tone).toBe('error');
    expect(f.text).toContain('exit code 3');
  });

  it('a refused (aborted) replay says why, from the recorded error', () => {
    const f = replayActionFlash('replay', result({
      status: 'aborted',
      error: { type: 'CapsuleNotReplayable', message: 'the capsule records no command' },
    }));
    expect(f.tone).toBe('error');
    expect(f.text).toContain('the capsule records no command');
  });

  it('a result with no status and no id is still an error, and does not throw', () => {
    const r = { ...result(), status: undefined, replay_id: undefined } as unknown as ReplayResult;
    expect(replayActionFlash('replay', r).tone).toBe('error');
  });
});

describe('replayActionFlash: dry-run', () => {
  it('a dry-run with no denied tool is a success toast', () => {
    const f = replayActionFlash('dry-run', result({ status: 'dry_run', dry_run_report: '  [ALLOW] read_file\n' }));
    expect(f.tone).toBe('success');
  });

  it('a dry-run that checked no call is not a success', () => {
    const f = replayActionFlash('dry-run', result({
      status: 'dry_run', dry_run_report: '[dry-run] No tool calls in this capsule.\n',
    }));
    expect(f.tone).toBe('info');
    expect(f.text).toContain('no tool call checked');
  });

  it('a denied tool is an error toast', () => {
    const f = replayActionFlash('dry-run', result({ status: 'dry_run', dry_run_report: '  [DENY] rm_rf\n' }));
    expect(f.tone).toBe('error');
    expect(f.text).toContain('1 tool(s) would be denied');
  });

  it('a dry-run that recorded a refusal is an error, even with status dry_run', () => {
    const f = replayActionFlash('dry-run', result({
      status: 'dry_run', dry_run_report: '', error: { type: 'Refused', message: 'hermetic check failed' },
    }));
    expect(f.tone).toBe('error');
    expect(f.text).toContain('hermetic check failed');
  });

  it('an aborted dry-run is an error, not "0 tool(s) would be denied"', () => {
    const f = replayActionFlash('dry-run', result({ status: 'aborted' }));
    expect(f.tone).toBe('error');
    expect(f.text).not.toContain('0 tool(s)');
  });
});

describe('replayActionFlash: semantic', () => {
  it('a scored analysis is a success toast with the score', () => {
    const f = replayActionFlash('semantic', result({ mode: 'semantic', status: 'success', similarity_score: 0.875 }));
    expect(f.tone).toBe('success');
    expect(f.text).toContain('87.5%');
  });

  it('an aborted semantic replay is an error toast, never "complete"', () => {
    const f = replayActionFlash('semantic', result({ mode: 'semantic', status: 'aborted', similarity_score: null }));
    expect(f.tone).toBe('error');
    expect(f.text).not.toMatch(/complete/i);
  });

  it.each([
    'fewer than 2 model responses (1); there is nothing to compare, so no similarity score',
    'none of the 2 model responses has text, so no text was compared and there is no similarity score',
  ])('nothing to compare is neither a success nor an error, and says why: %s', reason => {
    const f = replayActionFlash('semantic', result({
      mode: 'semantic', status: 'success', similarity_score: null, divergence_reason: reason,
    }));
    expect(f.tone).toBe('info');
    expect(f.text).toContain(reason);
  });

  it('no score with call lines left unread stays an error', () => {
    const f = replayActionFlash('semantic', result({
      mode: 'semantic', status: 'success', similarity_score: null,
      env_warnings: [{ field: 'model-calls.jsonl', severity: 'major' }],
    }));
    expect(f.tone).toBe('error');
  });

  it('a comparison cut by a limit is an error', () => {
    const f = replayActionFlash('semantic', result({
      mode: 'semantic', status: 'failure', exit_code: 1, similarity_score: null,
      divergence_reason: 'incomplete comparison',
    }));
    expect(f.tone).toBe('error');
  });
});

describe('replayActionFlash: exact', () => {
  it('eligible is a success toast', () => {
    expect(replayActionFlash('exact', result({ mode: 'exact', status: 'success', exact_eligible: true })).tone).toBe('success');
  });

  it.each([
    [{ status: 'failure', exact_eligible: false }],
    [{ status: 'aborted', exact_eligible: null }],
    [{ status: 'aborted', exact_eligible: true }],
  ])('%j is an error toast', over => {
    expect(replayActionFlash('exact', result({ mode: 'exact', ...over })).tone).toBe('error');
  });
});

describe('replayActionErrorText', () => {
  it('a timeout says the replay may still be running, not that it failed', () => {
    const e = Object.assign(new Error('the server did not answer within 300 s'), { name: 'TimeoutError' });
    const text = replayActionErrorText('replay', e);
    expect(text).toMatch(/timed out/i);
    expect(text).toMatch(/may still be running/i);
    expect(text).not.toMatch(/failed/i);
  });

  it('any other error is reported as a failure with its message', () => {
    const text = replayActionErrorText('semantic', Object.assign(new Error('engine crashed'), { status: 500 }));
    expect(text).toBe('Semantic replay failed: engine crashed');
  });

  it.each([403, 401] as const)('a %i is a refusal by the server, never "failed"', status => {
    const text = replayActionErrorText('replay', Object.assign(new Error('replay is disabled for this token'), { status }));
    expect(text).toBe(`Forensic replay refused by the server (HTTP ${status}): replay is disabled for this token`);
    expect(text).not.toMatch(/failed|success/i);
  });

  it('a 200 body of ok:false is not a refusal by status: it keeps the server reason', () => {
    const text = replayActionErrorText('replay', Object.assign(new Error('replay denied by policy'), { status: 200 }));
    expect(text).toBe('Forensic replay failed: replay denied by policy');
  });

  it('a cancelled request is not called a timeout', () => {
    expect(replayActionErrorText('replay', new DOMException('aborted', 'AbortError'))).not.toMatch(/timed out/i);
  });
});

/** A request that never answers, but gives up when its signal does, like real fetch. */
function never<T>(signal?: AbortSignal | null): Promise<T> {
  return new Promise<T>((_resolve, reject) => {
    signal?.addEventListener('abort', () => reject(signal.reason));
  });
}

describe('replay POSTs (lib/api)', () => {
  beforeEach(() => {
    localStorage.setItem(TOKEN_KEY, 'tok');
    localStorage.setItem(BASE_KEY, 'http://serve.test');
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    localStorage.clear();
  });

  const answer = (body: unknown, status = 200) => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(body), { status })));
  };

  it.each(['forensicReplay', 'dryRunReplay', 'semanticReplay', 'exactReplay'] as const)(
    '%s rejects a 200 body of ok:false with the server reason', async fn => {
    answer({ ok: false, error: 'replay denied by policy' });
    await expect(api[fn]('RUN')).rejects.toThrow('replay denied by policy');
  },
  );

  it('rejects a 200 body with no result object', async () => {
    answer({ ok: true });
    await expect(api.forensicReplay('RUN')).rejects.toThrow(/no replay result/);
  });

  it('a 403 refusal rejects with the server detail', async () => {
    answer({ detail: 'replay is disabled for this token' }, 403);
    await expect(api.semanticReplay('RUN')).rejects.toThrow('replay is disabled for this token');
  });

  it('returns the result of a completed replay', async () => {
    answer({ ok: true, result: { replay_id: 'R1', status: 'success' } });
    await expect(api.forensicReplay('RUN')).resolves.toEqual({ ok: true, result: { replay_id: 'R1', status: 'success' } });
  });

  it('gives up at REPLAY_DEADLINE_MS with a timeout error, and not before', async () => {
    vi.useFakeTimers();
    vi.stubGlobal('fetch', vi.fn((_url: string, init?: RequestInit) => never<Response>(init?.signal)));
    let settled = false;
    const caught = api.forensicReplay('RUN').catch((e: unknown) => e).finally(() => { settled = true; });

    await vi.advanceTimersByTimeAsync(REPLAY_DEADLINE_MS - 1);
    expect(settled).toBe(false);

    await vi.advanceTimersByTimeAsync(1);
    const e = (await caught) as Error;
    expect(e.name).toBe('TimeoutError');
    const text = replayActionErrorText('replay', e);
    expect(text).toMatch(/may still be running/i);
    expect(text).toContain(`${REPLAY_DEADLINE_MS / 1000} s`);
  });
});
