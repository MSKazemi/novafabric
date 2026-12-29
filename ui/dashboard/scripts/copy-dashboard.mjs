#!/usr/bin/env node
// Copy the built DASHBOARD — and only the dashboard — into
// src/novafabric/serve/static/, which the Python wheel packages and
// `nova serve --experimental` mounts at `/`.
//
// ADR-0299 decision 3: the wheel ships dashboard assets only. The public
// pages (/, /concepts, /install, /why, /spec, /showcase/*, /docs/*) belong to
// https://novafabric.ai; the dashboard links there as plain external links,
// so nothing in local mode requires internet access to operate.
//
// What lands in the target:
//   dashboard/      the client-only app shell (dist/dashboard/)
//   _astro/         ONLY the files the dashboard shell reaches, transitively —
//                   JS chunks, CSS, fonts, images (computed below, not a glob),
//                   plus `<family>-OFL.txt`, the licence of each bundled font family
//   favicon.svg     referenced by the shell
//   index.html      product-local: forwards `/` to `/dashboard/`, keeping ?token=
//   404.html        product-local not-found page (no marketing navigation)
//
// Sibling directories owned by other build steps (e.g. topology/) are left
// untouched. Guarded by
// tests/packaging_metadata/test_serve_static_is_dashboard_only.py.

import {
  cpSync, existsSync, mkdirSync, readdirSync, rmSync, statSync,
} from 'node:fs';
import { createRequire } from 'node:module';
import { resolve } from 'node:path';
import { assetClosure, missingShellRefs } from './dashboard-assets.mjs';
import { writeStaticManifest } from './static-manifest.mjs';

const ROOT = resolve(new URL('..', import.meta.url).pathname);
const REPO_ROOT = resolve(ROOT, '..', '..');
const DIST = resolve(ROOT, 'dist');
const SHELL = resolve(ROOT, 'serve-shell');
const TARGET = resolve(REPO_ROOT, 'src/novafabric/serve/static');

// Every entry this script has ever written. All are removed before copying so
// a rebuild over an old checkout cannot leave a retired marketing page behind.
const MANAGED_ENTRIES = [
  '_astro', 'dashboard', 'favicon.svg', 'index.html', '404.html',
  // Retired by ADR-0299 — marketing routes now live on https://novafabric.ai.
  'concepts', 'install', 'why', 'spec', 'showcase', 'docs',
  'robots.txt', 'llms.txt', 'sitemap-index.xml', 'sitemap-0.xml',
];

const fail = (msg) => {
  console.error(`[error] ${msg}`);
  process.exit(1);
};

const shellHtml = resolve(DIST, 'dashboard', 'index.html');
if (!existsSync(shellHtml)) fail(`${shellHtml} not found — run 'astro build' first.`);
for (const page of ['index.html', '404.html']) {
  if (!existsSync(resolve(SHELL, page))) fail(`${resolve(SHELL, page)} is missing.`);
}

// --- transitive closure of _astro assets reachable from the shell ----------
// See dashboard-assets.mjs; check-bundle-budget.mjs measures the same set.
const ASTRO = resolve(DIST, '_astro');
const available = new Set(existsSync(ASTRO) ? readdirSync(ASTRO) : []);
const needed = assetClosure(ASTRO, [shellHtml, resolve(SHELL, 'index.html'), resolve(SHELL, '404.html')]);

// Every /_astro/ URL the shell names must resolve, or the dashboard is broken.
const missing = missingShellRefs(shellHtml, needed);
if (missing.length > 0) fail(`dashboard shell references assets not in dist/_astro: ${missing.join(', ')}`);

// --- write the target ------------------------------------------------------
mkdirSync(TARGET, { recursive: true });
for (const entry of MANAGED_ENTRIES) {
  rmSync(resolve(TARGET, entry), { recursive: true, force: true });
}

cpSync(resolve(DIST, 'dashboard'), resolve(TARGET, 'dashboard'), { recursive: true });
mkdirSync(resolve(TARGET, '_astro'), { recursive: true });
let bytes = 0;
for (const name of [...needed].sort()) {
  cpSync(resolve(ASTRO, name), resolve(TARGET, '_astro', name));
  bytes += statSync(resolve(ASTRO, name)).size;
}
// The bundled fonts are licensed under the SIL Open Font License 1.1, which asks
// that the licence travel with the font files: ship each family's text beside them.
const FONT_LICENCES = {
  'inter-': '@fontsource-variable/inter/LICENSE',
  'jetbrains-mono-': '@fontsource/jetbrains-mono/LICENSE',
};
const requireFromRoot = createRequire(resolve(ROOT, 'package.json'));
for (const [prefix, licence] of Object.entries(FONT_LICENCES)) {
  if (![...needed].some((name) => name.startsWith(prefix) && /\.woff2?$/.test(name))) continue;
  cpSync(requireFromRoot.resolve(licence), resolve(TARGET, '_astro', `${prefix}OFL.txt`));
}
if (existsSync(resolve(DIST, 'favicon.svg'))) {
  cpSync(resolve(DIST, 'favicon.svg'), resolve(TARGET, 'favicon.svg'));
}
cpSync(resolve(SHELL, 'index.html'), resolve(TARGET, 'index.html'));
cpSync(resolve(SHELL, '404.html'), resolve(TARGET, '404.html'));
writeStaticManifest();

console.log(
  `[ok] dashboard copied → ${TARGET} ` +
  `(${needed.size} of ${available.size} _astro files, ${(bytes / 1024).toFixed(0)} KiB; ` +
  'no marketing pages — ADR-0299)',
);
