/**
 * Command-palette navigation entries (#283): one per sidebar view, each carrying
 * the exact CLI equivalent of the view where one exists (the same command the
 * view's "not available here" state names, `gate` in lib/tabRegistry.ts).
 * A view with no CLI equivalent carries none; nothing is invented.
 */
import type { NavGroup, Tab } from '../../lib/tabRegistry';
import type { Command } from '../ui/CommandPalette';

export function navPaletteCommands(groups: readonly NavGroup[], open: (tab: Tab) => void): Command[] {
  return groups.flatMap((g) =>
    g.items.map((i) => {
      const cli = i.gate?.cli;
      return {
        id: `tab:${i.id}`,
        label: i.label,
        group: g.label,
        keywords: cli ? `${i.id} ${cli}` : i.id,
        ...(cli ? { cli } : {}),
        run: () => open(i.id),
      };
    }),
  );
}
