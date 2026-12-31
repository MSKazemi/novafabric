/**
 * The coverage panel shows the counts `nova aibom status` prints: a sealed capsule
 * without an AI-BOM has its own count and is not "missing", and so does an invalid one.
 */
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const status = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: { aibomStatus: () => status() },
}));

import AIBOMStatusPanel from '@/components/dashboard/tabs/compliance/AIBOMStatusPanel';

const BODY = {
  ok: true,
  regulation: 'EU Cyber Resilience Act',
  cra_deadline: '2027-12-11',
  spec_version: 'CycloneDX ML-BOM 1.7',
  capsule_directory: '/tmp/runs',
  total_capsules: 15,
  capsules_with_aibom: 1,
  capsules_missing_aibom: 2,
  capsules_sealed_without_aibom: 5,
  capsules_invalid_aibom: 7,
  coverage_status: 'partial',
  note: '',
};

const count = (label: string) => screen.getByText(label).previousElementSibling?.textContent;

describe('AIBOMStatusPanel counts', () => {
  it('shows sealed and invalid capsules apart from missing ones', async () => {
    status.mockResolvedValue(BODY);
    render(<AIBOMStatusPanel />);
    await screen.findByText('total');
    expect(count('missing')).toBe('2');
    expect(count('sealed')).toBe('5');
    expect(count('invalid')).toBe('7');
    expect(screen.getByText(/nova export-aibom '<capsule_dir>' --output <path>/)).toBeTruthy();
  });

  it('says nothing about sealed capsules when there are none', async () => {
    status.mockResolvedValue({ ...BODY, capsules_sealed_without_aibom: 0 });
    render(<AIBOMStatusPanel />);
    await screen.findByText('total');
    expect(count('sealed')).toBe('0');
    expect(screen.queryByText(/nova export-aibom/)).toBeNull();
  });
});

describe('AIBOMStatusPanel percentage', () => {
  it('never rounds a partial coverage up to 100%', async () => {
    status.mockResolvedValue({ ...BODY, total_capsules: 200, capsules_with_aibom: 199 });
    render(<AIBOMStatusPanel />);
    expect(await screen.findByText('99% covered')).toBeTruthy();
  });
});
