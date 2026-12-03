/**
 * The real-browser gate runs every end-to-end spec (#400).
 *
 * `playwright.gates.config.ts` lists its specs by name in `testMatch`. A spec
 * added to `tests/e2e/` without a line there never runs in CI, and nothing
 * else notices (six specs sat outside the gate that way, two of them stale).
 * This guard compares the list with the spec files in the same tree: a spec
 * must be in `testMatch` or in GATE_EXCLUDED below, with the reason.
 */
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

const ROOT = join(__dirname, '..', '..');
const E2E_DIR = join(ROOT, 'tests', 'e2e');
const CONFIG = join(ROOT, 'playwright.gates.config.ts');

/**
 * Specs deliberately kept out of the gate: file name → why. Empty today.
 * Add an entry only with a reason a reviewer can check (for example "needs a
 * GPU"), never to silence this test.
 */
const GATE_EXCLUDED: Record<string, string> = {};

/** The quoted `*.spec.ts` names inside the config's `testMatch: [ ... ]`. */
function gateSpecs(): string[] {
  const source = readFileSync(CONFIG, 'utf8');
  const block = /testMatch:\s*\[([\s\S]*?)\]/.exec(source);
  if (!block) throw new Error('playwright.gates.config.ts has no testMatch array');
  // Comment lines inside the array name specs too; only quoted entries count.
  const code = block[1].replace(/\/\/.*$/gm, '');
  return [...code.matchAll(/['"]([^'"]+\.spec\.ts)['"]/g)].map((m) => m[1]);
}

function specFiles(): string[] {
  return readdirSync(E2E_DIR).filter((f) => f.endsWith('.spec.ts')).sort();
}

describe('browser gate spec list (playwright.gates.config.ts)', () => {
  it('lists every tests/e2e spec or excludes it with a reason', () => {
    const listed = new Set(gateSpecs());
    const missing = specFiles().filter((f) => !listed.has(f) && !(f in GATE_EXCLUDED));
    expect(missing, 'add these to testMatch in playwright.gates.config.ts').toEqual([]);
  });

  it('lists only specs that exist, each once', () => {
    const listed = gateSpecs();
    expect(listed.length).toBeGreaterThan(0);
    expect(listed.filter((f) => !existsSync(join(E2E_DIR, f)))).toEqual([]);
    expect(listed.filter((f, i) => listed.indexOf(f) !== i)).toEqual([]);
  });

  it('keeps the exclusion list honest', () => {
    const listed = new Set(gateSpecs());
    for (const [spec, reason] of Object.entries(GATE_EXCLUDED)) {
      expect(existsSync(join(E2E_DIR, spec)), `${spec} is excluded but does not exist`).toBe(true);
      expect(listed.has(spec), `${spec} is both listed and excluded`).toBe(false);
      expect(reason.trim().length, `${spec} needs a reason`).toBeGreaterThan(0);
    }
  });
});
