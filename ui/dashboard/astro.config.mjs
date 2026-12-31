import { readFileSync } from 'node:fs';
import { defineConfig } from 'astro/config';
import react from '@astrojs/react';
import sitemap from '@astrojs/sitemap';
import tailwindcss from '@tailwindcss/vite';
import { ajvStandalone } from './scripts/ajv-standalone.mjs';
import { commandParity } from './scripts/command-parity.mjs';
import { frontendDigest } from './scripts/frontend-digest.mjs';
import { SHARED_CHUNK } from './scripts/shared-chunk.mjs';

// The novafabric release this dashboard is built from (pyproject.toml `version`),
// shown in the dashboard's "About this console" (#263). It is the wheel version the
// bundle ships in — never this package's internal npm version. 'unknown' when the
// build runs outside a repository checkout.
function novafabricVersion() {
  try {
    const toml = readFileSync(new URL('../../pyproject.toml', import.meta.url), 'utf8');
    const m = toml.match(/^version\s*=\s*"([^"]+)"/m);
    return m ? m[1] : 'unknown';
  } catch {
    return 'unknown';
  }
}

// The frontend build digest (#283): sha256 over this bundle's build inputs, shown
// beside the release version in "About this console". 'unknown' if it cannot be read.
function buildDigest() {
  try {
    return frontendDigest(new URL('.', import.meta.url).pathname);
  } catch {
    return 'unknown';
  }
}

export default defineConfig({
  site: 'https://novafabric.ai',
  integrations: [
    react(),
    // /dashboard/ is a noindex client-only app shell (see DashboardLayout.astro).
    sitemap({ filter: (page) => !page.endsWith('/dashboard/') }),
  ],
  vite: {
    plugins: [tailwindcss(), ajvStandalone(), commandParity()],
    build: {
      rolldownOptions: {
        output: {
          // The shared components and icons in one chunk: a chunk for each cost about
          // 18 KB of the total bundle budget, most of it compression lost to small files.
          codeSplitting: {
            groups: [{ name: 'ui', test: /[\\/]node_modules[\\/]lucide-react[\\/]|[\\/]src[\\/]components[\\/]ui[\\/]/ }, SHARED_CHUNK],
          },
        },
      },
    },
    define: {
      __NOVA_BUILD_VERSION__: JSON.stringify(novafabricVersion()),
      __NOVA_BUILD_DIGEST__: JSON.stringify(buildDigest()),
    },
  },
  build: {
    inlineStylesheets: 'auto',
  },
});
