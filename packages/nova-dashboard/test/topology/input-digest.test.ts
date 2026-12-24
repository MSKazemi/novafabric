/** The digest of the viewer's build inputs: what counts, and what does not. */
import { chmodSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { inputDigest } from "../../inputDigest.js";

let root = "";
beforeEach(() => {
  root = mkdtempSync(join(tmpdir(), "viewer-digest-"));
  mkdirSync(join(root, "src", "lib"), { recursive: true });
  writeFileSync(join(root, "src", "lib", "a.ts"), "export const a = 1;\n");
  writeFileSync(join(root, "package-lock.json"), "{}\n");
});
afterEach(() => rmSync(root, { recursive: true, force: true }));

describe("inputDigest", () => {
  it("changes with any input and comes back with it", () => {
    const before = inputDigest(root);
    expect(before).toMatch(/^[0-9a-f]{64}$/);
    writeFileSync(join(root, "src", "lib", "a.ts"), "export const a = 2;\n");
    expect(inputDigest(root)).not.toBe(before);
    writeFileSync(join(root, "src", "lib", "a.ts"), "export const a = 1;\n");
    expect(inputDigest(root)).toBe(before);
    writeFileSync(join(root, "src", "b.ts"), "");
    expect(inputDigest(root)).not.toBe(before);
  });

  it("does not count line endings, file modes or files that are no input", () => {
    const before = inputDigest(root);
    writeFileSync(join(root, "src", "lib", "a.ts"), "export const a = 1;\r\n");
    chmodSync(join(root, "package-lock.json"), 0o755);
    writeFileSync(join(root, "README.md"), "not an input");
    expect(inputDigest(root)).toBe(before);
  });
});
