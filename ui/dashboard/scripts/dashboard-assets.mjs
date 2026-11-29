// The set of _astro/ files the dashboard shell reaches, transitively.
//
// Shared by copy-dashboard.mjs (what ships in the wheel) and
// check-bundle-budget.mjs (how big that is), so the size budget measures
// exactly the files `nova serve` serves — not the legacy marketing pages that
// `astro build` also emits into dist/.
//
// Vite emits content-hashed names and references them by literal string
// (static imports, dynamic imports, the preload map, CSS url()). Scanning every
// reached text file for any token that names an existing _astro file therefore
// finds the full closure; a coincidental match can only over-include.

import { existsSync, readFileSync, readdirSync } from 'node:fs';
import { basename, resolve } from 'node:path';

const ASSET_TOKEN = /[A-Za-z0-9_@~.-]+\.(?:m?js|css|woff2?|ttf|otf|svg|png|jpe?g|webp|avif|gif|ico)\b/g;
const SCANNABLE = /\.(?:html|m?js|css|svg)$/;

/**
 * Names (not paths) of the files in `astroDir` reachable from `seedFiles`.
 * @param {string} astroDir  directory holding the content-hashed assets
 * @param {string[]} seedFiles  HTML files to start from (the dashboard shell first)
 * @returns {Set<string>}
 */
export function assetClosure(astroDir, seedFiles) {
  const available = new Set(existsSync(astroDir) ? readdirSync(astroDir) : []);
  const needed = new Set();
  const queue = [...seedFiles];
  while (queue.length > 0) {
    const file = queue.shift();
    const text = readFileSync(file, 'utf8');
    for (const token of text.match(ASSET_TOKEN) ?? []) {
      const name = basename(token);
      if (!available.has(name) || needed.has(name)) continue;
      needed.add(name);
      if (SCANNABLE.test(name)) queue.push(resolve(astroDir, name));
    }
  }
  return needed;
}

/** `/_astro/...` names the shell HTML references that are not in `needed`. */
export function missingShellRefs(shellHtml, needed) {
  const refs = readFileSync(shellHtml, 'utf8').match(/\/_astro\/[^"'\s)]+/g) ?? [];
  return refs.map((r) => basename(r)).filter((n) => !needed.has(n));
}
