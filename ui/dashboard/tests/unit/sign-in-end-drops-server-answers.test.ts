/**
 * What one server said must not answer for the next one. The installed-extras report was
 * kept for the life of the page, so after a Disconnect the panels of the next server
 * showed the install state of the last one.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

const doctor = vi.hoisted(() => vi.fn());
vi.mock('@/lib/api', async (orig) => {
  const real = await orig<typeof import('@/lib/api')>();
  return { ...real, api: { ...real.api, doctor } };
});

import { clearConnection, disconnect, setConnection } from '@/lib/api';
import { loadExtras, resetExtrasCache } from '@/lib/capabilities';

const report = (name: string) => ({ extras: [{ name, installed: true }] });

beforeEach(() => {
  localStorage.clear();
  resetExtrasCache();
  doctor.mockReset().mockResolvedValueOnce(report('first')).mockResolvedValue(report('second'));
});

describe('the installed-extras report', () => {
  it('is read once while the sign-in lasts', async () => {
    setConnection('token-a', 'http://127.0.0.1:4321');
    await loadExtras();
    expect((await loadExtras())?.[0].name).toBe('first');
    expect(doctor).toHaveBeenCalledTimes(1);
  });

  it.each([
    ['a Disconnect', disconnect],
    ['a refused credential', clearConnection],
  ])('is read again after %s', async (_name, end) => {
    setConnection('token-a', 'http://127.0.0.1:4321');
    await loadExtras();
    end();
    setConnection('token-b', 'http://127.0.0.1:4400');
    expect((await loadExtras())?.[0].name).toBe('second');
  });
});
