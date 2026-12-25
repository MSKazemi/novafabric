import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import DataTable from '@/components/ui/DataTable';

describe('DataTable actions header', () => {
  // The visually hidden label is absolutely positioned. Without a positioned cell it
  // escapes the table's clipping and widens the whole page on a narrow screen.
  it('contains its visually hidden label in a positioned cell', () => {
    render(
      <DataTable
        columns={[{ key: 'name', header: 'Name', render: (r: { name: string }) => r.name }]}
        rows={[{ name: 'a' }]}
        rowKey={(r) => r.name}
        rowActions={() => null}
      />,
    );
    const label = screen.getByText('Actions');
    expect(label).toHaveClass('sr-only');
    expect(label.parentElement).toHaveClass('relative');
  });
});

// A table with more rows than it shows scrolls up and down. With no clickable row nothing
// inside it takes focus, so the box that scrolls must (WCAG 2.1.1).
describe('DataTable keyboard scrolling', () => {
  const rows = Array.from({ length: 40 }, (_, i) => ({ name: `r${i}` }));
  const columns = [{ key: 'name', header: 'Name' }];
  const body = (count: number, onRowClick?: () => void) =>
    render(
      <DataTable columns={columns} rows={rows.slice(0, count)} rowKey={(r) => r.name} onRowClick={onRowClick} />,
    ).container.querySelector('[role="rowgroup"]');

  it('puts the box that scrolls in the tab order when nothing in it takes focus', () => {
    expect(body(40)).toHaveAttribute('tabindex', '0');
  });

  it('leaves it out when the rows fit, or when a row already takes focus', () => {
    expect(body(3)).toHaveAttribute('tabindex', '-1');
    expect(body(40, () => {})).toHaveAttribute('tabindex', '-1');
  });
});
