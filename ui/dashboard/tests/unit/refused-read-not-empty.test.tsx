/** A read the server refused is shown as refused: never as an empty list, a count of zero or a pass. */
import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { listHolds, governanceVocabularies } = vi.hoisted(() => ({ listHolds: vi.fn(), governanceVocabularies: vi.fn() }));
vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    listHolds: () => listHolds(),
    listAssets: async () => ({ assets: [] }),
    governanceVocabularies: () => governanceVocabularies(),
  },
}));

import ForensicsTimelinePanel from '@/components/capsule/ForensicsTimelinePanel';
import HoldsTab from '@/components/dashboard/tabs/HoldsTab';
import RiskTab from '@/components/dashboard/tabs/RiskTab';
import SecretScanPanel from '@/components/dashboard/tabs/runs/SecretScanPanel';
import { ServeApiError } from '@/lib/api';
import { readFailureText } from '@/lib/capabilityState';

const refused = new ServeApiError(403, 'scope admin required');

beforeEach(() => {
  listHolds.mockReset().mockRejectedValue(refused);
  governanceVocabularies.mockReset().mockRejectedValue(refused);
  window.history.replaceState(null, '', '/');
});

const scan = (error: string) => render(
  <SecretScanPanel runId="r1" capsulePath="/c/r1" proof={null} loading={false} error={error} onRunRedact={() => {}} />,
);

describe('a refused read', () => {
  it('Holds: no "no active holds" and no count', async () => {
    const { container } = render(<HoldsTab refreshTick={0} />);
    expect(await screen.findByText('Refused: legal holds')).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('scope admin required');
    expect(container).not.toHaveTextContent(/no active/i);
    expect(container).not.toHaveTextContent(/\b0\b/);
  });

  it('Risk: refused, not "No vocabularies loaded."', async () => {
    render(<RiskTab />);
    expect(await screen.findByText('Refused: the vocabularies')).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('scope admin required');
    expect(screen.queryByText('No vocabularies loaded.')).toBeNull();
  });

  it('Runs, forensics: refused, with no timeline', () => {
    render(<ForensicsTimelinePanel data={null} loading={false} error={readFailureText(refused)} />);
    expect(screen.getByRole('alert')).toHaveTextContent('Refused: the timeline');
    expect(screen.queryByText(/No timestamped events/)).toBeNull();
  });

  it('Runs, secret scan: refused even when the reason says "not found"', () => {
    scan(readFailureText(new ServeApiError(403, 'token not found')));
    expect(screen.getByRole('alert')).toHaveTextContent('Refused: the redaction proof');
    expect(screen.queryByText(/No redaction proof found/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Run redact now' })).toBeNull();
  });

  it('Runs, secret scan: a proof that does not exist is the empty state, with the action', () => {
    scan(readFailureText(new ServeApiError(404, 'no proof')));
    expect(screen.getByText('No redaction proof found for this run.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Run redact now' })).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });
});
