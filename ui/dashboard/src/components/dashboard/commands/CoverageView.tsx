/**
 * Coverage view of the Commands tab: one row per `nova` command with its place
 * in the dashboard. The class is a word, never a colour: a class is not a result.
 */
import { useMemo, type MouseEvent } from 'react';
import Input from '../../ui/primitives/Input';
import SegmentedControl, { type Segment } from '../../ui/primitives/SegmentedControl';
import Select from '../../ui/primitives/Select';
import { useUrlState } from '../../../lib/useUrlState';
import { COMMANDS } from './commandRegistry';
import {
  CLASS_LABEL,
  RUNS_NOTE,
  coverageCounts,
  coverageFamilies,
  coverageRows,
  filterCoverage,
  type ClassFilter,
  type CoverageRow,
} from './coverage';

const CLASS_FILTERS: readonly ClassFilter[] = ['all', 'screen', 'form', 'cli', 'unclassified'];

/** Commands that have a form in the Commands tab. */
const FORM_NAMES = new Set(COMMANDS.map((cmd) => cmd.name));

function asClassFilter(value: string): ClassFilter {
  return (CLASS_FILTERS as readonly string[]).includes(value) ? (value as ClassFilter) : 'all';
}

/** Open another tab in place. A modified click (new tab, new window) stays a plain link. */
function openTabInPlace(event: MouseEvent<HTMLAnchorElement>, href: string): void {
  if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
    return;
  }
  event.preventDefault();
  window.history.pushState({}, '', `${window.location.pathname}${href}`);
  // The app follows the address on popstate; a pushState alone does not tell it.
  window.dispatchEvent(new PopStateEvent('popstate'));
}

function Place({ row, onOpenForm }: { row: CoverageRow; onOpenForm: (command: string) => void }) {
  const action =
    'text-xs text-[var(--color-accent)] underline underline-offset-2 hover:text-[var(--color-accent-hover)] ' +
    'focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--color-accent)] rounded-sm';
  if (row.cls === 'screen' && row.tab && row.tabLabel) {
    const href = `?tab=${row.tab}`;
    return (
      <a href={href} onClick={(event) => openTabInPlace(event, href)} className={action}>
        Open {row.tabLabel}
      </a>
    );
  }
  if (row.cls === 'form') {
    return (
      <button
        type="button"
        onClick={() => onOpenForm(row.command)}
        aria-label={`Open form for ${row.command}`}
        className={action}
      >
        Open form
      </button>
    );
  }
  if (row.cls === 'cli') {
    // A CLI-only command still has a form that builds it; the dashboard never runs it.
    return (
      <span className="text-xs text-[var(--color-text-muted)]">
        {row.reason ?? 'No reason is recorded.'}
        {FORM_NAMES.has(row.command) && (
          <>
            {' '}
            <button
              type="button"
              onClick={() => onOpenForm(row.command)}
              aria-label={`Open form for ${row.command}`}
              className={action}
            >
              Open form
            </button>
          </>
        )}
      </span>
    );
  }
  return <span className="text-xs text-[var(--color-text-muted)]">This command has no class yet.</span>;
}

