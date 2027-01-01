/**
 * A Registry page load costs a bounded number of asset requests: the list
 * carries the eval count, and one asset's detail is read when it is selected.
 * The requests are counted at `fetch`, so no api helper can hide one.
 */
import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import RegistryTab from '@/components/dashboard/tabs/RegistryTab';
import { setConnection } from '@/lib/api';
import { settle } from './settle';

const assetId = (i: number) => `id-${String(i).padStart(2, '0')}`;
const assetName = (i: number) => `asset-${String(i).padStart(2, '0')}`;

/** Enough rows to choose among; only the page-size test renders a full page. */
const FEW_ROWS = 10;
let pageSize = FEW_ROWS;
let withSummary = true;
let nameOf = assetName;
let requested: string[] = [];
/** Per-asset detail override; a promise lets a test hold the answer back. */
let detailAnswer: (id: string) => Response | Promise<Response>;

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

function detail(id: string): Response {
  return json({
    id,
    spec_json: JSON.stringify({ description: `description of ${id}` }),
    eval_results: [{ suite_name: `suite of ${id}`, passed: true, score: '0.9', run_at: '2026-12-01' }],
  });
}

/** Requests for the asset list or one asset's detail. */
const listRequests = () => requested.filter((p) => p === '/api/assets');
const detailRequests = () => requested.filter((p) => /^\/api\/assets\/[^/]+$/.test(p));

beforeEach(() => {
  pageSize = FEW_ROWS;
  withSummary = true;
  nameOf = assetName;
  requested = [];
  detailAnswer = detail;
  setConnection('tok', 'http://127.0.0.1:4321');
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      const path = new URL(url).pathname;
      requested.push(path);
      if (path === '/api/assets') {
        return json({
          count: pageSize, total: pageSize, has_more: false, limit: 50, offset: 0,
          assets: Array.from({ length: pageSize }, (_, i) => ({
            id: assetId(i), name: nameOf(i), version: '1', asset_type: 'agent',
            status: 'development', ...(withSummary ? { eval_results_total: 2 } : {}),
          })),
        });
      }
      const one = /^\/api\/assets\/([^/]+)$/.exec(path);
      if (one) return detailAnswer(one[1]);
      return json({ suggestions: [], history: [] });
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

const mount = (refreshTick = 0) => render(<RegistryTab onFlash={() => {}} refreshTick={refreshTick} />);
const pick = (i: number) => screen.getByRole('button', { name: new RegExp(`${assetName(i)}@1`) });

describe('Registry asset names', () => {
  // Names come from specs, so one may be a word every object already answers to.
  it.each(['constructor', 'toString', '__proto__'])('lists an asset named %s', async (name) => {
    pageSize = 1;
    nameOf = () => name;
    mount();
    await settle();
    expect(screen.getByRole('button', { name: new RegExp(`${name}@1`) })).toBeInTheDocument();
  });
});

describe('Registry page requests', () => {
  it.each([1, 50])('reads one list and one detail for a page of %i assets', async (n) => {
    pageSize = n;
    mount();
    await settle();
    expect(screen.getByText(`description of ${assetId(0)}`)).toBeInTheDocument();
    expect(screen.getByText(`suite of ${assetId(0)}`)).toBeInTheDocument();
    expect(screen.getByText(new RegExp(`${n * 2} eval results`))).toBeInTheDocument();
    expect(listRequests()).toHaveLength(1);
    expect(detailRequests()).toEqual([`/api/assets/${assetId(0)}`]);
  });

  it('reads the detail of an asset when it is selected', async () => {
    const user = userEvent.setup();
    mount();
    await settle();
    await user.click(pick(7));
    await settle();
    expect(screen.getByText(`description of ${assetId(7)}`)).toBeInTheDocument();
    expect(detailRequests()).toEqual([`/api/assets/${assetId(0)}`, `/api/assets/${assetId(7)}`]);
  });

  it('reads the selected detail again on refresh, and nothing else', async () => {
    const view = mount();
    await settle();
    view.rerender(<RegistryTab onFlash={() => {}} refreshTick={1} />);
    await settle();
    expect(detailRequests()).toHaveLength(2);
    expect(listRequests()).toHaveLength(2);
  });

  it('says loading, not "no eval suites", until the detail arrives', async () => {
    detailAnswer = () => new Promise<Response>(() => {});
    mount();
    await settle();
    expect(screen.getByText('Loading eval results…')).toBeInTheDocument();
    expect(screen.getByText('Loading spec…')).toBeInTheDocument();
    expect(screen.queryByText(/No eval suites configured/)).toBeNull();
  });

  it('says the detail could not be read when the request fails', async () => {
    detailAnswer = () => json({ detail: 'registry is locked' }, 500);
    mount();
    await settle();
    expect(screen.getByRole('alert')).toHaveTextContent('registry is locked');
    expect(screen.queryByText(/No eval suites configured/)).toBeNull();
  });

  it('ignores a late answer for an asset that is no longer selected', async () => {
    let release: (r: Response) => void = () => {};
    detailAnswer = (id) => (id === assetId(3) ? new Promise<Response>((r) => { release = r; }) : detail(id));
    const user = userEvent.setup();
    mount();
    await settle();
    await user.click(pick(3));
    await user.click(pick(4));
    await settle();
    expect(screen.getByText(`description of ${assetId(4)}`)).toBeInTheDocument();
    await act(async () => { release(detail(assetId(3))); });
    expect(screen.getByText(`description of ${assetId(4)}`)).toBeInTheDocument();
    expect(screen.queryByText(`description of ${assetId(3)}`)).toBeNull();
  });

  it('leaves the eval count out when the list does not carry it', async () => {
    withSummary = false;
    mount();
    await settle();
    expect(screen.queryByText(/eval results?$/)).toBeNull();
    expect(screen.queryByText(/· \d+ eval result/)).toBeNull();
  });
});
