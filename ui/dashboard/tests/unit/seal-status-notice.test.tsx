import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import ScanCoverage, { scanIsPartial } from '../../src/components/dashboard/trust/ScanCoverage';
import SealStatusNotice from '../../src/components/ui/SealStatusNotice';

describe('SealStatusNotice', () => {
  it('renders nothing for a response without a seal status', () => {
    const { container } = render(<SealStatusNotice source={{ ok: true }} />);
    expect(container.firstChild).toBeNull();
  });

  it('says that the seal failed, and why', () => {
    render(<SealStatusNotice source={{ seal_status: 'digest_mismatch', seal_reason: 'evidence_modified' }} />);
    const alert = screen.getByRole('alert');
    expect(alert.textContent).toContain('changed after it was sealed');
    expect(alert.textContent).toContain('Do not rely on values read from the run.');
    expect(alert.textContent).toContain('evidence_modified');
  });

  it('does not call an uncovered file a failed seal', () => {
    render(<SealStatusNotice source={{ seal_status: 'not_covered' }} />);
    const alert = screen.getByRole('alert');
    expect(alert.textContent).toContain('does not cover every file');
    expect(alert.textContent).not.toContain('failed');
  });

  it('does not blame a run whose seal could not be checked', () => {
    render(<SealStatusNotice source={{ seal_status: 'invalid', seal_reason: 'seal_config_unusable' }} />);
    const text = screen.getByRole('alert').textContent;
    expect(text).toContain('could not be checked');
    expect(text).toContain('NovaSeal configuration of the server');
    expect(text).not.toContain('failed verification');
  });
});

describe('ScanCoverage over a seal that does not verify', () => {
  it('is never a clean scan, and says so', () => {
    const data = { seal_status: 'invalid', seal_reason: 'signature_invalid' };
    expect(scanIsPartial(data)).toBe(true);
    render(<ScanCoverage data={data} />);
    expect(screen.getByRole('alert').textContent).toContain('failed verification');
  });
});
