/**
 * Fixture-driven harness for the authenticated dashboard shell.
 *
 * The `/dashboard` island normally needs a live `nova serve` backend. These
 * helpers replace it with Playwright route interception: every `/api/**`
 * request is answered from a small in-memory table, so the specs need no
 * server process, no real token, and no capsule store.
 *
 * Sign-in: {@link seedConnection} puts what a Connect leaves behind into
 * localStorage (a cookie session's page key, never a token; here the key is the
 * fixture's `TOKEN`), under the keys owned by `src/lib/api.ts`:
 *   - `novafabric.serve-token`
 *   - `novafabric.serve-base`  (set to `window.location.origin`)
 * Because the base is the page origin, every subsequent API call is
 * same-origin and therefore covered by the interceptor below.
 */
import type { Page, Route } from '@playwright/test';
import { expect } from '@playwright/test';

export const TOKEN = 'e2e-fixture-token';

/** A canned response: JSON body plus optional non-200 status. */
export interface RouteSpec {
  status?: number;
  body: unknown;
}

/** Path → response. Keys are exact `URL.pathname` values. */
export type RouteTable = Record<string, RouteSpec>;

/**
 * `GET /api/health` with every field the real handler always sends
 * (`src/novafabric/serve/app.py`). Home's System Health card reads `db_path`;
 * the old two-field fixture crashed Home into its error boundary.
 */
export const HEALTH = {
  ok: true,
  service: 'nova-serve',
  version: 'e2e-fixture',
  experimental: true,
  docs: '/api/docs',
  backend_type: 'sqlite',
  db_path: '~/.novafabric/registry.db',
  keystore_ok: true,
  opa_available: false,
  novaseal_configured: false,
  schema_version: '0.1.0',
};

/**
 * `GET /api/version` for a server that matches this dashboard (#263), so the
 * version notice stays hidden. Keep `api_contract` and `capabilities` equal to
 * `DASHBOARD_API_CONTRACT` and the non-flag keys of `CAPABILITY_LABELS` in
 * `src/lib/versionContract.ts`; a mismatch only shows the notice.
 */
export const VERSION = {
  service: 'nova-serve',
  version: 'e2e-fixture',
  build_sha: 'unknown',
  api_contract: '1.12',
  capabilities: [
    'admin_tokens', 'alerts', 'analytics', 'backup_status', 'cost_analysis', 'dashboards',
    'doctor_extras', 'erasure', 'evidence', 'evidence_cart', 'forensics_timeline', 'holds',
    'incidents', 'knowledge_graph', 'lineage', 'policy_actions', 'query', 'registry',
    'registry_write', 'replay_workspace', 'reports', 'runs', 'saved_views', 'seal_bypass',
    'trust_surfaces',
  ],
  flag_dependent: [
    'console_read_annotate_queue_list', 'console_read_eval_score_config_list',
    'console_read_label_get', 'console_read_label_history', 'console_read_label_list',
    'console_read_label_status', 'console_read_pricing_show', 'console_read_prompt_diff',
    'console_read_prompt_get', 'console_read_prompt_history', 'console_read_session_list',
    'console_read_view_list', 'console_read_consent_verify', 'console_read_hitl_context_verify',
    'console_read_model_chain_verify',
    'console_read_annotate_queue_show', 'console_read_comment_list',
    'console_read_eval_score_list', 'console_read_experiment_list',
    'console_read_experiment_show', 'console_read_experiment_compare',
    'console_read_jobs_list', 'console_read_jobs_status',
    'console_read_safety_tripwire_list',
    'console_read_safety_signal_list',
    'console_read_safety_control_show',
    'console_read_embodied_timing_show',
    'console_read_embodied_teleop_list',
    'console_read_embodied_sim2real_verify',
    'console_read_embodied_sim2real_show',
    'console_read_embodied_odd_show',
    'console_read_science_lab_show',
    'console_read_search', 'console_read_session_show', 'console_read_view_show',
    'console_read_trend', 'console_read_mcp_card_show',
    'console_read_science_instrument_show',
    'console_read_preservation_reseal_verify', 'console_read_preservation_ltv_verify',
    'console_read_ledger_status', 'console_read_pii_status',
    'console_read_aibom_validate', 'console_read_capture_ui_show', 'console_read_capture_ui_verify',
    'console_read_media_list', 'console_read_memory_trace', 'console_read_provenance_show',
    'console_read_provenance_verify', 'console_read_provenance_watermark_show', 'console_read_eval_card_show',
    'console_read_eval_card_verify', 'console_read_eval_score_config_get', 'console_read_eval_score_config_show',
    'console_read_prompt_list', 'console_read_insights',
    'console_read_energy_verify', 'console_read_ledger_verify',
    'console_read_kg_query', 'console_read_kg_audit',
    'console_read_retention_status', 'console_read_retention_plan', 'console_read_retention_explain',
    'console_read_embodied_trajectory_verify',
    'console_read_science_lab_verify',
    'console_read_science_receipt_verify',
    'console_read_a2a_card_verify', 'console_read_assure_alarm_check',
    'console_read_assure_impact_report', 'console_read_assure_run_check',
    'console_read_passport_verify', 'console_read_mcp_card_validate',
    'console_read_eval_dataset_version_verify', 'console_read_replay_equivalence_check',
    'console_read_insurance_sla_verify', 'console_read_insurance_coverage_check',
    'console_read_assure_baseline_verify', 'console_read_eval_suite_chain_verify',
    'console_read_safety_case_verify', 'console_read_evidence_runai_verify',
    'console_read_trust_path_verify',
    'topology', 'topology_live',
  ],
};

