import { readFileSync } from 'node:fs';
import { defineConfig } from 'astro/config';
import react from '@astrojs/react';
import sitemap from '@astrojs/sitemap';
import tailwindcss from '@tailwindcss/vite';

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

export default defineConfig({
  site: 'https://novafabric.ai',
  integrations: [
    react(),
    // /dashboard/ is a noindex client-only app shell (see DashboardLayout.astro).
    sitemap({ filter: (page) => !page.endsWith('/dashboard/') }),
  ],
  vite: {
    plugins: [tailwindcss()],
    define: {
      __NOVA_BUILD_VERSION__: JSON.stringify(novafabricVersion()),
    },
  },
  build: {
    inlineStylesheets: 'auto',
  },
});
