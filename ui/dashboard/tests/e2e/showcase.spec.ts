import { test, expect, type Page } from '@playwright/test';

// The static showcase pages (canned fixtures, no API). Each test opens its page
// through `openShowcase`, which asserts the page's h1 before anything else, so
// an error page or a half-built one cannot pass. `networkidle` then waits for
// the `client:visible` islands' scripts, so a click reaches a hydrated island.

async function openShowcase(page: Page, path: string, heading: string): Promise<void> {
  await page.goto(path);
  await expect(page.getByRole('heading', { level: 1, name: heading })).toBeVisible();
  await page.waitForLoadState('networkidle');
}

// ─── Shared: each showcase page must load without JS errors ──────────────────

const SHOWCASE_ROUTES = [
  { path: '/showcase/lineage', heading: 'Lineage graph' },
  { path: '/showcase/capsule', heading: 'Run capsule inspector' },
  { path: '/showcase/replay', heading: 'Replay & structural diff' },
  { path: '/showcase/registry', heading: 'Asset registry' },
  { path: '/showcase/evidence', heading: 'Evidence bundle' },
];

for (const { path, heading } of SHOWCASE_ROUTES) {
  test(`showcase ${path}: page loads without JS errors`, async ({ page }) => {
    const errors: string[] = [];
    page.on('console', (msg) => {
      if (msg.type() === 'error') errors.push(msg.text());
    });
    page.on('pageerror', (err) => errors.push(String(err)));
    await openShowcase(page, path, heading);
    expect(errors).toEqual([]);
  });

  test(`showcase ${path}: h1 heading is present`, async ({ page }) => {
    await openShowcase(page, path, heading);
    await expect(page.getByRole('heading', { level: 1 })).toHaveCount(1);
  });
}

// ─── Lineage ─────────────────────────────────────────────────────────────────

test('showcase lineage: React Flow canvas renders', async ({ page }) => {
  await openShowcase(page, '/showcase/lineage', 'Lineage graph');
  // React Flow renders a <div> with class containing "react-flow"
  const canvas = page.locator('.react-flow');
  await expect(canvas).toBeVisible();
});

test('showcase lineage: at least one node is rendered', async ({ page }) => {
  await openShowcase(page, '/showcase/lineage', 'Lineage graph');
  // React Flow nodes have class "react-flow__node"
  const nodes = page.locator('.react-flow__node');
  await expect(nodes.first()).toBeVisible();
});

// ─── Capsule ──────────────────────────────────────────────────────────────────

test('showcase capsule: inspector renders without crashing', async ({ page }) => {
  await openShowcase(page, '/showcase/capsule', 'Run capsule inspector');
  // The "On your machine" subheading indicates the static content loaded
  await expect(page.getByRole('heading', { level: 2, name: /On your machine/i })).toBeVisible();
});

// ─── Replay ───────────────────────────────────────────────────────────────────

test('showcase replay: mode tab strip renders', async ({ page }) => {
  await openShowcase(page, '/showcase/replay', 'Replay & structural diff');
  const tablist = page.getByRole('tablist', { name: 'Replay modes' });
  await expect(tablist).toBeVisible();
});

test('showcase replay: Mocked tab is selected by default', async ({ page }) => {
  await openShowcase(page, '/showcase/replay', 'Replay & structural diff');
  const mockedTab = page.getByRole('tab', { name: 'Mocked' });
  await expect(mockedTab).toHaveAttribute('aria-selected', 'true');
});

test('showcase replay: switching to Forensic tab shows forensic pane', async ({ page }) => {
  await openShowcase(page, '/showcase/replay', 'Replay & structural diff');
  await page.getByRole('tab', { name: 'Forensic' }).click();
  await expect(page.getByRole('tab', { name: 'Forensic' })).toHaveAttribute('aria-selected', 'true');
  await expect(page.getByText(/Forensic summary/i)).toBeVisible();
});

// Exact is a selectable mode: it never replays, it reports whether a
// byte-exact re-run would be possible (for a remote-LLM run: no, with reasons).
test('showcase replay: Exact tab reports eligibility instead of replaying', async ({ page }) => {
  await openShowcase(page, '/showcase/replay', 'Replay & structural diff');
  const exactTab = page.getByRole('tab', { name: 'Exact' });
  await expect(exactTab).toBeEnabled();
  await exactTab.click();
  await expect(exactTab).toHaveAttribute('aria-selected', 'true');
  await expect(page.getByRole('heading', { level: 3, name: /^Exact eligibility/ })).toBeVisible();
  await expect(page.getByText('exact_eligible:')).toContainText('false');
});

// ─── Registry ─────────────────────────────────────────────────────────────────

test('showcase registry: asset list renders', async ({ page }) => {
  await openShowcase(page, '/showcase/registry', 'Asset registry');
  // The browser island rendered: the selected asset's name@version heading
  // (absent when the island shows its empty state instead).
  await expect(page.getByRole('heading', { level: 3, name: /@/ })).toBeVisible();
});

// ─── Evidence ─────────────────────────────────────────────────────────────────

test('showcase evidence: the bundle viewer island renders', async ({ page }) => {
  await openShowcase(page, '/showcase/evidence', 'Evidence bundle');
  await expect(page.getByRole('heading', { level: 3, name: 'Bundle contents' })).toBeVisible();
  await expect(page.getByRole('heading', { level: 3, name: 'Verify in your browser' })).toBeVisible();
});

test('showcase evidence: "On your machine" section is visible', async ({ page }) => {
  await openShowcase(page, '/showcase/evidence', 'Evidence bundle');
  await expect(page.getByRole('heading', { level: 2, name: /On your machine/i })).toBeVisible();
});
