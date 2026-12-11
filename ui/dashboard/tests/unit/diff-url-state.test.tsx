/**
 * Issue #270 — the Diff tab's A/B run ids live in the URL (?run_a= & ?run_b=).
 */
import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';
import { parseDiffPair, useDiffPairUrl, withDiffPair } from '@/lib/diffUrlState';

describe('parseDiffPair', () => {
  it('reads both ids', () => {
    expect(parseDiffPair('?run_a=run-1&run_b=run-2')).toEqual({ a: 'run-1', b: 'run-2' });
  });

  it('reads a missing id as empty', () => {
    expect(parseDiffPair('?run_a=run-1')).toEqual({ a: 'run-1', b: '' });
    expect(parseDiffPair('')).toEqual({ a: '', b: '' });
  });

  it('reads an unusable id as empty instead of passing it on', () => {
    expect(parseDiffPair('?run_a=..%2Fetc&run_b=ok')).toEqual({ a: '', b: 'ok' });
    expect(parseDiffPair(`?run_a=${'x'.repeat(5000)}`).a).toBe('');
  });
});

describe('withDiffPair', () => {
  it('writes ids, keeps other params, never adds a token', () => {
    const qs = withDiffPair('?tab=diff', { a: 'run-1', b: 'run-2' });
    const p = new URLSearchParams(qs);
    expect(p.get('tab')).toBe('diff');
    expect(p.get('run_a')).toBe('run-1');
    expect(p.get('run_b')).toBe('run-2');
    expect(p.has('token')).toBe(false);
  });

  it('removes an empty id and round-trips through parseDiffPair', () => {
    const qs = withDiffPair('?run_a=old&run_b=old2', { a: 'new', b: '' });
    expect(new URLSearchParams(qs).has('run_b')).toBe(false);
    expect(parseDiffPair(qs)).toEqual({ a: 'new', b: '' });
  });

  it('encodes ids that need escaping and decodes them back', () => {
    const pair = { a: 'run a&b', b: 'run=2' };
    expect(parseDiffPair(withDiffPair('', pair))).toEqual(pair);
  });
});

describe('useDiffPairUrl', () => {
  beforeEach(() => {
    window.history.replaceState({}, '', '/dashboard');
  });

  it('restores the pair from the URL on load', () => {
    window.history.replaceState({}, '', '/dashboard?run_a=r1&run_b=r2');
    const { result } = renderHook(() => useDiffPairUrl());
    expect(result.current[0]).toEqual({ a: 'r1', b: 'r2' });
  });

  it('writes the pair to the URL', () => {
    const { result } = renderHook(() => useDiffPairUrl());
    act(() => result.current[1]({ a: 'r1', b: 'r2' }));
    expect(window.location.search).toBe('?run_a=r1&run_b=r2');
  });

  it('push adds a history entry and popstate restores the earlier pair', () => {
    window.history.replaceState({}, '', '/dashboard?run_a=r1&run_b=r2');
    const { result } = renderHook(() => useDiffPairUrl());
    const before = window.history.length;
    act(() => result.current[1]({ a: 'r2', b: 'r1' }, { push: true }));
    expect(window.history.length).toBe(before + 1);
    expect(result.current[0]).toEqual({ a: 'r2', b: 'r1' });
    act(() => {
      window.history.replaceState({}, '', '/dashboard?run_a=r1&run_b=r2');
      window.dispatchEvent(new PopStateEvent('popstate'));
    });
    expect(result.current[0]).toEqual({ a: 'r1', b: 'r2' });
  });

  it('the default write replaces the entry instead of adding one', () => {
    const { result } = renderHook(() => useDiffPairUrl());
    const before = window.history.length;
    act(() => result.current[1]({ a: 'r1', b: '' }));
    expect(window.history.length).toBe(before);
  });
});
