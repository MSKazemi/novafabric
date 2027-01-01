/**
 * An export that signs says, before it runs, which key it signs with, when it
 * creates one, and what it writes. The run export named a key file the server
 * no longer creates and a CLI command that the CLI refuses without `--key`; the
 * system card signed, and could create a key, on one click with no preview.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const exportEvidence = vi.fn(async () => ({ ok: true, bundle_path: 'b.zip', size_bytes: 1 }));
const exportSystemCard = vi.fn(async (run_id: string): Promise<Record<string, unknown>> => ({ ok: true, run_id }));

vi.mock('@/lib/api', () => ({
  api: {
    searchRuns: async () => ({ items: [], next_cursor: null, total_approx: 0 }),
    filterRuns: async () => ({ items: [] }),
    getRun: async (id: string) => ({
      run_id: id, capsule_path: `/c/${id}`, manifest: { run_id: id }, trace: [], model_calls: [],
      tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
    }),
    suggestFilterValues: async () => ({ dimension: '', values: [], truncated: false, since: '', until: '' }),
    exportEvidence: (...a: unknown[]) => exportEvidence(...(a as [])),
    exportSystemCard: (id: string) => exportSystemCard(id),
    collectorStatus: async () => ({ detected: false }),
    storageStats: async () => ({ configured: false }),
    storageManifestChain: async () => ({ configured: false, entries: [] }),
  },
  FILTER_DIMENSIONS: ['status', 'model'],
  getConnection: () => ({ token: null, base: '' }),
  openManagedRunStream: () => ({ close: () => {} }),
  ServeApiError: class ServeApiError extends Error {},
}));

import RunsTab from '@/components/dashboard/tabs/RunsTab';
import StorageTab from '@/components/dashboard/tabs/StorageTab';
import { COMMANDS } from '@/components/dashboard/commands/commandRegistry';

beforeEach(() => {
  exportEvidence.mockClear();
  exportSystemCard.mockClear();
});

describe('run evidence export preview', () => {
  it('names the key, the replaced bundle and the key creation before anything is signed', async () => {
    window.history.replaceState({}, '', '/dashboard?tab=runs&run=DEEP');
    render(<RunsTab onFlash={() => {}} refreshTick={0} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Export evidence' }));
    const dialog = screen.getByRole('dialog');

    expect(dialog).toHaveTextContent('$NOVAFABRIC_HOME/keys/signing_key.pem');
    expect(dialog).toHaveTextContent('replaces a bundle already there under that name');
    expect(dialog).toHaveTextContent('one is created now and kept, also when the export is then refused');
    expect(dialog).toHaveTextContent('The CLI command creates no key');
    // `nova export-evidence` refuses to run without --key.
    expect(dialog).toHaveTextContent('--key ~/.novafabric/keys/signing_key.pem');
    expect(exportEvidence).not.toHaveBeenCalled();

    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(exportEvidence).not.toHaveBeenCalled();
  });
});

describe('system card export preview', () => {
  it('signs only after a confirmation that states the key and what is written', async () => {
    window.history.replaceState({}, '', '/dashboard?tab=storage&run_id=RUN1');
    render(<StorageTab />);
    const open = () => fireEvent.click(screen.getByRole('button', { name: 'Export system card' }));

    open();
    let dialog = screen.getByRole('dialog');
    expect(exportSystemCard).not.toHaveBeenCalled();
    expect(dialog).toHaveTextContent('$NOVAFABRIC_HOME/keys/ed25519.pem');
    expect(dialog).toHaveTextContent('not the Evidence Bundle signing key');
    expect(dialog).toHaveTextContent('one is created now and kept, also when the card then cannot be built');
    expect(dialog).toHaveTextContent('writes no card file. This page offers the signed card and the public key for download');
    expect(dialog).toHaveTextContent('The attempt is recorded in the dashboard audit log, also when it is refused or fails');
    expect(dialog).toHaveTextContent("nova export-system-card '<capsule_dir>' --output system-card.intoto.json");

    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(exportSystemCard).not.toHaveBeenCalled();

    open();
    dialog = screen.getByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Sign card' }));
    await waitFor(() => expect(exportSystemCard).toHaveBeenCalledWith('RUN1'));
    expect(exportSystemCard).toHaveBeenCalledTimes(1);
  });

  it('offers the signed card, the public key and the verify command', async () => {
    const sealed = { payload: 'cGF5bG9hZA==', signatures: [{ sig: 'c2ln' }] };
    const pem = '-----BEGIN PUBLIC KEY-----\nabc\n-----END PUBLIC KEY-----\n';
    exportSystemCard.mockResolvedValueOnce({ ok: true, run_id: 'RUN1', sealed, public_key_pem: pem });
    const saved: Array<[string, Blob]> = [];
    let blob = new Blob();
    URL.createObjectURL = vi.fn((b: Blob) => {
      blob = b;
      return 'blob:x';
    });
    URL.revokeObjectURL = vi.fn();
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      saved.push([this.download, blob]);
    });
    window.history.replaceState({}, '', '/dashboard?tab=storage&run_id=RUN1');
    render(<StorageTab />);
    expect(screen.queryByRole('button', { name: 'Download signed card' })).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Export system card' }));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Sign card' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Download signed card' }));
    fireEvent.click(screen.getByRole('button', { name: 'Download public key' }));

    expect(saved.map(([name]) => name)).toEqual(['system-card-RUN1.intoto.json', 'system-card-RUN1.pub.pem']);
    expect(JSON.parse(await saved[0][1].text())).toEqual(sealed);
    expect(await saved[1][1].text()).toBe(pem);
    expect(
      screen.getByText('nova verify-envelope system-card-RUN1.intoto.json --key system-card-RUN1.pub.pem'),
    ).toBeInTheDocument();
    click.mockRestore();
  });
});

describe('export-evidence command builder', () => {
  it('asks for --output and --key, which the CLI requires and never creates', () => {
    const cmd = COMMANDS.find((c) => c.name === 'nova export-evidence')!;
    const field = (key: string) => cmd.fields.find((f) => f.key === key)!;
    expect(field('output').required).toBe(true);
    expect(field('key').required).toBe(true);
    expect(field('key').hint).toContain('the CLI creates no key');
    expect(field('key').hint).toContain('~/.novafabric/keys/signing_key.pem');
    expect(`${field('output').hint} ${field('key').hint}`).not.toMatch(/auto-generated|local-key|Defaults to/i);
  });
});
