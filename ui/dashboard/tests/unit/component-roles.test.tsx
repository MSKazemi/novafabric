/**
 * Names and roles that axe reports in the component gallery, on the components themselves.
 */
import { describe, expect, it } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import ChartCard from '@/components/ui/ChartCard';
import DataTable from '@/components/ui/DataTable';

describe('ChartCard', () => {
  it('says that it is loading: a name on an element without a role is not read', () => {
    const { rerender } = render(<ChartCard title="Runs per day" loading>chart</ChartCard>);
    expect(screen.getByRole('status', { name: 'Loading chart' })).toBeInTheDocument();
    rerender(<ChartCard title="Runs per day">chart</ChartCard>);
    expect(screen.queryByRole('status')).toBeNull();
  });
});

describe('DataTable', () => {
  it('keeps its footer in the frame but out of the table, which may hold only rows', () => {
    const { container } = render(
      <DataTable
        columns={[{ key: 'id', header: 'Id' }]}
        rows={[{ id: 'a' }]}
        rowKey={(r) => r.id}
        footer={<button type="button">Load more</button>}
      />,
    );
    const table = screen.getByRole('table');
    expect(within(table).getByRole('columnheader', { name: 'Id' })).toBeInTheDocument();
    expect(table).toHaveAttribute('aria-rowcount', '2');
    const footer = screen.getByRole('button', { name: 'Load more' });
    expect(table).not.toContainElement(footer);
    expect(container.firstElementChild).toHaveClass('border', 'overflow-hidden');
    expect(container.firstElementChild).toContainElement(footer);
  });
});
