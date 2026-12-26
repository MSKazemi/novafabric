/**
 * The `nova` commands in the command palette: each with the words that say where it lives.
 *
 * Its own chunk, loaded when the palette opens: it carries the parity file and the command
 * registry. Both are the lists the Commands tab reads; nothing here is a second one.
 */
import type { Tab } from '../../../lib/tabRegistry';
import type { Command, CommandHits } from '../../ui/CommandPalette';
import { openSessionsView } from '../paletteCommands';
import { COMMANDS } from './commandRegistry';
import { CLASS_LABEL, coverageRows } from './coverage';

/** More than this many hits are counted, not listed: the search results of runs and assets follow them. */
export const MAX_COMMAND_HITS = 20;

interface Entry {
  command: Command;
  /** Lower case, without the leading `nova `. */
  name: string;
  /** Lower case: everything a word is looked for in. */
  text: string;
}

/** How well an entry fits, 0 the best; null when it does not. */
function rank({ name, text }: Entry, typed: string, words: readonly string[]): number | null {
  if (name === typed) return 0;
  if (name.startsWith(typed)) return 1;
  // A pasted line: the command, then its arguments.
  if (typed.startsWith(`${name} `)) return 2;
  if (words.every((word) => name.includes(word))) return 3;
  if (text.includes(typed)) return 4;
  return words.every((word) => text.includes(word)) ? 5 : null;
}

export function createCommandIndex(
  openTab: (tab: Tab) => void,
  openForm: (command: string) => void,
): (query: string) => CommandHits {
  const descriptions = new Map(COMMANDS.map((c) => [c.name, c.description]));
  const entries = coverageRows().map(({ command, cls, tab, tabLabel, reason }): Entry => {
    const description = descriptions.get(command) ?? '';
    return {
      command: {
        id: `cmd:${command}`,
        label: command,
        place: tabLabel ? `${CLASS_LABEL.screen}: ${tabLabel}` : CLASS_LABEL[cls],
        description,
        reason,
        // The form of a CLI-only command writes the line to copy.
        // The `nova session` commands on a screen are in a view inside their tab.
        run: () => (!tab ? openForm(command)
          : command.startsWith('nova session ') ? openSessionsView(openTab) : openTab(tab)),
      },
      name: command.replace(/^nova /, '').toLowerCase(),
      text: `${command} ${description} ${reason ?? ''}`.toLowerCase().replace(/\s+/g, ' '),
    };
  });

  return (query) => {
    const line = query.trim().toLowerCase().replace(/\s+/g, ' ');
    if (line.length < 2) return { items: [], total: 0 };
    const typed = line.replace(/^nova /, '');
    const words = typed.split(' ');
    const hits = entries
      .map((entry) => ({ entry, score: rank(entry, typed, words) }))
      .filter((hit): hit is { entry: Entry; score: number } => hit.score !== null)
      // Of two commands a pasted line starts with, the longer is the one meant.
      .sort((a, b) => a.score - b.score || (a.score === 2 ? b.entry.name.length - a.entry.name.length : 0));
    return { items: hits.slice(0, MAX_COMMAND_HITS).map((hit) => hit.entry.command), total: hits.length };
  };
}
