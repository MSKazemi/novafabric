/**
 * The AI-SBOM panel names the CycloneDX version the export actually writes: `nova
 * export-aibom` emits specVersion "1.7" (compliance/export/aibom.py, since v0.39.0),
 * but the panel still said "CycloneDX 1.6".
 */
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: { exportAibom: vi.fn() },
}));

import AIBOMExportPanel from '@/components/dashboard/tabs/compliance/AIBOMExportPanel';

describe('AIBOMExportPanel CycloneDX version', () => {
  it('names CycloneDX 1.7, the version the export writes', () => {
    render(<AIBOMExportPanel runIds={[]} />);
    expect(screen.getByText(/Export CycloneDX 1\.7 ML-BOM/)).toBeTruthy();
    expect(screen.getByText(/CycloneDX ML-BOM 1\.7 \(ECMA-424 2nd Edition\)/)).toBeTruthy();
  });

  it('no longer claims CycloneDX 1.6', () => {
    render(<AIBOMExportPanel runIds={[]} />);
    expect(screen.queryByText(/CycloneDX 1\.6|ML-BOM 1\.6/)).toBeNull();
  });
});
