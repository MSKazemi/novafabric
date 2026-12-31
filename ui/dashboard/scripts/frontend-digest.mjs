// The frontend build digest shown in the dashboard's "About this console" (#283).
//
// A sha256 over the inputs this bundle is built from: every file under src/ and
// public/, plus the build configuration and the locked dependency tree. Two
// bundles built from the same inputs show the same digest, and any edit to an
// input changes it, so it tells two dashboard builds apart where the release
// version cannot (a rebuilt bundle, a local edit, a cached copy). It is a digest
// of the inputs, not of the emitted files: the bundle cannot contain the hash of
// itself. Files are hashed in a fixed order (by path, `/`-separated) and each one
// is framed by its path and length, so neither renaming nor reordering collides.
// CRLF counts as LF in a text file, so a checkout with Windows line endings gives the
// same digest. tests/packaging_metadata/test_dashboard_bundle_is_current.py computes it
// too and fails when the committed bundle was built from other inputs: change both.
import { createHash } from 'node:crypto';
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative, sep } from 'node:path';

export const DIGEST_INPUTS = [
  'src',
  'public',
  'astro.config.mjs',
  'scripts/ajv-standalone.mjs',
  'scripts/command-parity.mjs',
  'scripts/shared-chunk.mjs',
  'package.json',
  'package-lock.json',
  'tsconfig.json',
];

function walk(dir, out) {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    const st = statSync(p);
    if (st.isDirectory()) walk(p, out);
    else if (st.isFile()) out.push(p);
  }
}

/** The bytes that are hashed: *body* with LF line endings, unless it is binary (holds a NUL). */
function normalised(body) {
  if (body.includes(0) || !body.includes('\r\n')) return body;
  return Buffer.from(body.toString('latin1').replaceAll('\r\n', '\n'), 'latin1');
}

/** sha256 (hex) over the build inputs under `root` (the ui/dashboard directory). */
export function frontendDigest(root) {
  const files = [];
  for (const entry of DIGEST_INPUTS) {
    const p = join(root, entry);
    if (!existsSync(p)) continue;
    if (statSync(p).isDirectory()) walk(p, files);
    else files.push(p);
  }
  const rel = files.map((f) => relative(root, f).split(sep).join('/')).sort();
  const h = createHash('sha256');
  for (const r of rel) {
    const body = normalised(readFileSync(join(root, r)));
    h.update(`${r}\0${body.length}\0`);
    h.update(body);
  }
  return h.digest('hex');
}