export const STATS = {
  run_count: 3,
  failed_run_count: 1,
  passed_run_count: 2,
  asset_count: 2,
  pending_eval_count: 0,
  production_asset_count: 1,
};

export function makeRun(i: number) {
  return {
    run_id: `run-${String(i).padStart(3, '0')}`,
    status: i % 3 === 0 ? 'failed' : 'completed',
    created_at: `2026-07-2${(i % 9) + 1}T10:0${i % 9}:00Z`,
    finished_at: `2026-07-2${(i % 9) + 1}T10:1${i % 9}:00Z`,
    duration_ms: 1200 + i * 10,
    exit_code: i % 3 === 0 ? 1 : 0,
    model_call_count: 2,
    tool_call_count: 1,
    mutating_tool_count: 0,
    command: ['python', `job_${i}.py`],
    novafabric_version: '0.95.0',
    capsule_path: `/capsules/run-${i}`,
  };
}

export const RUNS = [makeRun(1), makeRun(2), makeRun(3)];

/** `/api/runs` — also the endpoint `validateToken()` probes at boot. */
export const RUNS_LIST = {
  count: RUNS.length,
  total: RUNS.length,
  has_more: false,
  limit: 50,
  offset: 0,
  capsule_dir: '/tmp/e2e-capsules',
  runs: RUNS,
};

/** `/api/runs/search` — cursor page shape (`RunSearchPage`). */
export function runSearchPage(opts: {
  items?: ReturnType<typeof makeRun>[];
  nextCursor?: string | null;
  totalApprox?: number;
} = {}) {
  const items = opts.items ?? RUNS;
  return {
    items,
    next_cursor: opts.nextCursor ?? null,
    total_approx: opts.totalApprox ?? items.length,
  };
}

export const HOLDS = { total_active: 1, registries: [], binding_holds: [], binding_holds_unknown: [] };

export const INCIDENTS = {
  ok: true,
  count: 1,
  incidents: [
    {
      id: 'inc-001',
      title: 'Fixture incident',
      classification: 'serious_incident',
      severity: 'high',
      status: 'open',
      occurred_at: '2026-07-28T08:00:00Z',
      aware_at: '2026-07-28T08:30:00Z',
      run_ids: ['run-001'],
      deadlines: [],
    },
  ],
};

export const ASSETS = {
  count: 1,
  total: 1,
  has_more: false,
  limit: 50,
  offset: 0,
  assets: [
    {
      id: 'asset-1',
      name: 'demo-model',
      version: '1.0.0',
      asset_type: 'model',
      status: 'production',
      created_at: '2026-07-20T09:00:00Z',
      promoted_at: '2026-07-21T09:00:00Z',
      git_commit_sha: null,
    },
  ],
};

export const EVIDENCE = { bundles: [], count: 0, total: 0 };

/** Endpoints the boot sequence + the tabs under test actually hit. */
export function defaultRoutes(): RouteTable {
  return {
    '/api/health': { body: HEALTH },
    '/api/version': { body: VERSION },
    '/api/runs': { body: RUNS_LIST },
    '/api/stream-ticket': { body: { ticket: 'e2e-ticket', stream: 'runs', expires_in: 30 } },
    '/api/runs/search': { body: runSearchPage() },
    '/api/stats': { body: STATS },
    '/api/holds': { body: HOLDS },
    '/api/incidents': { body: INCIDENTS },
    '/api/assets': { body: ASSETS },
    '/api/evidence': { body: EVIDENCE },
  };
}

