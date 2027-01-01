/** The verify, radar and X-ray commands name the capsule directory of the run in the field (#283). */
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const getRunManifest = vi.hoisted(() => vi.fn());

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    getRunManifest, capsuleVerify: () => new Promise(() => {}),
    getRunTrustRadar: () => new Promise(() => {}), getRunRedactionXray: () => new Promise(() => {}),
  },
}));
vi.mock('@/components/ui/CapabilityGate', () => ({ default: ({ children }: { children: React.ReactNode }) => children }));

import CapsuleVerifyPanel from '@/components/dashboard/tabs/seal/CapsuleVerifyPanel';
import RedactionXrayPanel from '@/components/dashboard/tabs/seal/RedactionXrayPanel';
import TrustRadarPanel from '@/components/dashboard/tabs/seal/TrustRadarPanel';

afterEach(() => { cleanup(); getRunManifest.mockReset(); });

const line = (start: string) =>
  screen.getByText((_, el) => (el?.tagName === 'CODE' || el?.tagName === 'PRE') && !!el.textContent?.startsWith(`${start} `)).textContent;

describe.each([
  ['nova verify', CapsuleVerifyPanel, 'Run ID'],
  ['nova trust-radar', TrustRadarPanel, 'Run ID for the trust radar'],
  ['nova redaction-xray', RedactionXrayPanel, 'Run ID for the redaction X-ray'],
] as const)('%s', (command, Panel, field) => {
  // `nova verify` takes the directory as its argument; the other two as an option.
  const shown = (dir: string) => (command === 'nova verify' ? `${command} ${dir}` : `${command} --capsule ${dir}`);

  it('names the capsule of a listed run, and leaves a gap otherwise', async () => {
    getRunManifest.mockResolvedValue({ capsule_path: '/c/my runs/R1' });
    render(<Panel runIds={['R1']} />);
    expect(line(command)).toBe(shown('<capsule_dir>'));
    fireEvent.change(screen.getByLabelText(field, { selector: 'input' }), { target: { value: 'R1' } });
    await waitFor(() => expect(line(command)).toBe(shown("'/c/my runs/R1'")));
    fireEvent.change(screen.getByLabelText(field, { selector: 'input' }), { target: { value: 'R' } });
    expect(line(command)).toBe(shown('<capsule_dir>'));
    expect(getRunManifest).toHaveBeenCalledTimes(1);
  });

  it('keeps the gap when the run cannot be read', async () => {
    getRunManifest.mockRejectedValue(new Error('404'));
    render(<Panel runIds={['R1']} />);
    fireEvent.change(screen.getByLabelText(field, { selector: 'input' }), { target: { value: 'R1' } });
    await waitFor(() => expect(getRunManifest).toHaveBeenCalled());
    expect(line(command)).toBe(shown('<capsule_dir>'));
  });
});
