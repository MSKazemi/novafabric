/**
 * A capsule whose manifest has a null or empty `run_id` is listed under its directory
 * name. The inspector read the raw manifest, so for that run it showed no id, fetched
 * no redaction proof and opened no file.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const getRedactionProof = vi.fn();
const getRunFile = vi.fn();

vi.mock('@/lib/api', () => ({
  api: {
    getRedactionProof: (...a: unknown[]) => getRedactionProof(...a),
    getRunFile: (...a: unknown[]) => getRunFile(...a),
    listRuns: vi.fn(async () => ({ runs: [] })),
  },
}));

import CapsuleInspector from '@/components/capsule/CapsuleInspector';

const unnamed = (run_id: string | null) => ({
  runId: '01DIR00000000000000000001',
  capsule: { run_id, schema_version: '0.1.0' },
  capsuleYaml: '',
  modelCalls: [],
  toolCalls: [],
  trace: [],
  inputs: [{ name: 'prompt.txt', size_bytes: 3 }],
});

describe.each([null, ''])('CapsuleInspector with a manifest run_id of %j', (runId) => {
  beforeEach(() => {
    getRedactionProof.mockReset().mockResolvedValue({ findings: [] });
    getRunFile.mockReset().mockResolvedValue({ content: 'abc' });
  });

  it('asks for the redaction proof and the files of the listed run', async () => {
    render(<CapsuleInspector capsuleData={unnamed(runId)} />);
    expect(screen.getByText('Files of 01DIR00000000000000000001')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /redaction-proof\.json/ }));
    await waitFor(() => expect(getRedactionProof).toHaveBeenCalledWith('01DIR00000000000000000001'));
    fireEvent.click(screen.getByRole('button', { name: /prompt\.txt/ }));
    await waitFor(() =>
      expect(getRunFile).toHaveBeenCalledWith('01DIR00000000000000000001', 'inputs/prompt.txt'),
    );
  });
});
