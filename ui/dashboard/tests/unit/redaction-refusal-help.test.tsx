/**
 * The export panels cannot waive the redaction check. After that refusal they show the
 * server's words and the command that does it, and no button that would. Other
 * refusals (a seal that does not verify, which nothing waives) get no such command.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const auditBundle = vi.fn();
const exportRoCrate = vi.fn();
const exportExaminer = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    auditBundle: (...a: unknown[]) => auditBundle(...a),
    exportRoCrate: (...a: unknown[]) => exportRoCrate(...a),
    exportExaminer: (...a: unknown[]) => exportExaminer(...a),
  },
}));

import { ServeApiError } from '@/lib/api';
import { ToastProvider } from '@/lib/ToastContext';
import AuditBundlePanel from '@/components/dashboard/tabs/compliance/AuditBundlePanel';
import ExaminerPanel from '@/components/dashboard/tabs/compliance/ExaminerPanel';
import RoCrateExportPanel from '@/components/dashboard/tabs/compliance/RoCrateExportPanel';
import { runActionFailureText } from '@/components/dashboard/tabs/runs/actionMeta';

const REFUSAL =
  'capsule run-A: the capsule records unsafe_skips or has no usable redaction proof; ' +
  "set allow_unsafe_skips (needs scope 'operate') to export it";
const SEAL = 'capsule run-A: seal does not verify (tampered); not exported';

const CASES = [
  {
    name: 'AuditBundlePanel', mock: auditBundle, button: 'Generate bundle', field: null,
    ui: () => <ToastProvider><AuditBundlePanel /></ToastProvider>,
    command: /^nova audit bundle --profile \S+ --output audit-bundle\.zip --allow-unsafe-skips$/,
  },
  {
    name: 'RoCrateExportPanel', mock: exportRoCrate, button: 'Export RO-Crate', field: 'Run ID',
    ui: () => <RoCrateExportPanel runIds={[]} />,
    command: /^nova export-rocrate '<capsule_dir>' --allow-unsafe-skips$/,
  },
  {
    name: 'ExaminerPanel', mock: exportExaminer, button: 'Export', field: 'Capsule run ID',
    ui: () => <ExaminerPanel runIds={[]} />,
    command: /^nova export-examiner bagit run-A --data-dir '<capsule_dir>' --output-dir \.\/out --allow-unsafe-skips$/,
  },
] as const;

beforeEach(() => {
  for (const c of CASES) c.mock.mockReset();
});

describe.each(CASES)('$name after a refused export', ({ mock, button, field, ui, command }) => {
  function submit(message: string) {
    mock.mockRejectedValue(new ServeApiError(409, message));
    render(ui());
    if (field) fireEvent.change(screen.getByLabelText(field), { target: { value: 'run-A' } });
    fireEvent.click(screen.getByRole('button', { name: button }));
  }

  it('shows the refusal and the command that waives it, with no override button', async () => {
    submit(REFUSAL);
    expect(await screen.findByText(command)).toBeTruthy();
    expect(screen.getByRole('alert').textContent).toContain(REFUSAL);
    expect(screen.queryByRole('button', { name: /anyway|unsafe skips/i })).toBeNull();
    expect(mock).toHaveBeenCalledTimes(1);
  });

  it('offers no waiver for a seal that does not verify', async () => {
    submit(SEAL);
    expect(await screen.findByText(SEAL, { exact: false })).toBeTruthy();
    expect(screen.queryByText(/cannot override this check/)).toBeNull();
  });
});

describe('the run export of the Runs tab', () => {
  const cli = 'nova export-evidence capsule --output out.zip';

  it('says how to proceed after the redaction refusal', () => {
    const text = runActionFailureText('export', new ServeApiError(409, REFUSAL), cli);
    expect(text).toContain(REFUSAL);
    expect(text).toContain(`${cli} --allow-unsafe-skips`);
  });

  it('offers no waiver for any other refusal', () => {
    const text = runActionFailureText('export', new ServeApiError(409, SEAL), cli);
    expect(text).not.toContain('--allow-unsafe-skips');
  });
});
