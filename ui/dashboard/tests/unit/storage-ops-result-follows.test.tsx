/**
 * Infra tab → Storage Operations: the "OK" from validating one bucket stayed on screen
 * after the bucket field changed, reading as a validation of the new bucket; one run's
 * dual-object keys stayed under another run id. Each result now names what it was made
 * for and shows only while the fields still hold it.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const storageValidate = vi.fn();
const storageInspect = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    storageValidate: (...a: unknown[]) => storageValidate(...a),
    storageInspect: (...a: unknown[]) => storageInspect(...a),
  },
}));

import StorageOpsCard from '@/components/dashboard/tabs/infra/StorageOpsCard';

beforeEach(() => {
  storageValidate.mockReset();
  storageInspect.mockReset();
});

describe('StorageOpsCard results follow their inputs', () => {
  it('an OK names its bucket and disappears when the bucket changes', async () => {
    storageValidate.mockResolvedValue({ ok: true, endpoint: null, bucket: 'nova-capsules', result: { mode: 'COMPLIANCE' } });
    render(<StorageOpsCard runIds={[]} />);
    fireEvent.click(screen.getByRole('button', { name: 'Validate' }));
    expect(await screen.findByText(/^OK — /)).toBeTruthy();
    expect(screen.getByText('bucket nova-capsules · configured endpoint')).toBeTruthy();

    fireEvent.change(screen.getByLabelText('S3 bucket name'), { target: { value: 'other-bucket' } });
    expect(screen.queryByText(/^OK — /)).toBeNull();

    fireEvent.change(screen.getByLabelText('S3 bucket name'), { target: { value: 'nova-capsules' } });
    expect(screen.getByText(/^OK — /)).toBeTruthy();
  });

  it('one run\'s object keys are not shown under another run id', async () => {
    storageInspect.mockResolvedValue({
      run_id: 'run-a', audit_object_key: 'audit/run-a.json', pii_object_key: null,
      cap003_enabled: false, layout: 'split', note: 'computed',
    });
    render(<StorageOpsCard runIds={[]} />);
    const field = screen.getByLabelText('Run ID to inspect the dual-object split');
    fireEvent.change(field, { target: { value: 'run-a' } });
    fireEvent.click(screen.getByRole('button', { name: 'Inspect' }));
    expect(await screen.findByText('audit/run-a.json')).toBeTruthy();
    expect(screen.getByText('run-a')).toBeTruthy();

    fireEvent.change(field, { target: { value: 'run-b' } });
    expect(screen.queryByText('audit/run-a.json')).toBeNull();
  });

  it('an inspect failure is shown only for the run it was for', async () => {
    storageInspect.mockRejectedValue(new Error('404 run not found'));
    render(<StorageOpsCard runIds={[]} />);
    const field = screen.getByLabelText('Run ID to inspect the dual-object split');
    fireEvent.change(field, { target: { value: 'run-x' } });
    fireEvent.click(screen.getByRole('button', { name: 'Inspect' }));
    expect(await screen.findByText('404 run not found')).toBeTruthy();
    fireEvent.change(field, { target: { value: 'run-y' } });
    expect(screen.queryByText('404 run not found')).toBeNull();
  });
});
