#!/usr/bin/env node
// Write src/novafabric/serve/static-manifest.json: the path, size and sha256 of every file
// of the web bundles that the wheel ships. It lies outside static/, so it is not served.
//
// copy-dashboard.mjs calls it, and `make topology-build` runs it after the viewer's build.
// tests/packaging_metadata/test_static_asset_manifest.py compares it with the committed
// files, and scripts/smoke_wheel_dashboard.py with the files of an installed wheel.

import { createHash } from 'node:crypto';
import { readFileSync, readdirSync, statSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const SERVE = resolve(fileURLToPath(new URL('.', import.meta.url)), '..', '..', '..', 'src/novafabric/serve');

/** Paths of the files below *root*, relative to it and with forward slashes, sorted. */
function files(root, prefix = '') {
  return readdirSync(resolve(root, prefix))
    .flatMap((name) => {
      const path = prefix ? `${prefix}/${name}` : name;
      return statSync(resolve(root, path)).isDirectory() ? files(root, path) : [path];
    })
    .sort();
}

export function writeStaticManifest(serve = SERVE) {
  const root = resolve(serve, 'static');
  // One line a file, so that a rebuild reads as a change of files.
  const lines = files(root).map((path) => {
    const body = readFileSync(resolve(root, path));
    const sha256 = createHash('sha256').update(body).digest('hex');
    return `    ${JSON.stringify(path)}: ${JSON.stringify({ size: body.length, sha256 })}`;
  });
  writeFileSync(resolve(serve, 'static-manifest.json'),
    `{\n  "format_version": 1,\n  "files": {\n${lines.join(',\n')}\n  }\n}\n`);
  return lines.length;
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  console.log(`[ok] static-manifest.json lists ${writeStaticManifest()} files`);
}
