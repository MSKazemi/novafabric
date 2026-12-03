/**
 * Evidence bundle downloads use a single-use ticket, never the token in the URL.
 *
 * A browser download cannot send a header, so the Download controls used to put
 * `?token=` into the link, where it stayed in history and server logs. They now
 * mint a ticket over fetch() (Authorization header) and navigate with `?ticket=`.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import EvidenceDetailPanel from '@/components/evidence/EvidenceDetail';
import EvidenceList from '@/components/evidence/EvidenceList';
import { api, setConnection, type EvidenceDetail, type EvidenceSummary } from '@/lib/api';
import { downloadEvidenceBundle, startBrowserDownload } from '@/lib/evidenceDownload';

const TOKEN = 'tok-SECRET-download';
const BASE = 'http://127.0.0.1:4321';
const TICKET = 'tkt_abc-123';

const DETAIL: EvidenceDetail = {
  bundle_id: 'b1',
  run_id: 'r1',
  timestamp: '2026-10-23T00:00:00Z',
  size_bytes: 1024,
  manifest: {},
  dsse_statement: {},
  dsse_envelope: {},
  signing_key_fingerprint: null,
  files: [],
};

const BUNDLES: EvidenceSummary[] = [
  { bundle_id: 'b1', run_id: 'r1', timestamp: '2026-10-23T00:00:00Z', size_bytes: 10, verified: true },
];

let clicked: Array<{ href: string; download: string }> = [];

beforeEach(() => {
  clicked = [];
  setConnection(TOKEN, BASE);
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
    clicked.push({ href: this.href, download: this.download });
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
});

function mintOk(): void {
  vi.spyOn(api, 'mintEvidenceDownloadTicket').mockResolvedValue({
    ticket: TICKET,
    bundle_id: 'b1',
    expires_in: 60,
    download_url: `/api/evidence/b1/download?ticket=${TICKET}`,
  });
}

function expectTicketDownload(): void {
  expect(clicked).toHaveLength(1);
  const url = new URL(clicked[0].href);
  expect(url.origin + url.pathname).toBe(`${BASE}/api/evidence/b1/download`);
  expect(url.searchParams.get('ticket')).toBe(TICKET);
  expect(url.searchParams.has('token')).toBe(false);
  expect(clicked[0].href).not.toContain(TOKEN);
  expect(clicked[0].download).toBe('evidence-b1.zip');
}

describe('mintEvidenceDownloadTicket', () => {
  it('POSTs with the token in the header and not in the URL', async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        calls.push({ url: String(url), init });
        return new Response(JSON.stringify({ ticket: TICKET, bundle_id: 'b1', expires_in: 60, download_url: '' }), {
          status: 200,
        });
      }),
    );
    const minted = await api.mintEvidenceDownloadTicket('b1');
    expect(minted.ticket).toBe(TICKET);
    expect(calls).toHaveLength(1);
    expect(calls[0].url).toBe(`${BASE}/api/evidence/b1/download-ticket`);
    expect(calls[0].init?.method).toBe('POST');
    expect(new Headers(calls[0].init?.headers).get('authorization')).toBe(`Bearer ${TOKEN}`);
  });
});

describe('downloadEvidenceBundle', () => {
  it('navigates with the ticket, never the token', async () => {
    mintOk();
    const start = vi.fn();
    await downloadEvidenceBundle('b1', start);
    expect(api.mintEvidenceDownloadTicket).toHaveBeenCalledWith('b1');
    expect(start).toHaveBeenCalledWith(`${BASE}/api/evidence/b1/download?ticket=${TICKET}`, 'evidence-b1.zip');
  });

  it('downloads nothing when the ticket cannot be minted', async () => {
    vi.spyOn(api, 'mintEvidenceDownloadTicket').mockRejectedValue(new Error('404 Not Found'));
    const start = vi.fn();
    await expect(downloadEvidenceBundle('b1', start)).rejects.toThrow('404');
    expect(start).not.toHaveBeenCalled();
  });
});

describe('EvidenceList Download', () => {
  it('mints a ticket and downloads with it', async () => {
    mintOk();
    render(<EvidenceList bundles={BUNDLES} selectedId={null} onSelect={() => {}} onRefresh={() => {}} />);
    fireEvent.click(screen.getByRole('button', { name: 'Download bundle for run r1' }));
    await waitFor(() => expect(clicked).toHaveLength(1));
    expectTicketDownload();
  });

  it('shows the error and downloads nothing when minting fails', async () => {
    vi.spyOn(api, 'mintEvidenceDownloadTicket').mockRejectedValue(new Error('bundle gone'));
    const onSelect = vi.fn();
    render(<EvidenceList bundles={BUNDLES} selectedId={null} onSelect={onSelect} onRefresh={() => {}} />);
    fireEvent.click(screen.getByRole('button', { name: 'Download bundle for run r1' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Download failed: bundle gone');
    expect(clicked).toHaveLength(0);
    // The click stays in its cell: it does not open the row.
    expect(onSelect).not.toHaveBeenCalled();
  });

  it('tracks the busy state per row', async () => {
    const pending: Array<(v: { ticket: string; bundle_id: string; expires_in: number; download_url: string }) => void> = [];
    vi.spyOn(api, 'mintEvidenceDownloadTicket').mockImplementation(
      (bundleId: string) =>
        new Promise((resolve) => {
          pending.push((v) => resolve({ ...v, bundle_id: bundleId }));
        }),
    );
    const two: EvidenceSummary[] = [
      ...BUNDLES,
      { bundle_id: 'b2', run_id: 'r2', timestamp: '2026-10-23T00:00:00Z', size_bytes: 10, verified: true },
    ];
    render(<EvidenceList bundles={two} selectedId={null} onSelect={() => {}} onRefresh={() => {}} />);
    const first = screen.getByRole('button', { name: 'Download bundle for run r1' });
    const second = screen.getByRole('button', { name: 'Download bundle for run r2' });
    fireEvent.click(first);
    await waitFor(() => expect(first).toBeDisabled());
    // The other row stays usable while the first is minting.
    expect(second).not.toBeDisabled();
    fireEvent.click(second);
    await waitFor(() => expect(second).toBeDisabled());
    pending[0]({ ticket: TICKET, bundle_id: '', expires_in: 60, download_url: '' });
    await waitFor(() => expect(first).not.toBeDisabled());
    expect(second).toBeDisabled();
    pending[1]({ ticket: TICKET, bundle_id: '', expires_in: 60, download_url: '' });
    await waitFor(() => expect(second).not.toBeDisabled());
    expect(clicked).toHaveLength(2);
  });

  it('renders no link that carries the token', () => {
    const { container } = render(
      <EvidenceList bundles={BUNDLES} selectedId={null} onSelect={() => {}} onRefresh={() => {}} />,
    );
    for (const a of Array.from(container.querySelectorAll('a'))) {
      expect(a.getAttribute('href') ?? '').not.toContain(TOKEN);
    }
  });
});

describe('EvidenceDetail Download', () => {
  it('mints a ticket and downloads with it', async () => {
    vi.spyOn(api, 'getEvidenceDetail').mockResolvedValue(DETAIL);
    mintOk();
    render(<EvidenceDetailPanel bundleId="b1" onBack={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: /download/i }));
    await waitFor(() => expect(clicked).toHaveLength(1));
    expectTicketDownload();
  });

  it('shows the error and downloads nothing when minting fails', async () => {
    vi.spyOn(api, 'getEvidenceDetail').mockResolvedValue(DETAIL);
    vi.spyOn(api, 'mintEvidenceDownloadTicket').mockRejectedValue(new Error('session expired — reconnect'));
    render(<EvidenceDetailPanel bundleId="b1" onBack={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: /download/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Download failed: session expired');
    expect(clicked).toHaveLength(0);
  });
});

describe('startBrowserDownload', () => {
  it('refuses a non-http(s) URL and adds no link to the page', () => {
    const before = document.querySelectorAll('a').length;
    expect(() => startBrowserDownload('javascript:alert(1)', 'x.zip')).toThrow(/javascript:/);
    expect(() => startBrowserDownload('data:text/html,hi', 'x.zip')).toThrow(/data:/);
    expect(document.querySelectorAll('a').length).toBe(before);
  });

  it('follows an http(s) URL', () => {
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    startBrowserDownload('http://127.0.0.1:4321/api/evidence/b1/download?ticket=t', 'b1.zip');
    expect(click).toHaveBeenCalledTimes(1);
    click.mockRestore();
  });
});
