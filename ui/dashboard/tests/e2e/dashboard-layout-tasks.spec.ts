/**
 * Three main tasks, keyboard only, in the classic navigation and in the five areas: open a
 * failed run, compare two runs, and read the seal verdict of a run. Each starts at Home and
 * goes through the sidebar, because the sidebar is what the two layouts change. "Actions"
 * counts each key press and each value typed; the time is that of this script, not of a
 * person. The five areas must not take more actions than the classic sidebar.
 */
import { test, expect, type Locator, type Page } from '@playwright/test';
import { gotoDashboard, mockApi, nav, tabButton } from './fixtures/dashboard';

type Layout = 'classic' | 'areas';

const capsule = (id: string) => ({
  run_id: id, capsule_path: `/capsules/${id}`, manifest: { run_id: id },
  trace: [], model_calls: [], tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
});
const ZERO = { a: { model_calls: 0, tool_calls: 0 }, b: { model_calls: 0, tool_calls: 0 } };

const ROUTES = {
  '/api/runs/run-003': { body: capsule('run-003') },
  '/api/runs/run-001': { body: capsule('run-001') },
  '/api/runs/run-001/verify': {
    body: { sealed: true, configured: true, valid: false, signature_ok: false, errors: ['signature does not verify'] },
  },
  '/api/diff': {
    body: {
      run_a_id: 'run-001',
      run_b_id: 'run-002',
      report: {
        run_a_id: 'run-001', run_b_id: 'run-002', env_changes: [], model_call_pairs: [],
        tool_call_pairs: [], output_changes: [], skipped_malformed_lines: ZERO,
      },
      summary: { changed: 0, added: 0, removed: 0 },
      sections: {},
      has_changes: false,
      skipped_malformed_lines: ZERO,
    },
  },
};

class Keyboard {
  actions = 0;

  constructor(private readonly page: Page) {}

  async press(key: string) {
    this.actions += 1;
    await this.page.keyboard.press(key);
  }

  async type(text: string) {
    this.actions += 1;
    await this.page.keyboard.type(text);
  }

  /** Press Tab until `target` has the focus, as a keyboard user does. */
  async tabTo(target: Locator) {
    await expect(target).toBeVisible();
    for (let presses = 0; presses < 160; presses += 1) {
      if (await target.evaluate((el) => el === document.activeElement)) return;
      await this.press('Tab');
    }
    throw new Error('not reachable with Tab');
  }

  /** Open a view from the sidebar, opening its group or area first when it is closed. */
  async view(label: string, group: Record<Layout, string>, layout: Layout) {
    const link = tabButton(this.page, label);
    if (!(await link.isVisible())) {
      await this.tabTo(nav(this.page).getByRole('button', { name: group[layout] }));
      await this.press('Enter');
    }
    await this.tabTo(link);
    await this.press('Enter');
  }
}

const RUNS_GROUP = { classic: 'Runs & Debug', areas: 'Investigate' };

const TASKS: { name: string; run: (k: Keyboard, page: Page, layout: Layout) => Promise<void> }[] = [
  {
    name: 'open the failed run',
    run: async (k, page, layout) => {
      await k.view('Runs', RUNS_GROUP, layout);
      await k.tabTo(page.getByRole('button', { name: /python job_3\.py/ }));
      await k.press('Enter');
      await expect(page.getByRole('region', { name: 'Run detail' }).locator('header h2')).toContainText('run-003');
    },
  },
  {
    name: 'compare two runs',
    run: async (k, page, layout) => {
      await k.view('Diff', RUNS_GROUP, layout);
      await k.tabTo(page.getByLabel('Run A', { exact: true }));
      await k.type('run-001');
      await k.tabTo(page.getByLabel('Run B', { exact: true }));
      await k.type('run-002');
      await k.press('Enter');
      await expect(page).toHaveURL(/run_a=run-001/);
      await expect(page.getByText('nova diff run-001 run-002')).toBeVisible();
    },
  },
  {
    name: 'read the seal verdict of a run',
    run: async (k, page, layout) => {
      await k.view('Runs', RUNS_GROUP, layout);
      await k.tabTo(page.getByRole('button', { name: /python job_1\.py/ }));
      await k.press('Enter');
      // The views of a run are one Tab stop; the arrow keys move between them.
      const views = page.getByRole('tablist', { name: 'Run detail view' });
      await k.tabTo(views.getByRole('tab', { selected: true }));
      for (let i = 0; i < 3; i += 1) await k.press('ArrowRight');
      await expect(views.getByRole('tab', { name: 'Integrity' })).toHaveAttribute('aria-selected', 'true');
      await k.tabTo(page.getByRole('button', { name: 'Verify seal' }));
      await k.press('Enter');
      await expect(page.getByTestId('integrity-verdict')).toContainText('Seal verification FAILED');
    },
  },
];

for (const task of TASKS) {
  test(`${task.name}: the five areas take no more actions than the classic sidebar`, async ({ browser, baseURL }) => {
    test.setTimeout(120_000);
    const actions: Record<Layout, number> = { classic: 0, areas: 0 };
    for (const layout of ['classic', 'areas'] as const) {
      const context = await browser.newContext({ baseURL });
      const page = await context.newPage();
      await page.addInitScript((value) => {
        try { localStorage.setItem('novafabric.layout', value); } catch { /* a frame without storage */ }
      }, layout);
      await mockApi(page, ROUTES);
      await gotoDashboard(page, 'tab=home');
      const keyboard = new Keyboard(page);
      const started = Date.now();
      await task.run(keyboard, page, layout);
      actions[layout] = keyboard.actions;
      const line = `${task.name} | ${layout} | ${keyboard.actions} actions | ${Date.now() - started} ms`;
      console.log(`MEASURE ${line}`);
      test.info().annotations.push({ type: 'main task', description: line });
      await context.close();
    }
    expect(actions.areas).toBeLessThanOrEqual(actions.classic);
  });
}
