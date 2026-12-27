/**
 * Where each `nova` command lives in the dashboard: on a screen, as a form that
 * builds the command to copy, or only in the CLI, with the reason.
 *
 * The source is `commandParity.json`, the file a Python guard keeps in step with
 * the CLI (tests/serve/test_command_parity_classification.py). Nothing here is a
 * second list: a command the file does not class is shown as "Not classified".
 */
import parity from 'virtual:command-parity';
import readOperations from './consoleReadOperations.json';
import uploadOperations from './consoleUploadOperations.json';
import { NAV_GROUPS, type Tab } from '../../../lib/tabRegistry';

export type CoverageClass = 'screen' | 'form' | 'cli' | 'unclassified';
export type ClassFilter = CoverageClass | 'all';

/** The words a user reads. The parity file's own names never reach the page. */
export const CLASS_LABEL: Record<CoverageClass, string> = {
  screen: 'On a screen',
  form: 'Form: copy the command',
  cli: 'CLI only',
  unclassified: 'Not classified',
};

/** Said in the row of a form command that a server can also run. */
export const RUNS_NOTE = 'Runs on a server started with --console-read (experimental)';

/** The commands of the read and upload tables: the forms that offer Run when the server serves them. */
const RUN_COMMANDS: ReadonlySet<string> = new Set([
  ...Object.keys(readOperations),
  ...Object.keys(uploadOperations),
]);

const STATUS_CLASS: Record<string, CoverageClass> = {
  'real-panel': 'screen',
  'builder-only': 'form',
  'cli-only': 'cli',
};

interface ParityEntry {
  status: string;
  tab?: string;
  reason?: string;
}

export interface CoverageRow {
  /** The full command, for example `nova seal init`. */
  command: string;
  /** First word after `nova`. */
  family: string;
  cls: CoverageClass;
  /** The tab a command on a screen lives in, when the file names an existing one. */
  tab?: Tab;
  tabLabel?: string;
  /** Why a CLI-only command cannot be in the dashboard. */
  reason?: string;
  /** A form whose command a server can also run and show the result of. */
  runs?: boolean;
}

const TAB_LABEL = new Map<string, string>(
  NAV_GROUPS.flatMap((group) => group.items.map((item) => [item.id, item.label] as const)),
);

export function familyOf(command: string): string {
  return command.split(' ')[1] ?? command;
}

export function coverageRows(
  source: Record<string, ParityEntry> = parity,
  runCommands: ReadonlySet<string> = RUN_COMMANDS,
): CoverageRow[] {
  return Object.entries(source)
    .map(([command, entry]): CoverageRow => {
      const cls = STATUS_CLASS[entry.status] ?? 'unclassified';
      const tabLabel = cls === 'screen' && entry.tab ? TAB_LABEL.get(entry.tab) : undefined;
      return {
        command,
        family: familyOf(command),
        cls,
        tab: tabLabel ? (entry.tab as Tab) : undefined,
        tabLabel,
        reason: cls === 'cli' ? entry.reason : undefined,
        runs: cls === 'form' && runCommands.has(command) ? true : undefined,
      };
    })
    .sort((a, b) => a.command.localeCompare(b.command));
}

export function coverageCounts(rows: readonly CoverageRow[]): Record<CoverageClass, number> {
  const counts: Record<CoverageClass, number> = { screen: 0, form: 0, cli: 0, unclassified: 0 };
  for (const row of rows) counts[row.cls] += 1;
  return counts;
}

export function coverageFamilies(rows: readonly CoverageRow[]): string[] {
  return [...new Set(rows.map((row) => row.family))].sort((a, b) => a.localeCompare(b));
}

export interface CoverageFilter {
  cls: ClassFilter;
  family: string;
  q: string;
}

/** Every word of `q` must be in the command, its place or its reason. */
export function filterCoverage(rows: readonly CoverageRow[], filter: CoverageFilter): CoverageRow[] {
  const words = filter.q.toLowerCase().split(/\s+/).filter(Boolean);
  return rows.filter((row) => {
    if (filter.cls !== 'all' && row.cls !== filter.cls) return false;
    if (filter.family && row.family !== filter.family) return false;
    if (words.length === 0) return true;
    const hay = `${row.command} ${CLASS_LABEL[row.cls]} ${row.tabLabel ?? ''} ${row.reason ?? ''} ${row.runs ? RUNS_NOTE : ''}`.toLowerCase();
    return words.every((word) => hay.includes(word));
  });
}
