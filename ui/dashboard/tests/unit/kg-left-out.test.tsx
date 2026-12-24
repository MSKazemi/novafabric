/** The graph status names the capsules that are missing from the graph, and why. */
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import StatusPanel from '@/components/dashboard/tabs/kg/StatusPanel';

const STATUS = { store: 'kuzu', store_health: 'ok', db_path: '/tmp/kg', edge_count: 3 };

describe('KG StatusPanel', () => {
  it('lists the capsules left out of the graph', () => {
    const left_out = [{ capsule: 'run-7', reason: 'the worker was killed by SIGKILL', since: 't' }];
    render(<StatusPanel status={{ ...STATUS, left_out_count: 140, left_out }} error={null} />);
    expect(screen.getByText('140 capsule(s) left out of this graph:')).toBeTruthy();
    expect(screen.getByText('run-7: the worker was killed by SIGKILL')).toBeTruthy();
  });

  it('says nothing when there are none', () => {
    render(<StatusPanel status={STATUS} error={null} />);
    expect(screen.queryByText(/left out/)).toBeNull();
  });
});
