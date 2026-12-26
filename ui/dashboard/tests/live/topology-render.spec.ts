/**
 * The topology viewer against a REAL `nova serve`: what it draws with WebGL, what
 * it shows without, and what it says on a server started without `--topology`.
 *
 * packages/nova-dashboard/test/topology covers the same branches in jsdom, where
 * nothing is drawn; only a browser shows whether the graph reaches the screen.
 */
import { spawnSync } from 'node:child_process';
import { appendFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { test, expect, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { pythonBin, seedConnection, skipReason, startServer, type LiveServer } from './serve-fixture';

const reason = skipReason();
if (reason !== null && process.env.NOVA_E2E_REQUIRED === '1') {
  throw new Error(`live nova serve smoke is required here but cannot run: ${reason}`);
}

// Headless Chromium has no GPU: SwiftShader gives it a WebGL context.
test.use({ launchOptions: { args: ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader'] } });

const BACKGROUND = [248, 250, 252]; // the graph container, #f8fafc

interface Drawing {
  coloured: number;
  /** Share of the graph area that is not background: a few nodes leave it mostly empty. */
  filled: number;
  dark: number;
  /** Centre of the largest saturated blob (a node), in the element's CSS pixels. */
  node: { x: number; y: number } | null;
  /** Every saturated blob (a node), left to right: centre in CSS pixels, share of the area, label ink. */
  blobs: Array<{ x: number; y: number; share: number; labelInk: number }>;
}

/** Read what is on screen in the graph container from a screenshot of it. */
async function drawing(page: Page): Promise<Drawing> {
  const graph = page.getByLabel('Agent topology graph');
  const png = (await graph.screenshot()).toString('base64');
  const box = (await graph.boundingBox())!;
  return page.evaluate(
    async ({ png, width, height, bg }) => {
      const image = new Image();
      image.src = `data:image/png;base64,${png}`;
      await image.decode();
      const canvas = document.createElement('canvas');
      canvas.width = image.width;
      canvas.height = image.height;
      const ctx = canvas.getContext('2d', { willReadFrequently: true })!;
      ctx.drawImage(image, 0, 0);
      const { data } = ctx.getImageData(0, 0, image.width, image.height);
      const W = image.width;
      const H = image.height;
      // The zoom buttons sit bottom-right over the graph; they are not part of it.
      const isControl = (x: number, y: number) => x > W - 60 && y > H - 130;
      const node = new Uint8Array(W * H);
      let coloured = 0;
      let dark = 0;
      for (let y = 0; y < H; y++) {
        for (let x = 0; x < W; x++) {
          if (isControl(x, y)) continue;
          const i = (y * W + x) * 4;
          const [r, g, b] = [data[i], data[i + 1], data[i + 2]];
          if (Math.abs(r - bg[0]) + Math.abs(g - bg[1]) + Math.abs(b - bg[2]) > 24) coloured++;
          if (r < 90 && g < 90 && b < 90) dark++;
          if (Math.max(r, g, b) - Math.min(r, g, b) > 80) node[y * W + x] = 1;
        }
      }
      let best: { size: number; x: number; y: number } | null = null;
      const found: Array<{ size: number; x: number; y: number }> = [];
      for (let start = 0; start < node.length; start++) {
        if (node[start] !== 1) continue;
        const stack = [start];
        node[start] = 2;
        let size = 0;
        let sx = 0;
        let sy = 0;
        while (stack.length) {
          const p = stack.pop()!;
          const x = p % W;
          const y = (p - x) / W;
          size++;
          sx += x;
          sy += y;
          for (const q of [p - 1, p + 1, p - W, p + W]) {
            if (q >= 0 && q < node.length && node[q] === 1) {
              node[q] = 2;
              stack.push(q);
            }
          }
        }
        if (size > 20) found.push({ size, x: sx / size, y: sy / size });
        if (!best || size > best.size) best = { size, x: sx / size, y: sy / size };
      }
      // Label ink: dark pixels in a band to the right of a node, where its label is drawn.
      const inkBeside = (b: { size: number; x: number; y: number }) => {
        const r = Math.sqrt(b.size / Math.PI);
        let ink = 0;
        for (let y = Math.max(0, Math.round(b.y - 12)); y < Math.min(H, Math.round(b.y + 12)); y++) {
          for (let x = Math.round(b.x + r); x < Math.min(W, Math.round(b.x + r + 140)); x++) {
            if (isControl(x, y)) continue;
            const i = (y * W + x) * 4;
            if (data[i] < 90 && data[i + 1] < 90 && data[i + 2] < 90) ink++;
          }
        }
        return ink;
      };
      return {
        coloured,
        filled: coloured / (W * H),
        dark,
        node: best && best.size > 20 ? { x: (best.x * width) / W, y: (best.y * height) / H } : null,
        blobs: found
          .sort((a, b) => a.x - b.x)
          .map((b) => ({
            x: (b.x * width) / W,
            y: (b.y * height) / H,
            share: b.size / (W * H),
            labelInk: inkBeside(b),
          })),
      };
    },
    { png, width: box.width, height: box.height, bg: BACKGROUND },
  );
}

/** Capture one more run into the server's store, with a recorded call to `model`. */
function addRun(server: LiveServer, model: string): void {
  const root = server.env.NOVAFABRIC_CAPSULE_DIR!;
  const before = new Set(readdirSync(root));
  const args = ['-m', 'novafabric.cli.main', 'capture', '--', 'python3', join(server.home, 'job.py')];
  const done = spawnSync(pythonBin(), args, { env: server.env, encoding: 'utf8', timeout: 60_000 });
  expect(done.status, done.stderr).toBe(0);
  const [made] = readdirSync(root).filter((name) => !before.has(name));
  const call = { model_call_id: 'added', 'gen_ai.system': 'live-e2e', 'gen_ai.request.model': model, status: 'success' };
  appendFileSync(join(root, made, 'model-calls.jsonl'), `${JSON.stringify(call)}\n`);
}

async function withoutWebGL(page: Page): Promise<void> {
  await page.addInitScript(() => {
    for (const proto of [HTMLCanvasElement.prototype, globalThis.OffscreenCanvas?.prototype]) {
      if (!proto) continue;
      const real = proto.getContext as (this: unknown, type: string, ...rest: unknown[]) => unknown;
      (proto as unknown as { getContext: unknown }).getContext = function (this: unknown, type: string, ...rest: unknown[]) {
        return /webgl/i.test(type) ? null : real.call(this, type, ...rest);
      };
    }
  });
}

test.describe('topology viewer in a real browser', () => {
  test.skip(reason !== null, reason ?? '');

  let withTopology: LiveServer | undefined;
  let without: LiveServer | undefined;
  let twoClusters: LiveServer | undefined;

  test.beforeAll(async ({}, testInfo) => {
    const log = (name: string) => join(testInfo.project.outputDir, `nova-serve-${name}.log`);
    withTopology = await startServer(3, { serveArgs: ['--topology'], logFile: log('topology') });
    without = await startServer(0, { logFile: log('no-topology') });
    const seeded = await fetch(`${withTopology.base}/api/topology/seed`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${withTopology.token}` },
    });
    expect(seeded.ok).toBe(true);
    // Four runs that call two different models: two components of three nodes, which the
    // server's clustering returns as two clusters (the three-run server above has one).
    twoClusters = await startServer(4, {
      serveArgs: ['--topology'],
      logFile: log('two-clusters'),
      modelCalls: ['model-a', 'model-a', 'model-b', 'model-b'],
    });
    const seededTwo = await fetch(`${twoClusters.base}/api/topology/seed`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${twoClusters.token}` },
    });
    expect(seededTwo.ok).toBe(true);
    const list = await fetch(`${twoClusters.base}/topology/cluster-list`, {
      headers: { Authorization: `Bearer ${twoClusters.token}` },
    });
    const rows = (await list.json()) as Array<{ cluster_id: number; agent_count: number }>;
    expect(rows.map((r) => r.agent_count).sort(), 'the fixture must make exactly two clusters of three').toEqual([3, 3]);
  });
  test.afterAll(async () => {
    await withTopology?.stop();
    await without?.stop();
    await twoClusters?.stop();
  });

  const open = async (page: Page, server: LiveServer) => {
    await seedConnection(page, server);
    await page.goto(`${server.base}/topology/`);
  };

  test('with WebGL the cluster and call graphs draw nodes and labels, and a click expands', async ({ page }) => {
    const errors: string[] = [];
    const sent: string[] = [];
    let binaryFrames = 0;
    page.on('pageerror', (e) => errors.push(e.message));
    page.on('websocket', (ws) => {
      ws.on('framesent', (f) => sent.push(String(f.payload)));
      ws.on('framereceived', (f) => {
        if (typeof f.payload !== 'string') binaryFrames += 1;
      });
    });
    await open(page, withTopology!);
    await expect(page.getByRole('button', { name: 'Cluster' })).toHaveAttribute('aria-pressed', 'true');
    await expect(page.getByRole('status')).toHaveCount(0);

    await expect.poll(async () => (await drawing(page)).node !== null, { timeout: 30_000 }).toBe(true);
    await page.getByTitle('Fit to screen').click();
    await page.waitForTimeout(1000); // the fit animation and the force layout settling
    const cluster = await drawing(page);
    expect(cluster.coloured, 'pixels drawn in the cluster view').toBeGreaterThan(200);
    // Three runs make one small cluster: a node that covers the graph is a sizing fault.
    expect(cluster.filled, 'share of the cluster view covered').toBeLessThan(0.25);
    // Labels are dark text; hovering a node forces its label whatever its size.
    const box = (await page.getByLabel('Agent topology graph').boundingBox())!;
    await page.mouse.move(box.x + cluster.node!.x, box.y + cluster.node!.y);
    await expect.poll(async () => (await drawing(page)).dark, { message: 'label pixels' }).toBeGreaterThan(15);

    const before = binaryFrames;
    await page.mouse.click(box.x + cluster.node!.x, box.y + cluster.node!.y);
    await expect.poll(() => sent.some((m) => m.includes('"subgraph_expand"'))).toBe(true);
    // The server answers with a nodes frame and an edges frame.
    await expect.poll(() => binaryFrames - before).toBeGreaterThanOrEqual(2);

    await page.getByRole('button', { name: 'Call-graph' }).click();
    await page.waitForTimeout(1000);
    const calls = await drawing(page);
    expect(calls.coloured, 'pixels drawn in the call-graph view').toBeGreaterThan(200);
    expect(calls.filled, 'share of the call-graph view covered').toBeLessThan(0.25);
    expect(calls.node).not.toBeNull();
    expect(errors).toEqual([]);
  });

  test('two clusters are drawn apart, each small and labelled, and each one expands on a click', async ({ page }) => {
    const errors: string[] = [];
    const expanded: number[] = [];
    let binaryFrames = 0;
    page.on('pageerror', (e) => errors.push(e.message));
    page.on('websocket', (ws) => {
      ws.on('framesent', (f) => {
        const m = String(f.payload);
        if (m.includes('"subgraph_expand"')) expanded.push((JSON.parse(m) as { cluster_id: number }).cluster_id);
      });
      ws.on('framereceived', (f) => {
        if (typeof f.payload !== 'string') binaryFrames += 1;
      });
    });
    await open(page, twoClusters!);
    await expect(page.getByRole('button', { name: 'Cluster' })).toHaveAttribute('aria-pressed', 'true');

    await expect.poll(async () => (await drawing(page)).blobs.length, { timeout: 30_000 }).toBe(2);
    await page.getByTitle('Fit to screen').click();
    await page.waitForTimeout(1000); // the fit animation and the force layout settling
    const view = await drawing(page);
    expect(view.blobs, 'two nodes, one per cluster').toHaveLength(2);
    for (const blob of view.blobs) {
      expect(blob.share, 'share of the canvas one node covers').toBeLessThan(0.25);
      expect(blob.labelInk, 'label pixels beside the node').toBeGreaterThan(15);
    }
    // Apart, not drawn on top of one another.
    const [a, b] = view.blobs;
    expect(Math.hypot(a.x - b.x, a.y - b.y), 'distance between the two nodes').toBeGreaterThan(40);
    expect(view.filled, 'share of the view covered').toBeLessThan(0.25);

    // A click on each node expands that cluster: two requests, for two different clusters.
    const box = (await page.getByLabel('Agent topology graph').boundingBox())!;
    await page.mouse.click(box.x + a.x, box.y + a.y);
    await expect.poll(() => expanded.length).toBe(1);
    await expect.poll(() => binaryFrames).toBeGreaterThanOrEqual(2); // the answer: a nodes frame and an edges frame
    // Expanding moves the camera and the layout, so the second cluster is clicked on a fresh
    // page, where the layout is the server's again: its node is the other one of the two.
    await page.reload();
    await expect.poll(async () => (await drawing(page)).blobs.length, { timeout: 30_000 }).toBe(2);
    await page.getByTitle('Fit to screen').click();
    await page.waitForTimeout(1000);
    const again = (await drawing(page)).blobs;
    expect(again).toHaveLength(2);
    await page.mouse.click(box.x + again[1].x, box.y + again[1].y);
    await expect.poll(() => expanded.length).toBe(2);
    expect(new Set(expanded).size, 'two different clusters were expanded').toBe(2);

    await page.getByRole('button', { name: 'Call-graph' }).click();
    await page.waitForTimeout(1000);
    const calls = await drawing(page);
    expect(calls.blobs.length, 'nodes in the call-graph view').toBeGreaterThanOrEqual(2);
    for (const blob of calls.blobs) expect(blob.share).toBeLessThan(0.25);
    expect(errors).toEqual([]);
  });

  // No rule is switched off: a finding here is one to fix.
  for (const [width, name] of [[1440, 'Cluster'], [390, 'Cluster'], [390, 'Table']] as const) {
    test(`axe finds nothing in the ${name} view at ${width}px, and its view buttons are inside the page`, async ({ page }) => {
      await page.setViewportSize({ width, height: 844 });
      await open(page, twoClusters!);
      const button = page.getByRole('button', { name, exact: true });
      await button.click();
      await expect(button).toHaveAttribute('aria-pressed', 'true');
      await expect(name === 'Table' ? page.getByRole('table') : page.getByLabel('Agent topology graph')).toBeVisible();
      // Asked for here: a layer that covers the page, as the graph does, looks like an open
      // dialog to axe, and its rules for one h1 and one main landmark then always pass.
      await expect(page.getByRole('heading', { level: 1 })).toHaveCount(1);
      await expect(page.getByRole('main')).toHaveCount(1);
      const { violations } = await new AxeBuilder({ page }).analyze();
      expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`)).toEqual([]);
      for (const view of ['Cluster', 'Call-graph', 'Table']) {
        await expect(page.getByRole('button', { name: view, exact: true })).toBeInViewport({ ratio: 1 });
      }
    });
  }

  test('the 3D code is fetched when the 3D view opens, not with the page', async ({ page }) => {
    const errors: string[] = [];
    const withThree: string[] = [];
    const reads: Array<Promise<void>> = [];
    page.on('pageerror', (e) => errors.push(e.message));
    page.on('response', (r) => {
      if (!/\/topology\/assets\/[^/]+\.js$/.test(r.url())) return;
      reads.push(r.text().then((body) => { if (body.includes('THREE.WebGLRenderer')) withThree.push(r.url()); }));
    });
    await open(page, twoClusters!);
    for (const view of ['Call-graph', 'Treemap', 'Table', 'Cluster']) {
      await page.getByRole('button', { name: view, exact: true }).click();
    }
    await page.waitForLoadState('load');
    await expect.poll(() => reads.length, 'scripts of the first load').toBeGreaterThan(0);
    await Promise.all(reads);
    expect(withThree, 'scripts with Three.js before the 3D view is opened').toEqual([]);

    await page.getByRole('button', { name: '3D (experimental)' }).click();
    await expect(page.getByRole('region', { name: '3D view' })).toContainText('TV-5 3D View');
    await expect(page.getByRole('region', { name: '3D view' }).locator('canvas')).toBeVisible();
    await Promise.all(reads);
    expect(withThree).toHaveLength(1);
    expect(errors).toEqual([]);
  });

  test('when the 3D code cannot be fetched the view says so, and Retry works from the keyboard', async ({ page }) => {
    await open(page, twoClusters!);
    await expect(page.getByLabel('Agent topology graph')).toBeVisible();
    await page.route('**/topology/assets/*.js', (route) => route.abort());
    await page.getByRole('button', { name: '3D (experimental)' }).press('Enter');
    const view = page.getByRole('region', { name: '3D view' });
    await expect(view.getByRole('alert')).toContainText('The 3D view could not be loaded');
    const { violations } = await new AxeBuilder({ page }).analyze();
    expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`)).toEqual([]);

    await page.unroute('**/topology/assets/*.js');
    await page.keyboard.press('Tab');
    await expect(view.getByRole('button', { name: 'Retry' })).toBeFocused();
    await page.keyboard.press('Enter');
    await expect(view).toBeFocused();
    await expect(view).toContainText('TV-5 3D View');
  });

  test('without WebGL both clusters are in the table', async ({ page }) => {
    await withoutWebGL(page);
    await open(page, twoClusters!);
    await expect(page.getByRole('status')).toContainText(/WebGL/);
    await expect(page.getByRole('table')).toBeVisible();
    await expect(page.getByRole('row')).toHaveCount(3); // the header and one row per cluster
  });

  test('without WebGL the page says so, opens on the table and turns the graph views off', async ({ page }) => {
    const errors: string[] = [];
    page.on('pageerror', (e) => errors.push(e.message));
    await withoutWebGL(page);
    await open(page, withTopology!);

    await expect(page.getByRole('status')).toContainText(/WebGL/);
    await expect(page.getByRole('button', { name: 'Table' })).toHaveAttribute('aria-pressed', 'true');
    for (const name of ['Cluster', 'Call-graph', '3D (experimental)']) {
      await expect(page.getByRole('button', { name, exact: true })).toBeDisabled();
    }
    await expect(page.getByRole('table')).toBeVisible();
    expect(errors).toEqual([]);
  });

  test('on a server without --topology the page says how to enable it', async ({ page }) => {
    await open(page, without!);
    const note = page.getByRole('note');
    await expect(note).toContainText('Live topology is not enabled on this server');
    await expect(note).toContainText('nova serve --experimental --topology');
  });

  // Last: it adds a run to the server that the tests above use.
  test('a graph hidden by another view is right when shown again, after new data and a window resize', async ({ page }) => {
    const errors: string[] = [];
    page.on('pageerror', (e) => errors.push(e.message));
    // The renderer's own error can also be caught and logged instead of thrown.
    page.on('console', (m) => {
      if (m.type() === 'error' && m.text().includes('Container has no width')) errors.push(m.text());
    });
    await open(page, withTopology!);
    await expect.poll(async () => (await drawing(page)).blobs.length, { timeout: 30_000 }).toBe(1);
    await page.getByRole('button', { name: 'Call-graph' }).click();

    // Each view that hides the graph, with a window resize while it is open: sigma renders,
    // and so measures its container, on the next frame.
    const nextFrames = () => page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
    for (const [view, width] of [['Treemap', 900], ['3D (experimental)', 850], ['Table', 800]] as const) {
      await page.getByRole('button', { name: view, exact: true }).click();
      await expect(page.getByLabel('Agent topology graph')).toBeHidden();
      // Its code is loaded on demand. It draws a canvas only once a snapshot window exists.
      if (view === '3D (experimental)') {
        await expect(page.getByRole('region', { name: '3D view' })).toContainText('TV-5 3D View');
      }
      await page.setViewportSize({ width, height: 500 });
      await nextFrames();
      expect(errors, `errors while the ${view} view is open`).toEqual([]);
    }
    await expect(page.getByRole('row')).toHaveCount(2); // the header and one cluster

    addRun(withTopology!, 'model-new');
    const seeded = await fetch(`${withTopology!.base}/api/topology/seed`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${withTopology!.token}` },
    });
    expect(seeded.ok).toBe(true);
    await expect(page.getByRole('row'), 'the new cluster arrives by itself').toHaveCount(3);

    await page.getByRole('button', { name: 'Cluster', exact: true }).click();
    await expect.poll(async () => (await drawing(page)).blobs.length).toBe(2);
    await expect(page.getByRole('alert')).toHaveCount(0);
    const graph = page.getByLabel('Agent topology graph');
    expect(await graph.locator('canvas').first().boundingBox()).toEqual(await graph.boundingBox());
    expect(errors).toEqual([]);
  });
});
