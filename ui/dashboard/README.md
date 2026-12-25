# NovaFabric embedded dashboard (`ui/dashboard/`)

> This directory is the source of the **local dashboard** that
> `nova serve --experimental` serves. It is not the public website:
> `https://novafabric.ai` is built from its own repository, and this tree adds
> no public-site code (ADR-0299 in the [decisions index](../../docs/decisions.md)).
>
> The canonical automation interface is the CLI (`pip install novafabric`).
> The dashboard is a satellite: every view surfaces the equivalent `nova`
> command. Its limitations versus the CLI are documented in
> [`docs/dashboard.md`](../../docs/dashboard.md).

## What ships in the wheel

```bash
npm run build:dashboard   # astro build + scripts/copy-dashboard.mjs
# or, from the repo root:
make bundle
```

`scripts/copy-dashboard.mjs` writes **only the dashboard** into
`src/novafabric/serve/static/`, which is tracked by git and packaged into the
wheel:

| Entry | What it is |
|---|---|
| `dashboard/` | the client-only app shell (`src/pages/dashboard.astro`) |
| `_astro/` | the JS chunks, CSS, fonts and images the shell reaches — computed as a transitive closure from the shell, not copied wholesale |
| `favicon.svg` | referenced by the shell |
| `index.html` | from `serve-shell/`: forwards `/` to `/dashboard/`, keeping `?token=` |
| `404.html` | from `serve-shell/`: a product-local not-found page |

Sibling directories owned by other build steps (`topology/`) are left untouched.
No marketing page, `robots.txt`, sitemap or `/docs/**` page is packaged; the
script deletes any it finds from an older build. Guarded by
`tests/packaging_metadata/test_serve_static_is_dashboard_only.py`.

Rebuild and commit the bundle after any change under `src/` that the dashboard
reaches — otherwise `nova serve` users run a stale UI even when the source is
correct.

## Links out of the dashboard

Explanatory links (for example a command builder's "Full reference" link) go to
`https://novafabric.ai/...` as plain external links, built with
`publicSiteUrl()` from `src/lib/links.ts`. Nothing in local mode requires them:
offline, the dashboard and its API work and those links simply do not load.

## Layout

- `src/components/dashboard/**` — the dashboard. It imports only `src/lib/*` and
  `src/components/ui/*`.
- `src/components/dashboard/commands/generatedCommands.ts` — generated from the
  live Typer app; regenerate with `uv run python ui/dashboard/scripts/gen-command-registry.py`.
  `tests/serve/test_command_registry_coverage.py` fails if it drifts from the CLI.
  It stores a short form of each command, because the browser downloads the list;
  `compactCommands.ts` beside it expands that form when the dashboard loads.
- `serve-shell/` — the product-local `index.html` and `404.html`.
- **Legacy, not packaged:** the Astro marketing pages under `src/pages/`
  (`index`, `concepts`, `install`, `why`, `spec`, `showcase/*`, `docs/*`) and the
  components only they use. `https://novafabric.ai` serves its own versions of
  every one of those routes. This tree moved from `web/` to `ui/dashboard/` in
  ADR-0299 stage C (a path rename only); removing the legacy pages from it is
  **planned** (ADR-0299 stages D–E).

## Stack

Astro 7 + React 19 islands + Tailwind v4 + React Flow (lineage DAG).

All dependencies are Tier A licenses (Apache-2.0 / MIT / BSD / ISC /
OFL fonts) per [ADR 0024](../../docs/decisions.md).
A CI gate (`scripts/check-licenses.mjs`) walks the full transitive
tree and fails the build on any non-Tier-A SPDX id.

The dashboard loads no CDN scripts or fonts and sends no analytics or error
reports.

## Develop

```bash
nvm use                 # Node >=22.23.4 (matches package.json engines and CI)
npm ci
npm run dev             # localhost:4321, or 4322 when 4321 is taken — open /dashboard/
```

Point the dev dashboard at a running server by pasting its URL and token into the
connect screen. The dev server is another origin, so start that server with
development CORS on (it is off by default):

```bash
NOVAFABRIC_SERVE_DEV_CORS=1 nova serve --experimental
```

## Test

```bash
npm run lint            # tsc --noEmit
npm run check:licenses  # Tier-A gate
npm run test:unit       # vitest
npm run test:live       # Playwright against a real `nova serve` (skips if no browser;
                        # PW_CHANNEL=chrome uses installed Chrome; NOVA_E2E_PYTHON picks the interpreter)
npm run test:perf       # after `npm run build:dashboard`: measures INP, frame rate, bytes and
                        # memory on a real `nova serve` and prints them; no pass mark, not in CI
                        # (-- -g "interactions|report" --repeat-each=3: the interactions, three times)
npm run test:audit      # after `npm run build:dashboard`: pictures of every view at four widths in
                        # both themes, axe findings, parity with the API and CLI, then test:perf;
                        # writes test-results/audit/index.md (NOVA_AUDIT_PERF=0 skips the speed part)
npm run test:e2e        # Playwright e2e
npm run test:browser-gates  # after `npm run build`: DOM/heap budgets (browser-budget.json),
                            # proof status, keyboard-only journeys, axe, Runs list and shell in
                            # Chromium; the gate CI runs (`browser-gates` job in ci.yml)
                            # (-- --project=timing --no-deps --repeat-each=3: only the times on
                            # mocked data, three times; then node scripts/browser-budget-summary.mjs)
```