/**
 * Intercept every `/api/**` request and answer it from `routes`.
 *
 * One single interceptor (rather than several overlapping globs) keeps
 * matching order irrelevant: unknown paths get a 404 with a JSON `detail`,
 * exactly like the real server, which every tab tolerates.
 */
export async function mockApi(page: Page, overrides: RouteTable = {}): Promise<void> {
  const table: RouteTable = { ...defaultRoutes(), ...overrides };
  await page.route(
    (url) => url.pathname.startsWith('/api/'),
    (route: Route) => {
      const path = new URL(route.request().url()).pathname;
      const spec = table[path];
      if (!spec) {
        return route.fulfill({
          status: 404,
          contentType: 'application/json',
          body: JSON.stringify({ detail: `not mocked: ${path}` }),
        });
      }
      return route.fulfill({
        status: spec.status ?? 200,
        contentType: 'application/json',
        body: JSON.stringify(spec.body),
      });
    },
  );
}

/**
 * Before the page's scripts run, store the connection a Connect would have left:
 * the token, for the page's own origin. Once per tab, so that what the app then
 * does with it (a 401 removes it) is not undone by the next navigation.
 */
export async function seedConnection(page: Page, token: string = TOKEN): Promise<void> {
  await page.addInitScript((value) => {
    try {
      const seeded = `e2e-seeded:${value}`;
      if (sessionStorage.getItem(seeded)) return;
      sessionStorage.setItem(seeded, '1');
      localStorage.setItem('novafabric.serve-token', `@cookie:${value}`);
      localStorage.setItem('novafabric.serve-base', window.location.origin);
    } catch {
      // A frame without storage (about:blank) needs no connection.
    }
  }, token);
}

/**
 * Open the dashboard connected and wait for the authenticated shell. `query` is
 * appended verbatim (e.g. `tab=compliance&sub=privacy`).
 */
export async function gotoDashboard(page: Page, query = ''): Promise<void> {
  await seedConnection(page);
  await page.goto(`/dashboard${query ? `?${query}` : ''}`);
  await expect(nav(page)).toBeVisible();
}

/**
 * The sidebar nav region (the `<nav role="navigation">` inside the aside).
 *
 * Scoped to the labelled sidebar landmark: an unscoped `getByRole('navigation')` also matches
 * the "Investigation context" nav that a run or lineage view mounts, and Playwright's strict
 * mode then fails the call (a flaky `dashboard-trust-checks` run, #274).
 */
export function nav(page: Page) {
  return page.locator('aside[aria-label="Dashboard navigation"]').getByRole('navigation');
}

/**
 * A sidebar tab button.
 *
 * Matched on the `title` text the Sidebar gives every tab
 * (`"<Label> — press g <key>"` expanded, `"<Label> (g <key>)"` collapsed).
 * Group headers carry no title, so this never collides with the
 * "Runs & Debug" header the way an accessible-name prefix match would, and
 * it is immune to the badge/count suffixes that ride in the accessible name.
 */
export function tabButton(page: Page, label: string) {
  return nav(page).getByTitle(new RegExp(`^${label}\\b`));
}

/**
 * Sidebar groups collapse by default (only the group holding the active tab is
 * expanded), so a tab in another group is not in the DOM until its header is
 * clicked. Use this wherever a test needs to *click* a tab; `?tab=` deep links
 * and `g`-shortcuts do not need it, because arriving on a tab expands its group.
 */
export async function revealTab(page: Page, label: string): Promise<void> {
  const btn = tabButton(page, label);
  if (await btn.count()) return;
  for (const header of await nav(page).getByRole('button').all()) {
    const text = ((await header.getAttribute('title')) ?? '') + (await header.innerText());
    // Group headers carry no title attribute; tab buttons do.
    if (await header.getAttribute('title')) continue;
    await header.click();
    if (await btn.count()) return;
    await header.click(); // wrong group — collapse it again and keep looking
  }
  throw new Error(`tab "${label}" not reachable from any sidebar group`);
}

/** A sidebar group header (they are buttons that collapse the group). */
export function groupHeader(page: Page, label: string) {
  return nav(page).getByRole('button', { name: label, exact: true });
}

/** The `?<key>=` value currently in the address bar. */
export function urlParam(page: Page, key: string): string | null {
  return new URL(page.url()).searchParams.get(key);
}
