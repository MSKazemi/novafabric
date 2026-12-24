/**
 * What the pictures and axe of the dashboard audit showed, as far as it can
 * be checked without layout. The layout half is in tests/e2e/dashboard-a11y.spec.ts.
 */
import { describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import DataTable, { type Column } from '@/components/ui/DataTable';
import EvidenceList from '@/components/evidence/EvidenceList';
import { rulerLabel } from '@/components/capsule/TraceWaterfall';
import { SuggestInput } from '@/components/ui/SuggestInput';
import SchemaTab from '@/components/dashboard/tabs/SchemaTab';
import { shortId } from '@/lib/shortId';
import { api } from '@/lib/api';

interface R { id: string }
const rows: R[] = [{ id: 'a' }];
const plain: Column<R>[] = [{ key: 'id', header: 'Id' }];

describe('DataTable on a small screen', () => {
  it('keeps its smallest readable width inside a box that scrolls', () => {
    render(<DataTable columns={plain} rows={rows} rowKey={(r) => r.id} minWidth={880} />);
    const box = screen.getByTestId('table-scroll');
    expect(box).toHaveClass('overflow-x-auto');
    expect(box.firstElementChild).toHaveStyle({ minWidth: '880px' });
    // The header scrolls with the rows.
    expect(within(box).getByRole('columnheader', { name: 'Id' })).toBeInTheDocument();
  });

  it('is a tab stop only when nothing inside it is one', () => {
    const { rerender } = render(<DataTable columns={plain} rows={rows} rowKey={(r) => r.id} minWidth={400} />);
    expect(screen.getByTestId('table-scroll')).toHaveAttribute('tabindex', '0');
    rerender(<DataTable columns={plain} rows={rows} rowKey={(r) => r.id} minWidth={400} onRowClick={() => {}} />);
    expect(screen.getByTestId('table-scroll')).not.toHaveAttribute('tabindex');
  });

  it('gives the actions header the width of the actions, so the other headers keep their place', () => {
    render(
      <DataTable columns={plain} rows={rows} rowKey={(r) => r.id}
        rowActions={() => <button type="button">Open</button>} rowActionsClassName="w-60" />,
    );
    expect(screen.getByText('Actions').parentElement).toHaveClass('w-60', 'shrink-0');
    expect(screen.getByRole('button', { name: 'Open' }).parentElement).toHaveClass('w-60', 'shrink-0');
  });
});

describe('names and texts', () => {
  it('shortId says "…" only when something was cut', () => {
    expect(shortId('perf-large-a', 16)).toBe('perf-large-a');
    expect(shortId('01MAKFP55EBAKEBDS0TJDZHJ6Y', 16)).toBe('01MAKFP55EBAKEBD…');
  });

  it('the evidence list names every column, and a button starts with the text it shows', () => {
    const id = '01MAKFP55EBAKEBDS0TJDZHJ6Y';
    render(
      <EvidenceList bundles={[{ bundle_id: id, run_id: id, timestamp: '', size_bytes: 1, verified: true }]}
        selectedId={null} onSelect={() => {}} onRefresh={() => {}} />,
    );
    for (const header of screen.getAllByRole('columnheader')) expect(header.textContent?.trim()).not.toBe('');
    const button = document.getElementById(`evidence-select-${id}`)!;
    expect(button.getAttribute('aria-label')!.startsWith(button.textContent!)).toBe(true);
    expect(button.getAttribute('aria-label')).toContain(id);
  });

  it('a long trace counts its ruler in seconds', () => {
    expect(rulerLabel(400, 2_000)).toBe('400ms');
    expect(rulerLabel(4_500, 22_500)).toBe('4.5s');
    expect(rulerLabel(48_000, 240_000)).toBe('48s');
  });

  it('a suggestion field is never wider than its column', () => {
    render(<SuggestInput aria-label="Run" value="" onChange={() => {}} suggestions={[]} className="w-56" />);
    expect(screen.getByRole('textbox', { name: 'Run' })).toHaveClass('max-w-full', 'w-56');
  });

  it('the Schema view states one number of event types, the one the server sent', async () => {
    vi.spyOn(api, 'schemaList').mockResolvedValue({
      schema_version: '1.0.0', spec_path: '/spec/events.md', event_types: ['RunStarted'], event_type_count: 34,
      categories: {}, pydantic_models: [], note: '',
    } as unknown as Awaited<ReturnType<typeof api.schemaList>>);
    render(<SchemaTab />);
    expect(await screen.findByText('34')).toBeInTheDocument();
    expect(screen.queryByText(/25 canonical/)).toBeNull();
    // The path is not under its copy button.
    expect(screen.getByText('/spec/events.md').parentElement).not.toHaveClass('relative');
    vi.restoreAllMocks();
  });
});
