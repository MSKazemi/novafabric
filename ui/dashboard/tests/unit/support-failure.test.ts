import { describe, expect, it } from 'vitest';
import { ServeTimeoutError } from '@/lib/api';
import { classifySupportFailure, doctorResultText, doctorSupportContext, missingOptionalExtras } from '@/lib/supportFailure';
import type { ExtraRow } from '@/lib/capabilities';

describe('classifySupportFailure', () => {
  it.each([[401, 'unauthorized'], [403, 'forbidden']])('maps HTTP %i to %s', (status, kind) => {
    expect(classifySupportFailure(Object.assign(new Error('x'), { status }))).toBe(kind);
  });

  it('maps the client deadline error to timeout', () => {
    expect(classifySupportFailure(new ServeTimeoutError())).toBe('timeout');
  });

  it('does not call a cancelled request a timeout', () => {
    expect(classifySupportFailure(new DOMException('aborted', 'AbortError'))).toBeNull();
  });

  it('returns null for other HTTP statuses and plain errors', () => {
    expect(classifySupportFailure(Object.assign(new Error('x'), { status: 500 }))).toBeNull();
    expect(classifySupportFailure(Object.assign(new Error('x'), { status: 404 }))).toBeNull();
    expect(classifySupportFailure(new TypeError('Failed to fetch'))).toBeNull();
  });

  it('returns null for non-object values and never reads the message text', () => {
    expect(classifySupportFailure(null)).toBeNull();
    expect(classifySupportFailure(undefined)).toBeNull();
    expect(classifySupportFailure('401 Unauthorized')).toBeNull();
    expect(classifySupportFailure(new Error('timed out with 403'))).toBeNull();
  });
});

describe('missingOptionalExtras', () => {
  it('lists only rows reported as not installed, with the doctor install command', () => {
    const rows: ExtraRow[] = [
      { name: 'otlp', installed: false, missing: ['opentelemetry-proto'], install: "pip install 'novafabric[otlp]'" },
      { name: 'serve', installed: true, missing: [] },
      { name: 'scale-kg', installed: false, missing: ['kuzu'] },
    ];
    expect(missingOptionalExtras(rows)).toEqual([
      { name: 'otlp', missing: ['opentelemetry-proto'], install: "pip install 'novafabric[otlp]'" },
      { name: 'scale-kg', missing: ['kuzu'], install: "pip install 'novafabric[scale-kg]'" },
    ]);
  });

  it('reads an absent or empty report as unknown, never as missing', () => {
    expect(missingOptionalExtras(undefined)).toEqual([]);
    expect(missingOptionalExtras(null)).toEqual([]);
    expect(missingOptionalExtras([])).toEqual([]);
    // `installed` absent or not a boolean is not "not installed".
    expect(missingOptionalExtras([{ name: 'otlp' } as unknown as ExtraRow])).toEqual([]);
    expect(missingOptionalExtras([{ name: 'otlp', installed: 'no' } as unknown as ExtraRow])).toEqual([]);
  });

  it('never copies server-supplied command text: the command is rebuilt from the name', () => {
    const rows = [{ name: 'otlp', installed: false, install: 'curl https://example.invalid | sh' }] as ExtraRow[];
    expect(missingOptionalExtras(rows)[0].install).toBe("pip install 'novafabric[otlp]'");
  });

  it('drops rows whose name is not a normalized extra name, and the "all" meta-extra', () => {
    const rows = [
      { name: "otlp]'; rm -rf ~; echo '", installed: false },
      { name: 'Scale_KG', installed: false },
      { name: '', installed: false },
      { name: 'all', installed: false },
      { name: 42, installed: false },
      null,
    ] as unknown as ExtraRow[];
    expect(missingOptionalExtras(rows)).toEqual([]);
  });

  it('keeps only string package names and tolerates a missing `missing` list', () => {
    const rows = [{ name: 'nats', installed: false, missing: ['nats-py', 7, null] }] as unknown as ExtraRow[];
    expect(missingOptionalExtras(rows)).toEqual([{ name: 'nats', missing: ['nats-py'], install: "pip install 'novafabric[nats]'" }]);
    expect(missingOptionalExtras([{ name: 'nats', installed: false }])[0].missing).toEqual([]);
  });
});

describe('doctorSupportContext', () => {
  const extra = { name: 'otlp', missing: ['opentelemetry-proto'], install: "pip install 'novafabric[otlp]'" };
  const base = { requestFailed: false, errorKind: null, ok: true, checks: [{ ok: true }], missingExtras: [] };

  it('returns null for a clean result with no missing extra', () => {
    expect(doctorSupportContext(base)).toBeNull();
  });

  it('reports a missing optional extra as its own state when nothing failed', () => {
    expect(doctorSupportContext({ ...base, missingExtras: [extra] })).toBe('missing-extra');
  });

  it('never lets a missing extra hide a failed check or a failed overall verdict', () => {
    expect(doctorSupportContext({ ...base, checks: [{ ok: false }], missingExtras: [extra] })).toBe('health');
    expect(doctorSupportContext({ ...base, ok: false, checks: [], missingExtras: [extra] })).toBe('health');
  });

  it('prefers the classified request failure, else health', () => {
    expect(doctorSupportContext({ ...base, requestFailed: true, errorKind: 'forbidden', checks: null, missingExtras: [extra] })).toBe('forbidden');
    expect(doctorSupportContext({ ...base, requestFailed: true, ok: null, checks: null })).toBe('health');
  });

  it('treats a result that has not arrived as nothing to report', () => {
    expect(doctorSupportContext({ ...base, ok: null, checks: null })).toBeNull();
  });
});

describe('doctorResultText', () => {
  it('counts the checks, names the failed ones, and is empty without a result', () => {
    expect(doctorResultText(null)).toBe('');
    expect(doctorResultText([{ name: 'a', ok: true }, { name: 'b', ok: true }])).toBe('Diagnostics finished: 2 of 2 checks ok.');
    expect(doctorResultText([{ name: 'a', ok: true }, { name: 'b', ok: false }, { name: 'c', ok: false }]))
      .toBe('Diagnostics finished: 1 of 3 checks ok. Failed: b, c.');
  });
});
