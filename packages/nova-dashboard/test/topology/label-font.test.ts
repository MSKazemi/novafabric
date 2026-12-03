/**
 * The 3D view's labels use a font bundled with the viewer, never troika-three-text's
 * CDN default, and the build points troika's fallback resolver at the viewer's own
 * origin. The viewer must work without internet; its Content-Security-Policy refuses
 * the CDN anyway, so a regression would show up as labels that silently never draw.
 */
import { readFileSync, readdirSync, statSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join, relative } from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it, vi } from "vitest";

import { LABEL_FONT_URL } from "../../src/components/topology/labelFont.js";
import {
  FONT_RESOLVER_LOCAL,
  LABEL_FONT_LICENCE_FILE,
  noCdnFontFallback,
  shipFontLicence,
} from "../../vite.config.js";

const here = dirname(fileURLToPath(import.meta.url));
const srcDir = join(here, "..", "..", "src");
const TROIKA = createRequire(import.meta.url).resolve("troika-three-text");

function sourceFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return name === "__tests__" ? [] : sourceFiles(path);
    return /\.tsx$/.test(name) ? [path] : [];
  });
}

const ctx = { error: vi.fn((msg: string) => { throw new Error(msg); }) };
type Hook = (this: typeof ctx, ...args: unknown[]) => unknown;

/** Run the plugin's hooks the way Vite does. */
function hooks(plugin = noCdnFontFallback()) {
  const call = (name: "buildStart" | "transform" | "buildEnd", ...args: unknown[]) =>
    (plugin[name] as unknown as Hook).call(ctx, ...args);
  return {
    buildStart: () => call("buildStart"),
    transform: (code: string, id: string) => call("transform", code, id) as { code: string } | null,
    buildEnd: (error?: Error) => call("buildEnd", error),
  };
}

function transform(code: string, id: string) {
  return hooks().transform(code, id);
}

describe("label font", () => {
  it("is a bundled WOFF file (troika reads WOFF, not WOFF2), not a remote URL", () => {
    expect(LABEL_FONT_URL).toMatch(/\.woff$/);
    expect(LABEL_FONT_URL).not.toMatch(/^[a-z]+:\/\//i);
  });

  it("every drei <Text> in the viewer passes it", () => {
    const missing: string[] = [];
    for (const path of sourceFiles(srcDir)) {
      const text = readFileSync(path, "utf8");
      for (const m of text.matchAll(/<Text\b([^>]*)>/g)) {
        if (!/\bfont=\{LABEL_FONT_URL\}/.test(m[1]!)) missing.push(relative(srcDir, path));
      }
    }
    expect(missing).toEqual([]);
  });
});

describe("noCdnFontFallback (vite.config.ts)", () => {
  // The ESM build is what Vite bundles; the transform targets that file only.
  const esm = TROIKA.replace(/troika-three-text\.umd\.js$/, "troika-three-text.esm.js");

  it("removes the CDN from the real troika-three-text build", () => {
    const code = readFileSync(esm, "utf8");
    expect(code).toContain("cdn.jsdelivr.net/gh/lojjic/unicode-font-resolver");
    const out = transform(code, esm);
    expect(out).not.toBeNull();
    expect(out!.code).not.toContain("unicode-font-resolver@");
    expect(out!.code).toContain(FONT_RESOLVER_LOCAL);
  });

  it("fails the build when troika no longer has the URL it replaces", () => {
    expect(() => transform("export const x = 1;", esm)).toThrow(/FONT_RESOLVER_CDN/);
  });

  it("leaves every other module alone", () => {
    expect(transform("https://cdn.jsdelivr.net/gh/lojjic/unicode-font-resolver@v1/packages/data", "/src/x.ts")).toBeNull();
  });

  it("fails the build when the troika file was never transformed (renamed or moved)", () => {
    const h = hooks();
    h.buildStart();
    h.transform("export const x = 1;", "/src/other.ts");
    expect(() => h.buildEnd()).toThrow(/never transformed/);
  });

  it("passes buildEnd once the rewrite ran, and does not mask an earlier build error", () => {
    const h = hooks();
    h.buildStart();
    h.transform(readFileSync(esm, "utf8"), esm);
    expect(() => h.buildEnd()).not.toThrow();
    const other = hooks();
    other.buildStart();
    expect(() => other.buildEnd(new Error("earlier failure"))).not.toThrow();
  });

  it("runs in builds only, so a dev or test server that never loads troika is fine", () => {
    expect(noCdnFontFallback().apply).toBe("build");
  });

  it("points at the viewer's own origin", () => {
    expect(FONT_RESOLVER_LOCAL.startsWith("/topology/")).toBe(true);
  });
});

describe("the label font ships with its licence", () => {
  it("emits the package's OFL-1.1 text next to the font", () => {
    const emitFile = vi.fn();
    const plugin = shipFontLicence();
    (plugin.generateBundle as unknown as (this: { emitFile: typeof emitFile }) => void).call({ emitFile });
    expect(emitFile).toHaveBeenCalledTimes(1);
    const asset = emitFile.mock.calls[0]![0] as { fileName: string; source: Uint8Array };
    expect(asset.fileName).toBe(LABEL_FONT_LICENCE_FILE);
    expect(asset.fileName.startsWith("assets/")).toBe(true);
    expect(Buffer.from(asset.source).toString("utf8")).toContain("SIL OPEN FONT LICENSE Version 1.1");
  });
});
