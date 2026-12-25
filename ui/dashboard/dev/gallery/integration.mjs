/** Where the dev server answers with the gallery. */
export const GALLERY_ROUTE = '/dev/components';

/**
 * Adds the gallery's route to a dev server. A build with this integration stops: an injected route
 * is built like any page, so refusing is what keeps the gallery out of every build.
 */
export function componentGallery() {
  return {
    name: 'novafabric:component-gallery',
    hooks: {
      'astro:config:setup': ({ command, injectRoute }) => {
        if (command === 'build') {
          throw new Error('The component gallery is a development page and cannot be built. Use the astro.config.mjs in ui/dashboard/.');
        }
        if (command !== 'dev') return;
        injectRoute({ pattern: GALLERY_ROUTE, entrypoint: new URL('./gallery.astro', import.meta.url) });
      },
    },
  };
}
