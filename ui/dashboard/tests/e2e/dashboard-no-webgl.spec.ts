/**
 * The console's normal pages load no WebGL or Three.js code: those belong to
 * the topology viewer, which is its own page under `/topology/` and keeps its
 * own "3D code only for the 3D view" test (tests/live/topology-render.spec.ts).
 *
 * Two questions, over all 30 views and the views of an open run: does any
 * script of the page carry that code, and does the page ask a canvas for a GPU
 * context? Each detector is shown to fire, so an empty answer means something.
 */
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { expect, test } from '@playwright/test';
import { gotoDashboard, mockApi } from './fixtures/dashboard';
import { DASHBOARD_TAB_IDS } from './fixtures/network';

/** Text that a renderer keeps through minification: Three.js, or any WebGL / WebGPU context. */
const GPU_CODE = /THREE\.|WebGLRenderer|WebGL2?RenderingContext|getContext\(\s*["'`](?:experimental-)?(?:webgl2?|webgpu)/;

/** The views of an open run; the graph-like ones are the likeliest to bring a renderer. */
const RUN_VIEWS = ['inspect', 'trace', 'events', 'integrity', 'lineage'];

const TOPOLOGY_ASSETS = fileURLToPath(new URL('../../../../src/novafabric/serve/static/topology/assets', import.meta.url));

test('the script check finds the renderer in the shipped topology viewer', () => {
  const found = readdirSync(TOPOLOGY_ASSETS)
    .filter((f) => f.endsWith('.js'))
    .filter((f) => GPU_CODE.test(readFileSync(join(TOPOLOGY_ASSETS, f), 'utf8')));
  expect(found, 'the pattern no longer recognises Three.js or WebGL code').not.toEqual([]);
});

test('no view of the console loads WebGL or Three.js code, or asks for a GPU context', async ({ page }) => {
  test.setTimeout(180_000);
  const asked: string[] = [];
  await page.exposeFunction('novaGpuContext', (kind: string) => { asked.push(kind); });
  await page.addInitScript(() => {
    for (const proto of [HTMLCanvasElement.prototype, window.OffscreenCanvas?.prototype]) {
      if (!proto) continue;
      const real = proto.getContext as (this: unknown, kind: string, ...rest: unknown[]) => unknown;
      (proto as unknown as { getContext: unknown }).getContext = function (this: unknown, kind: string, ...rest: unknown[]) {
        if (/webgl|webgpu/i.test(kind)) (window as unknown as { novaGpuContext: (k: string) => void }).novaGpuContext(kind);
        return real.call(this, kind, ...rest);
      };
    }
  });
  const scripts = new Set<string>();
  const topology: string[] = [];
  page.on('request', (request) => {
    const { pathname } = new URL(request.url());
    if (pathname.startsWith('/topology')) topology.push(pathname);
    if (request.resourceType() === 'script' || pathname.endsWith('.js')) scripts.add(request.url());
  });
  await mockApi(page, {
    '/api/runs/run-001': {
      body: {
        run_id: 'run-001', capsule_path: '/capsules/run-001', manifest: { run_id: 'run-001' },
        trace: [], model_calls: [], tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
      },
    },
  });

  const open = async (query: string) => {
    await gotoDashboard(page, query);
    // The view's own chunk is loaded on demand.
    await page.waitForLoadState('networkidle');
  };
  for (const tab of DASHBOARD_TAB_IDS) {
    await open(`tab=${tab}`);
    // An id the app does not know shows Home, and its code would never be loaded.
    if (tab !== 'home') await expect(page.getByRole('heading', { level: 1 }), tab).not.toHaveText('Home');
  }
  for (const view of RUN_VIEWS) await open(`tab=runs&run=run-001&view=${view}`);

  expect(scripts.size, 'fewer scripts than views: the lazy chunks were not seen').toBeGreaterThan(DASHBOARD_TAB_IDS.length);
  const withGpuCode: string[] = [];
  for (const url of scripts) {
    const response = await page.request.get(url);
    expect(response.ok(), url).toBe(true);
    if (GPU_CODE.test(await response.text())) withGpuCode.push(new URL(url).pathname);
  }
  // Scripts written into the page itself are not requests.
  const html = await (await page.request.get('/dashboard/')).text();
  expect(GPU_CODE.test(html), 'GPU code inline in the page').toBe(false);
  expect.soft(withGpuCode, 'scripts with WebGL or Three.js code').toEqual([]);
  expect.soft(topology, 'requests for the topology viewer').toEqual([]);
  expect.soft(asked, 'GPU contexts asked for').toEqual([]);

  // Control: the recorder sees a context that is asked for.
  await page.evaluate(() => { document.createElement('canvas').getContext('webgl'); });
  await expect.poll(() => asked).toEqual(['webgl']);
});
