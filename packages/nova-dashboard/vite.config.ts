/// <reference types="vitest/config" />
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import { DIGEST_FILE, inputDigest } from "./inputDigest";

/**
 * troika-three-text (the 3D view's text renderer) resolves a character its font lacks
 * through unicode-font-resolver, whose data and fallback fonts default to a public CDN;
 * on a failed custom location it retries that CDN. The viewer must not reach the
 * internet (and its Content-Security-Policy refuses that host), so the build replaces
 * the CDN base with a path on the viewer's own origin that serves nothing: such a label
 * is then not drawn, and nothing leaves the machine. The labels themselves use the
 * bundled font (`src/components/topology/labelFont.ts`).
 *
 * The build fails if troika no longer contains the expected URL, or if the troika file
 * was never transformed at all (renamed or moved), so a dependency update cannot quietly
 * bring the CDN back; `tests/serve/test_security_headers.py` also fails if any shipped
 * viewer asset names the CDN.
 */
const FONT_RESOLVER_CDN =
  /https:\/\/cdn\.jsdelivr\.net\/gh\/lojjic\/unicode-font-resolver@[^/"'`]+\/packages\/data/g;
export const FONT_RESOLVER_LOCAL = "/topology/no-unicode-font-data";

export function noCdnFontFallback(): Plugin {
  let rewritten = false;
  return {
    name: "nova-no-cdn-font-fallback",
    enforce: "pre",
    // Builds only: a dev or test server may never load troika, which is not an error.
    apply: "build",
    buildStart() {
      rewritten = false;
    },
    transform(code, id) {
      if (!/[\\/]troika-three-text[\\/]dist[\\/]troika-three-text\.esm\.js$/.test(id)) return null;
      const out = code.replace(FONT_RESOLVER_CDN, FONT_RESOLVER_LOCAL);
      if (out === code) {
        this.error(
          "troika-three-text no longer contains the unicode-font-resolver CDN URL this build " +
            "replaces; update FONT_RESOLVER_CDN in vite.config.ts.",
        );
      }
      rewritten = true;
      return { code: out, map: null };
    },
    buildEnd(error) {
      if (!error && !rewritten) {
        this.error(
          "troika-three-text's ESM build was never transformed (renamed or moved?), so its " +
            "unicode-font-resolver CDN URL may be in the bundle; update noCdnFontFallback in " +
            "vite.config.ts.",
        );
      }
    },
  };
}

/** The bundled label font's licence, shipped beside it (SIL Open Font License 1.1). */
export const LABEL_FONT_LICENCE_FILE = "assets/jetbrains-mono-OFL.txt";

/** Emit the label font's OFL-1.1 licence text into `assets/`, next to the font. */
export function shipFontLicence(): Plugin {
  return {
    name: "nova-ship-font-licence",
    apply: "build",
    generateBundle() {
      const licence = createRequire(import.meta.url).resolve("@fontsource/jetbrains-mono/LICENSE");
      this.emitFile({ type: "asset", fileName: LABEL_FONT_LICENCE_FILE, source: readFileSync(licence) });
    },
  };
}

/** Write the digest of the build inputs beside the viewer; a Python test compares it. */
export function shipInputDigest(): Plugin {
  let root = "";
  return {
    name: "nova-ship-input-digest",
    apply: "build",
    configResolved(config) {
      root = config.root;
    },
    generateBundle() {
      this.emitFile({ type: "asset", fileName: DIGEST_FILE, source: `${inputDigest(root)}\n` });
    },
  };
}

export default defineConfig({
  plugins: [react(), noCdnFontFallback(), shipFontLicence(), shipInputDigest()],
  base: "/topology/",
  build: {
    outDir: "../../src/novafabric/serve/static/topology",
    emptyOutDir: true,
  },
  test: {
    environment: "node",
    globals: true,
  },
  worker: {
    format: "es",
  },
});
