/**
 * The digest of what the viewer's bundle is built from, written into the bundle.
 *
 * The built viewer is committed under `src/novafabric/serve/static/topology/`, so a change
 * here without a rebuild would ship the old viewer. The build writes this digest beside it
 * (`build-inputs.sha256`), and `tests/packaging_metadata/test_dashboard_bundle_is_current.py`
 * computes it again from the sources. The rule is the one of
 * `ui/dashboard/scripts/frontend-digest.mjs`: files in path order (`/`-separated), each
 * framed by its path and length, CRLF counted as LF in a text file. File modes and times do
 * not count. Change all three together.
 */
import { createHash } from "node:crypto";
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";

/** Files and folders the build reads, relative to the package. */
export const DIGEST_INPUTS = [
  "src",
  "public",
  "index.html",
  "inputDigest.ts",
  "package.json",
  "package-lock.json",
  "tsconfig.json",
  "vite.config.ts",
];

/** The file the build writes into the bundle. */
export const DIGEST_FILE = "build-inputs.sha256";

function files(root: string, path: string): string[] {
  const full = join(root, path);
  if (!existsSync(full)) return [];
  if (!statSync(full).isDirectory()) return [path];
  return readdirSync(full).flatMap((name) => files(root, `${path}/${name}`));
}

/** *body* with LF line endings, unless it is binary (holds a NUL). */
function normalised(body: Buffer): Buffer {
  if (body.includes(0) || !body.includes("\r\n")) return body;
  return Buffer.from(body.toString("latin1").replaceAll("\r\n", "\n"), "latin1");
}

/** sha256 (hex) over the build inputs under `root`. */
export function inputDigest(root: string): string {
  const hash = createHash("sha256");
  for (const path of DIGEST_INPUTS.flatMap((input) => files(root, input)).sort()) {
    const body = normalised(readFileSync(join(root, path)));
    hash.update(`${path}\0${body.length}\0`);
    hash.update(body);
  }
  return hash.digest("hex");
}
