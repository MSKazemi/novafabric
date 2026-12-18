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
