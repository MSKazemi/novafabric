/**
 * The states of the `.astro` files in `src/components/ui/`: props, and the text in the slot.
 * React cannot render these, so gallery.astro does. A new file needs its import there too.
 */
export interface AstroState {
  props: Record<string, string>;
  slot?: string;
}

export const ASTRO: Record<string, Record<string, AstroState>> = {
  'CodeBlock.astro': {
    plain: { props: { code: 'nova kg status' } },
    'with a file name': { props: { code: '{ "status": "success" }', lang: 'json', filename: 'manifest.json' } },
    'a long line: scrolls sideways': { props: { code: `nova replay CAPSULE_DIR --mode forensic  # ${'and a long remark '.repeat(8)}` } },
  },
  'ComingSoon.astro': {
    plain: { props: { primitive: 'Example', title: 'A page in progress', description: 'One sentence about it.', phase: 'the next phase' } },
    'with a command': {
      props: { primitive: 'Example', title: 'A page in progress', description: 'One sentence about it.', phase: 'the next phase', cliCommand: 'nova kg status' },
    },
  },
  'Pill.astro': {
    default: { props: {}, slot: 'Draft' },
    success: { props: { variant: 'success' }, slot: 'Passed' },
    failure: { props: { variant: 'failure' }, slot: 'Failed' },
    pending: { props: { variant: 'pending' }, slot: 'In progress' },
    muted: { props: { variant: 'muted' }, slot: 'Archived' },
  },
};