export default function CoverageView({ onOpenForm }: { onOpenForm: (command: string) => void }) {
  const [clsParam, setCls] = useUrlState('cov', 'all', { push: true });
  const [family, setFamily] = useUrlState('covfam', '', { push: true });
  const [query, setQuery] = useUrlState('covq', '');
  const cls = asClassFilter(clsParam);

  const rows = useMemo(() => coverageRows(), []);
  const counts = useMemo(() => coverageCounts(rows), [rows]);
  const families = useMemo(() => coverageFamilies(rows), [rows]);
  const shown = useMemo(() => filterCoverage(rows, { cls, family, q: query }), [rows, cls, family, query]);

  const segments: Segment<ClassFilter>[] = [
    { value: 'all', label: 'All', meta: rows.length },
    { value: 'screen', label: CLASS_LABEL.screen, meta: counts.screen },
    { value: 'form', label: 'Form', meta: counts.form },
    { value: 'cli', label: CLASS_LABEL.cli, meta: counts.cli },
  ];
  // Shown only when the parity file has a command without a class, so the gap is visible.
  if (counts.unclassified > 0) {
    segments.push({ value: 'unclassified', label: CLASS_LABEL.unclassified, meta: counts.unclassified });
  }

  const showAll = () => {
    setCls('all');
    setFamily('');
    setQuery('');
  };

  const cell = 'max-sm:block px-4 py-2 max-sm:px-0 max-sm:py-0.5 align-top';

  return (
    <section aria-labelledby="coverage-heading" className="sm:flex-1 sm:min-h-0 min-w-0 overflow-y-auto p-6 space-y-4">
      <div>
        <h2 id="coverage-heading" className="text-base font-semibold text-[var(--color-text)]">
          Where each command lives in the dashboard
        </h2>
        <p className="mt-1 text-sm text-[var(--color-text)]">
          {rows.length} commands: {counts.screen} on a screen, {counts.form} as a form, {counts.cli} CLI only.
        </p>
        <p className="mt-1 text-sm text-[var(--color-text-muted)] max-w-[70ch]">
          A command on a screen has its own view. A form builds the command for you to copy and run in a
          terminal. A CLI-only command cannot run from a browser; the row says why.
        </p>
      </div>

      <div className="flex flex-wrap items-center gap-3">
        <SegmentedControl<ClassFilter>
          radio
          aria-label="Show commands by their place"
          className="max-sm:flex-wrap"
          segments={segments}
          value={cls}
          onChange={setCls}
        />
        <label className="flex items-center gap-2 text-xs text-[var(--color-text-muted)]">
          Family
          <Select value={family} onChange={(event) => setFamily(event.target.value)} className="w-40">
            <option value="">All families</option>
            {families.map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </Select>
        </label>
        <Input
          type="search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="Filter commands"
          aria-label="Filter commands"
          className="w-56 max-w-full font-mono"
        />
      </div>

      <p role="status" className="text-xs text-[var(--color-text-muted)]">
        Showing {shown.length} of {rows.length} commands.
      </p>

      {shown.length === 0 ? (
        <div className="rounded-lg border border-[var(--color-border)] p-4 text-sm text-[var(--color-text-muted)]">
          No command matches these filters.{' '}
          <button
            type="button"
            onClick={showAll}
            className="text-[var(--color-accent)] underline underline-offset-2"
          >
            Show all commands
          </button>
        </div>
      ) : (
        // Below `sm` each row is a small block. The roles keep it a table for a screen reader.
        <table
          role="table"
          aria-labelledby="coverage-heading"
          className="w-full max-sm:block text-left border-collapse"
        >
          <thead role="rowgroup" className="max-sm:sr-only">
            <tr role="row" className="border-b border-[var(--color-border-strong)] text-xs text-[var(--color-text-muted)]">
              <th role="columnheader" scope="col" className="px-4 py-2 font-medium">Command</th>
              <th role="columnheader" scope="col" className="px-4 py-2 font-medium">Family</th>
              <th role="columnheader" scope="col" className="px-4 py-2 font-medium">In the dashboard</th>
              <th role="columnheader" scope="col" className="px-4 py-2 font-medium">Where, or why not</th>
            </tr>
          </thead>
          <tbody role="rowgroup" className="max-sm:block">
            {shown.map((row) => (
              <tr
                key={row.command}
                role="row"
                className="max-sm:block max-sm:py-2 border-b border-[var(--color-border)]"
              >
                <th role="rowheader" scope="row" className={`${cell} font-mono text-xs font-medium text-[var(--color-text)]`}>
                  {row.command}
                </th>
                <td role="cell" className={`${cell} max-sm:hidden font-mono text-xs text-[var(--color-text-muted)]`}>
                  {row.family}
                </td>
                <td role="cell" className={`${cell} text-xs text-[var(--color-text)] sm:whitespace-nowrap`}>
                  {CLASS_LABEL[row.cls]}
                  {row.runs && (
                    <span className="block text-2xs text-[var(--color-text-faint)] sm:whitespace-normal sm:max-w-[30ch]">{RUNS_NOTE}</span>
                  )}
                </td>
                <td role="cell" className={`${cell} text-xs sm:max-w-[48ch]`}>
                  <Place row={row} onOpenForm={onOpenForm} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
