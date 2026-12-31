import { defineConfig, devices } from '@playwright/test';

// The real-browser gate (issue #261): the `browser-gates` job of
// .github/workflows/ci.yml, so a red gate blocks a release like every other
// ci.yml job. It runs the specs in `testMatch` below (#261 budgets, #280
// keyboard journeys, and every older e2e spec, #400): all of tests/e2e/.
// tests/unit/browser-gate-spec-list.test.ts fails when a spec in tests/e2e/ is
// neither listed here nor excluded there with a reason.
// Separate from playwright.config.ts so the other e2e users keep their setup.
// The same job also runs tests/live/ against a real `nova serve`, through
// playwright.live.config.ts.
//
// It serves the ALREADY BUILT dist/ (run `npm run build` first) with
// `astro preview`, bound explicitly to 127.0.0.1: a bare `astro preview` listens
// on `localhost`, which can resolve to ::1 only, and then the 127.0.0.1 URL
// below never answers (the first CI run timed out exactly like that).
// `--ignore-lock` keeps the server in the foreground and owned by Playwright even
// when Astro would otherwise move it to a background process.
const PORT = Number(process.env.PW_PORT ?? 4329);

export default defineConfig({
  testDir: './tests/e2e',
  testMatch: [
    'browser-budget.spec.ts',
    'proof-status.spec.ts',
    'keyboard-journeys.spec.ts',
    // The connect screen's failures, a failing doctor report and a server that stops answering:
    // keyboard, announcements and axe at 390, 768 and 1440 px in both themes.
    'connection-journeys.spec.ts',
    // #400, first batch: accessibility (axe), Runs list, shell.
    'a11y.spec.ts',
    'dashboard-a11y.spec.ts',
    // #280: 200 % and 400 % zoom reflow of the same views (no sideways page scroll, axe).
    'dashboard-reflow.spec.ts',
    // A refused, failed or stale read says so in the same words in every view (axe, 390 and 1440 px).
    'dashboard-failed-reads.spec.ts',
    // Holds tab: a retention binding's hold, and an unreadable policy, are never "no holds".
    'dashboard-holds-bindings.spec.ts',
    // #813: WCAG 2.2 target size on the Runs view.
    'dashboard-target-size.spec.ts',
    'dashboard-runs.spec.ts',
    'dashboard-shell.spec.ts',
    // #400, second batch: sidebar layout (with the hint-over-badge fix),
    // first-run onboarding, alert/incident triage, Trust Center checks, aligned
    // diff. error-boundary.spec.ts opens no page: it checks the per-view
    // ErrorBoundary's fallback contract in Node and is the only test of it.
    'dashboard-sidebar.spec.ts',
    // The experimental five-area layout behind its switch: links, focus, both themes at four widths.
    'dashboard-layout.spec.ts',
    // The same three tasks by keyboard in the classic sidebar and in the five areas.
    'dashboard-layout-tasks.spec.ts',
    // Starting views: the first screen, the sidebar order, all 30 views by shortcut and palette.
    'dashboard-starting-view.spec.ts',
    'dashboard-onboarding.spec.ts',
    'dashboard-triage.spec.ts',
    'dashboard-trust-checks.spec.ts',
    'dashboard-diff-aligned.spec.ts',
    'error-boundary.spec.ts',
    // #400, third batch: the Compliance hub's sub-groups, the connect screen,
    // chart image export, command-palette run selection, the static showcase
    // pages, and the run stream's reconnect backoff (Node only, opens no page).
    'dashboard-compliance.spec.ts',
    'dashboard-v08.spec.ts',
    'chart-export.spec.ts',
    'dashboard-palette-run.spec.ts',
    'showcase.spec.ts',
    'run-stream-backoff.spec.ts',
    // A refused run stream (HTTP 403 learned through the status probe) clears the
    // list and keeps the session; a 503 keeps the list (#282).
    'run-stream-refusal.spec.ts',
    // #261: the Runs list's stale status, reload after a reconnect, and a late
    // search answer that must not replace a newer one.
    'live-status.spec.ts',
    // #261: tenant A never sees tenant B's run, by list or by deep link.
    'tenant-isolation.spec.ts',
    // #283: capability states (not served, stale) and the frontend build digest.
    'dashboard-capability-states.spec.ts',
    // The Issue token window keeps a token that is shown once until Done is chosen.
    'dashboard-issue-token.spec.ts',
    // #270: the Diff tab's run A and run B live in the URL; Back and Forward restore them.
    'dashboard-diff-url-state.spec.ts',
    // #280: axe and keyboard checks of the Diff tab's results, two runs and several.
    'dashboard-diff-a11y.spec.ts',
    // #274: the Lineage tab at 10,000 nodes stays bounded in every view and states
    // the true total; budgets in browser-budget.json (`lineage`, `lineageNavigation`).
    'lineage-budget.spec.ts',
    // #270: the Diff tab on 10,000 model and tool calls per run mounts a bounded
    // page; timings are printed, not asserted.
    'diff-scale.spec.ts',
    // The Trace view on 5,000 calls: the Waterfall and the Thread draw only the rows
    // in view; keys, find, links and "Jump to first failure" reach the others.
    'trace-scale.spec.ts',
    // #261: the dashboard makes no request outside its own origin, on boot, on every tab
    // and while paging a 100,000-run list; request counts are budgeted in browser-budget.json (`network`).
    'network-requests.spec.ts',
    // The Knowledge-graph tab: store status and each unavailable state.
    'dashboard-kg.spec.ts',
    // Replay views across reload and Back, with the API unreachable: nothing read from a replay is kept
    // in the browser and no request leaves the app's origin.
    'dashboard-replay-reload.spec.ts',
    // Another run or event in the Runs view is a history entry: Back, Forward and a reload
    // return to it with the selection and the focus; on a phone the list and the run are two steps.
    'dashboard-run-history.spec.ts',
    // The Commands tab's Coverage view: where each command lives, its filters in the
    // URL, the links to a tab and to a form, no sideways scroll and axe at 1440 and 390 px.
    'dashboard-command-coverage.spec.ts',
    // Run on the server from a command form: offered only when the server lists the operation,
    // what it sends, the result and its focus, a refusal, a value the server would not use,
    // no sideways scroll and axe at 1440 and 390 px.
    'dashboard-command-run.spec.ts',
    // KG tab → Analyse a run's lineage: what each analysis sends, its answer, a missing extra and
    // a refused token named as such, keyboard only, no sideways scroll and axe at 1440 and 390 px.
    'dashboard-kg-analysis.spec.ts',
    // The Storage tab's rebuild offer: when it shows, what it asks first and what it sends.
    'dashboard-storage-rebuild.spec.ts',
    // Incidents: the record and every reporting deadline of one incident, from a row or by id
    // (also one the list does not hold), an unknown and a refused id, keyboard only, axe.
    'dashboard-incident-record.spec.ts',
    // Runs → Search inside runs: what a content search sends, the matches and their notes,
    // each failure named, a snippet shown as text, keyboard only, axe at 1440 and 390 px.
    'dashboard-run-search.spec.ts',
    // Runs → saved views bar: the record of a saved view opens with the keyboard and without
    // a request, and every control of a view is at least 24 x 24 px.
    'dashboard-saved-view-record.spec.ts',
    // Runs → the room the list has at laptop sizes, and where the controls above it are.
    'dashboard-runs-room.spec.ts',
    // Evidence → Media provenance of a run: the stored record with the keyboard only, one
    // bounded read and no write, a refused read shown as that, 1440 and 390 px.
    'dashboard-provenance-record.spec.ts',
    // Evidence → Records of a run → Frontier safety: the kind and the three filters with the
    // keyboard only, one bounded read and no write, a refused read, 1440 and 390 px.
    'dashboard-run-records.spec.ts',
    // Evidence → Evidence of a run: palette to answer with the keyboard only and no write, the
    // actions and time of that task, axe and no sideways scroll at 1440 and 390 px in both themes.
    'dashboard-run-evidence.spec.ts',
    // The retention preview by keyboard, and a server without it (axe, 390 and 1440 px, both themes).
    'dashboard-retention.spec.ts',
    // The consent check by keyboard, and a server without it (axe, 390 and 1440 px, both themes).
    'dashboard-consent-check.spec.ts',
    // The Admin tab's writes, keyboard only: the dialog comes first, leaving it sends nothing and
    // gives the focus back, and it can be read whole on a phone.
    'dashboard-admin-writes.spec.ts',
    // The command palette finds every `nova` command, keyboard only: a screen, a form, or why it
    // is CLI only; its list loads with the palette. axe in both themes at 1440 and 390 px.
    'dashboard-palette-commands.spec.ts',
    // The Eval screen: a run's scores and the check of a card with the keyboard only, what is
    // sent, no sideways scroll and axe at 1440 and 390 px in both themes.
    'dashboard-eval.spec.ts',
    // Runs → Sessions: palette to the run of a session's first failure and back with the keyboard
    // only, the actions and time of that task, no write, axe at 1440 and 390 px in both themes.
    'dashboard-sessions.spec.ts',
    // Diff → Drift: palette to the copied line that measures two runs, keyboard only, the actions
    // and time of that task, no write, axe at 1440 and 390 px in both themes.
    'dashboard-drift.spec.ts',
    // Home to one run through the run view and back, for every kind of answer the run can have.
    'dashboard-home-open-run.spec.ts',
    // The component gallery of the dev server is in no built page and in no file that ships.
    'component-gallery-not-built.spec.ts',
    // No view of the console loads WebGL or Three.js code; only the topology page does.
    'dashboard-no-webgl.spec.ts',
    // Eval, provenance and consent: the main task by keyboard, its actions and time through the
    // command form and through the screen.
    'dashboard-screen-tasks.spec.ts',
  ],
  timeout: 60_000,
  expect: { timeout: 10_000 },
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [['github'], ['list']] : 'list',
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    trace: 'retain-on-failure',
  },
  projects: [
    {
      name: 'chromium',
      grepInvert: /@timing/,
      use: { ...devices['Desktop Chrome'] },
    },
    {
      // After every other test, with the processor to itself: it reports times (no budget).
      // On its own: `--project=timing --no-deps`; three times, one after the other: add `--repeat-each=3`.
      name: 'timing',
      workers: 1,
      grep: /@timing/,
      dependencies: ['chromium'],
      use: { ...devices['Desktop Chrome'] },
    },
  ],
  webServer: {
    command: `npx astro preview --host 127.0.0.1 --port ${PORT} --ignore-lock`,
    url: `http://127.0.0.1:${PORT}/dashboard/`,
    reuseExistingServer: false,
    timeout: 120_000,
    stdout: 'pipe',
    stderr: 'pipe',
  },
});
