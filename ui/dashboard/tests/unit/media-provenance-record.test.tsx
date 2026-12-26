/**
 * The media provenance a run recorded (`nova provenance show` / `output` /
 * `watermark show`), read from the run record the server already returns.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  HONESTY_LINE, NOT_RECHECKED, provenanceCommand,
} from '@/components/evidence/ProvenanceRecordPanel';
import RunRecordsPanel from '@/components/evidence/RunRecordsPanel';
import { ROW_LIMIT, readMediaProvenance } from '@/lib/mediaProvenance';

const mock = vi.hoisted(() => ({ getRunManifest: vi.fn() }));
// The check under the record asks what the server serves; here it serves no check.
vi.mock('@/lib/featureGate', () => ({ useCapabilityState: () => ({ state: 'not-served' }) }));
vi.mock('@/lib/api', () => ({
  api: mock,
  ServeApiError: class ServeApiError extends Error {
    constructor(public status: number, message: string) { super(message); }
  },
}));

const D = (c: string) => `sha256:${c.repeat(64)}`;

const entry = (over: Record<string, unknown> = {}, verified: Record<string, unknown> = {}) => ({
  bound_content_hash: D('a'), direction: 'input', manifest_kind: 'c2pa', manifest_digest: D('b'),
  bound_against: 'blob_bytes',
  verified: {
    active_manifest_ok: true, hard_binding_ok: true, cert_chain_ok: null,
    cert_chain_reason: 'no_offline_cert_chain_verifier', ...verified,
  },
  ...over,
});

const facet = (entries: unknown[], over: Record<string, unknown> = {}) => ({
  schema_version: '0.1.0', entries, media_parts_scanned: 4, manifests_found: entries.length, ...over,
});

const claim = (over: Record<string, unknown> = {}) => ({
  bound_content_hash: D('c'), method: 'declared', present: true, source_of_claim: 'c2pa_manifest', ...over,
});

const run = (facets?: Record<string, unknown>, extra: Record<string, unknown> = {}) => ({
  run_id: 'R1', capsule_path: '~/runs/R1',
  manifest: facets === undefined ? {} : { facets },
  ...extra,
});

function ask(id = 'R1') {
  fireEvent.change(screen.getByLabelText('ID of the run'), { target: { value: id } });
  fireEvent.click(screen.getByRole('button', { name: 'Read record' }));
}

function read(id = 'R1') {
  render(<RunRecordsPanel />);
  ask(id);
}

beforeEach(() => { mock.getRunManifest.mockReset(); });

describe('readMediaProvenance', () => {
  it('reads a run without either block as two absent blocks', () => {
    expect(readMediaProvenance(run())).toEqual({
      kind: 'read', manifests: { kind: 'absent' }, watermarks: { kind: 'absent' },
    });
  });

  it('reads nothing from a run whose capsule is not on disk', () => {
    const view = readMediaProvenance(run({ media_provenance: facet([entry()]) }, { capsule_available: false }));
    expect(view).toEqual({ kind: 'unavailable' });
  });

  it('keeps the three answers of a hash binding apart', () => {
    const view = readMediaProvenance(run({
      media_provenance: facet([
        entry(),
        entry({}, { hard_binding_ok: false }),
        entry({}, { hard_binding_ok: null }),
        entry({}, { active_manifest_ok: false, hard_binding_ok: true }),
      ]),
    }));
    if (view.kind !== 'read' || view.manifests.kind !== 'ok') throw new Error('not read');
    expect(view.manifests.rows.map((m) => m.bindingOk)).toEqual([true, false, null, true]);
    // A manifest that did not resolve failed, whatever its hash comparison says.
    expect(view.manifests.counts).toEqual({ total: 4, matched: 1, failed: 2, undeclared: 1 });
  });

  it('keeps "no watermark claim" apart from "claimed absent"', () => {
    const view = readMediaProvenance(run({
      watermark_presence: { schema_version: '0.1.0', media_parts_scanned: 3, entries: [
        claim(), claim({ present: false }), claim({ present: null }), claim({ present: undefined }),
      ] },
    }));
    if (view.kind !== 'read' || view.watermarks.kind !== 'ok') throw new Error('not read');
    expect(view.watermarks.rows.map((c) => c.present)).toEqual([true, false, null, null]);
    expect(view.watermarks.partsScanned).toBe(3);
  });

  it('names an entry that does not fit the record shape by its position only', () => {
    const view = readMediaProvenance(run({
      media_provenance: facet([entry(), { bound_content_hash: 'SECRET-TEXT', direction: 'sideways' }, 'x']),
    }));
    if (view.kind !== 'read' || view.manifests.kind !== 'ok') throw new Error('not read');
    expect(view.manifests.rows).toHaveLength(1);
    expect(view.manifests.total).toBe(3);
    expect(view.manifests.defects).toEqual([
      'Entry 2 does not fit the record shape and is not shown.',
      'Entry 3 does not fit the record shape and is not shown.',
    ]);
    expect(JSON.stringify(view)).not.toContain('SECRET-TEXT');
  });

  it.each([['a string', 'x'], ['a list', []], ['entries that are not a list', { entries: 'x' }]])(
    'reads a block that is %s as malformed',
    (_name, block) => {
      const view = readMediaProvenance(run({ media_provenance: block, watermark_presence: block }));
      expect(view).toEqual({ kind: 'read', manifests: { kind: 'malformed' }, watermarks: { kind: 'malformed' } });
    },
  );

  it('counts every entry and keeps only the first rows', () => {
    const many = Array.from({ length: ROW_LIMIT + 5 }, (_, i) => entry(
      { direction: i % 2 ? 'output' : 'input' }, { hard_binding_ok: i === ROW_LIMIT + 4 ? false : true },
    ));
    const view = readMediaProvenance(run({ media_provenance: facet(many) }));
    if (view.kind !== 'read' || view.manifests.kind !== 'ok') throw new Error('not read');
    expect(view.manifests.rows).toHaveLength(ROW_LIMIT);
    expect(view.manifests.total).toBe(ROW_LIMIT + 5);
    // The failed entry is past the last row and is still counted.
    expect(view.manifests.counts.failed).toBe(1);
    expect(view.manifests.outputTotal).toBe(Math.floor((ROW_LIMIT + 5) / 2));
  });

  it('cuts a very long text from the record', () => {
    const view = readMediaProvenance(run({
      media_provenance: facet([entry({ signer: { subject: 'S'.repeat(5000) } })]),
    }));
    if (view.kind !== 'read' || view.manifests.kind !== 'ok') throw new Error('not read');
    expect(view.manifests.rows[0].signer).toHaveLength(201);
  });
});

describe('provenanceCommand', () => {
  it('names the capsule the server showed, and a gap when it showed none', () => {
    expect(provenanceCommand('show', '~/runs/R1')).toBe('nova provenance show --capsule ~/runs/R1');
    expect(provenanceCommand('watermark show', 'my run')).toBe("nova provenance watermark show --capsule 'my run'");
    expect(provenanceCommand('verify', null)).toBe('nova provenance verify --capsule <capsule_dir>');
  });
});

describe('RunRecordsPanel: media provenance', () => {
  it('asks for a run id and reads nothing until told to', () => {
    render(<RunRecordsPanel />);
    expect(screen.getByRole('button', { name: 'Read record' })).toBeDisabled();
    expect(mock.getRunManifest).not.toHaveBeenCalled();
  });

  it('reads the record when Enter is pressed in the field', async () => {
    mock.getRunManifest.mockResolvedValue(run());
    render(<RunRecordsPanel />);
    const field = screen.getByLabelText('ID of the run');
    fireEvent.change(field, { target: { value: ' R1 ' } });
    fireEvent.submit(field.closest('form')!);
    await waitFor(() => expect(mock.getRunManifest).toHaveBeenCalledWith('R1'));
    expect(mock.getRunManifest).toHaveBeenCalledTimes(1);
  });

  it('says a run recorded no media provenance and how to look for manifests', async () => {
    mock.getRunManifest.mockResolvedValue(run());
    read();
    expect(await screen.findByText('This run recorded no media provenance.')).toBeInTheDocument();
    expect(screen.getByTestId('provenance-command-bind')).toHaveTextContent('nova provenance bind --capsule ~/runs/R1');
    expect(screen.queryByTestId('provenance-verdict')).not.toBeInTheDocument();
  });

  it('shows a refused read as an error, never as no record', async () => {
    mock.getRunManifest.mockRejectedValue(new Error('404 run not found'));
    read();
    expect(await screen.findByRole('alert')).toHaveTextContent('404 run not found');
    expect(screen.queryByText(/recorded no media provenance/)).not.toBeInTheDocument();
  });

  it('shows a run whose capsule is not on disk as unreadable', async () => {
    mock.getRunManifest.mockResolvedValue(run(undefined, { capsule_available: false }));
    read();
    expect(await screen.findByRole('alert')).toHaveTextContent(/capsule of this run is not on disk/);
    expect(screen.queryByText(/recorded no media provenance/)).not.toBeInTheDocument();
  });

  it('shows what the server found wrong with the seal above the record', async () => {
    mock.getRunManifest.mockResolvedValue(run(
      { media_provenance: facet([entry()]) },
      { findings: [{ code: 'seal_invalid', message: 'The seal of this run does not verify.' }] },
    ));
    read();
    expect(await screen.findByRole('alert')).toHaveTextContent('The seal of this run does not verify.');
    expect(screen.getByTestId('provenance-verdict')).toBeInTheDocument();
  });

  it('puts each stored check in words, so no state is a colour alone', async () => {
    mock.getRunManifest.mockResolvedValue(run({
      media_provenance: facet([
        entry({ signer: { subject: 'CN=Example Camera' } }),
        entry({ bound_content_hash: D('d'), bound_against: 'recorded_hash' }, { hard_binding_ok: false }),
        entry({ bound_content_hash: D('e'), manifest_bytes_captured: true }, { hard_binding_ok: null }),
        entry({ bound_content_hash: D('f') }, { active_manifest_ok: false, hard_binding_ok: null }),
      ]),
    }));
    read();
    const table = await screen.findByRole('table', { name: 'Manifests bound to content' });
    const rows = within(table).getAllByRole('row').slice(1);
    expect(rows).toHaveLength(4);
    expect(rows[0]).toHaveTextContent('Active manifest resolved');
    expect(rows[0]).toHaveTextContent('Hash binding matched');
    expect(rows[0]).toHaveTextContent('Certificate chain not checked: no offline verifier');
    expect(rows[0]).toHaveTextContent('Signer: CN=Example Camera');
    expect(rows[0]).toHaveTextContent('Compared with the stored bytes; manifest digest only');
    expect(rows[1]).toHaveTextContent('Hash binding did not match');
    expect(rows[1]).toHaveTextContent('Compared with the recorded hash, not the bytes');
    expect(rows[1]).toHaveTextContent('Signer: none recorded');
    expect(rows[2]).toHaveTextContent('No hash binding declared');
    expect(rows[2]).not.toHaveTextContent('Hash binding matched');
    expect(rows[2]).toHaveTextContent('manifest bytes kept');
    expect(rows[3]).toHaveTextContent('Active manifest did not resolve');
  });

  it('never shows a certificate chain as checked', async () => {
    mock.getRunManifest.mockResolvedValue(run({
      media_provenance: facet([entry({}, { cert_chain_ok: true, cert_chain_reason: null })]),
    }));
    read();
    const table = await screen.findByRole('table', { name: 'Manifests bound to content' });
    expect(table).toHaveTextContent('Certificate chain recorded as valid');
    expect(screen.getByTestId('provenance-verdict')).toHaveTextContent('The binding matched when recorded');
  });

  it.each([
    ['one failed', [{}, { hard_binding_ok: false }, {}], '1 of 3 bindings failed when recorded'],
    ['all matched', [{}, {}], 'All 2 bindings matched when recorded'],
    ['some declare none', [{}, { hard_binding_ok: null }], '1 of 2 bindings matched when recorded; 1 without a declared hash binding'],
    ['no entry', [], 'No manifest was bound to the media of this run.'],
  ])('says first what the record holds: %s', async (_name, verdicts, words) => {
    mock.getRunManifest.mockResolvedValue(run({
      media_provenance: facet((verdicts as Array<Record<string, unknown>>).map((v) => entry({}, v))),
    }));
    read();
    expect(await screen.findByTestId('provenance-verdict')).toHaveTextContent(words);
  });

  it('says the results are stored and repeats the sentence the command prints', async () => {
    mock.getRunManifest.mockResolvedValue(run({ media_provenance: facet([entry()]) }));
    read();
    const region = await screen.findByRole('region', { name: 'Media provenance of run R1' });
    expect(region).toHaveTextContent(NOT_RECHECKED);
    expect(region).toHaveTextContent(HONESTY_LINE);
    expect(region).toHaveTextContent('4 media parts scanned, 1 manifest found. Record version 0.1.0.');
    expect(screen.getByTestId('provenance-command-show')).toHaveTextContent('nova provenance show --capsule ~/runs/R1');
    expect(screen.getByTestId('provenance-command-output')).toHaveTextContent('nova provenance output --capsule ~/runs/R1');
    expect(screen.getByTestId('provenance-command-watermark')).toHaveTextContent('nova provenance watermark show --capsule ~/runs/R1');
    expect(screen.getByTestId('provenance-command-verify')).toHaveTextContent('nova provenance verify --capsule ~/runs/R1');
  });

  it('lists only the outputs of the run as output receipts', async () => {
    mock.getRunManifest.mockResolvedValue(run({
      media_provenance: facet([
        entry(),
        entry({
          direction: 'output', bound_content_hash: D('9'), producing_model: 'img-gen-v3',
          producing_run_id: 'R1', art50_marking_claimed: true, nf094_receipt_digest: D('7'),
        }),
        entry({ direction: 'output', bound_content_hash: D('8'), art50_marking_claimed: false }),
        entry({ direction: 'output', bound_content_hash: D('6') }),
      ]),
    }));
    read();
    const table = await screen.findByRole('table', { name: 'Output receipts' });
    const rows = within(table).getAllByRole('row').slice(1);
    expect(rows).toHaveLength(3);
    expect(rows[0]).toHaveTextContent('Model: img-gen-v3');
    expect(rows[0]).toHaveTextContent('Run: R1');
    expect(rows[0]).toHaveTextContent('Marking claimed: yes');
    expect(rows[0]).toHaveTextContent(`Receipt: ${D('7').slice(0, 19)}…`);
    expect(rows[1]).toHaveTextContent('Marking claimed: no');
    expect(rows[2]).toHaveTextContent('Marking claimed: unknown');
    expect(rows[2]).toHaveTextContent('Model: none recorded');
    expect(rows[2]).toHaveTextContent('Receipt: none recorded');
    expect(screen.getByRole('heading', { name: 'Output receipts (3)' })).toBeInTheDocument();
  });

  it('shows a watermark claim as a claim and "nothing claimed" as that', async () => {
    mock.getRunManifest.mockResolvedValue(run({
      watermark_presence: { schema_version: '0.1.0', media_parts_scanned: 3, entries: [
        claim(), claim({ present: false, method: 'third_party_claim' }), claim({ present: null }),
      ] },
    }));
    read();
    const table = await screen.findByRole('table', { name: 'Watermark claims' });
    const rows = within(table).getAllByRole('row').slice(1);
    expect(rows[0]).toHaveTextContent('Claimed present');
    expect(rows[0]).toHaveTextContent('Source: c2pa_manifest');
    expect(rows[1]).toHaveTextContent('Claimed absent');
    expect(rows[1]).toHaveTextContent('Method: third_party_claim');
    expect(rows[2]).toHaveTextContent('Nothing claimed');
    expect(screen.getByText(/Nothing claimed is not a claim of absence/)).toBeInTheDocument();
    // The other block is absent: said so, and not as a failed check.
    expect(screen.getByText('No manifest record in this run.')).toBeInTheDocument();
    expect(screen.queryByTestId('provenance-verdict')).not.toBeInTheDocument();
  });

  it('says which media files were not read when the record was made', async () => {
    mock.getRunManifest.mockResolvedValue(run({
      media_provenance: facet([entry()], { blob_refs_refused: ['../out.png (leaves the capsule)'] }),
    }));
    read();
    const note = (await screen.findByText(/not read when the record was made/)).parentElement!;
    expect(note).toHaveTextContent('1 media file not read when the record was made.');
    expect(note).toHaveTextContent('../out.png (leaves the capsule)');
  });

  it('says a malformed block is malformed and shows nothing from it', async () => {
    mock.getRunManifest.mockResolvedValue(run({ media_provenance: 'x', watermark_presence: { entries: [claim()] } }));
    read();
    expect(await screen.findByRole('alert')).toHaveTextContent('The media provenance block of this run is malformed');
    expect(screen.getByRole('table', { name: 'Watermark claims' })).toBeInTheDocument();
  });

  it('says how many rows are shown of a long record', async () => {
    const many = Array.from({ length: ROW_LIMIT + 3 }, () => entry());
    mock.getRunManifest.mockResolvedValue(run({ media_provenance: facet(many) }));
    read();
    const table = await screen.findByRole('table', { name: 'Manifests bound to content' });
    expect(within(table).getAllByRole('row')).toHaveLength(ROW_LIMIT + 1);
    expect(screen.getByTestId('records-part')).toHaveTextContent(`Showing the first ${ROW_LIMIT} of ${ROW_LIMIT + 3}. The command below prints all of them.`);
    expect(screen.getByTestId('provenance-verdict')).toHaveTextContent(`All ${ROW_LIMIT + 3} bindings matched when recorded`);
  });

  it('takes the record off the page when the run id changes', async () => {
    mock.getRunManifest.mockResolvedValue(run({ media_provenance: facet([entry()]) }));
    read();
    await screen.findByTestId('provenance-verdict');
    fireEvent.change(screen.getByLabelText('ID of the run'), { target: { value: 'R2' } });
    expect(screen.queryByTestId('provenance-verdict')).not.toBeInTheDocument();
  });

  it('does not show a late answer under another run id', async () => {
    let answer: (v: unknown) => void = () => {};
    mock.getRunManifest.mockImplementationOnce(() => new Promise((resolve) => { answer = resolve; }));
    mock.getRunManifest.mockResolvedValueOnce(run());
    read('R1');
    ask('R2');
    expect(await screen.findByText('This run recorded no media provenance.')).toBeInTheDocument();
    answer(run({ media_provenance: facet([entry()]) }));
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByTestId('provenance-verdict')).not.toBeInTheDocument();
    expect(screen.getByText('This run recorded no media provenance.')).toBeInTheDocument();
  });
});
