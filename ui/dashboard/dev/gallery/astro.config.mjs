// The console's own configuration plus the component gallery, for `astro dev` only:
//
//   npx astro dev --config dev/gallery/astro.config.mjs      (from ui/dashboard/)
//
// The gallery is added here and not in ../../astro.config.mjs, so `npm run build` never hears of it.
import { defineConfig } from 'astro/config';
import base from '../../astro.config.mjs';
import { componentGallery } from './integration.mjs';

export default defineConfig({
  ...base,
  integrations: [...(base.integrations ?? []), componentGallery()],
  // Its floating bar would lie over the components at the bottom of the page.
  devToolbar: { enabled: false },
});
