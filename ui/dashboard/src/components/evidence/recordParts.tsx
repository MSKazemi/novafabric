// The parts every section of "Records of a run" is drawn with.
import type { ReactNode } from 'react';
import { ROW_LIMIT } from '../../lib/mediaProvenance';
import CopyButton from '../ui/CopyButton';
import StatusMark from '../ui/primitives/StatusMark';
import PartNotice from '../ui/PartNotice';

export const Lines = ({ children }: { children: ReactNode }) => <div className="space-y-0.5">{children}</div>;
export const Faint = ({ children }: { children: ReactNode }) => <span className="block text-[var(--color-text-faint)]">{children}</span>;
export const Mono = ({ children }: { children: ReactNode }) => <span className="block font-mono text-[var(--color-text)]">{children}</span>;

/** A digest or a locator, cut for a cell; the rest is in the title. */
export function Short({ value }: { value: string }) {
  return <span title={value}>{value.length > 19 ? `${value.slice(0, 19)}…` : value}</span>;
}

export function CommandLine({ testId, text }: { testId: string; text: string }) {
  return (
    <div className="flex flex-wrap items-start gap-1.5 text-[10px]">
      <code data-testid={testId} className="flex-1 min-w-0 font-mono text-[var(--color-text-muted)] [overflow-wrap:anywhere]">{text}</code>
      <CopyButton text={text} label="Copy command" />
    </div>
  );
}

export const count = (n: number) => n.toLocaleString('en-US');
export const plural = (n: number, one: string, many = `${one}s`) => `${count(n)} ${n === 1 ? one : many}`;
export const note = (text: ReactNode) => <p className="text-[11px] text-[var(--color-text-muted)] max-w-[80ch]">{text}</p>;
export const Heading = ({ children }: { children: ReactNode }) => <h3 className="text-xs font-semibold text-[var(--color-text)]">{children}</h3>;
export const digest = (value: string | null, none: string) =>
  (value === null ? none : <span className="font-mono"><Short value={value} /></span>);

/** What the record holds, in one line, and the boundary line under it. Never a judgement. */
export function Summary({ testId, text, boundary }: { testId: string; text: string; boundary?: string }) {
  return (
    <div className="space-y-1">
      <p data-testid={testId} className="flex items-start gap-2 text-sm font-medium text-[var(--color-text)]">
        <StatusMark tone="neutral" size={12} className="mt-1" />
        <span>{text}</span>
      </p>
      {boundary && note(boundary)}
    </div>
  );
}

/** A record that is there and is not shown. */
export function Unfit({ title, what, children }: { title: string; what: string; children: ReactNode }) {
  return (
    <div className="space-y-1.5">
      <Heading>{title}</Heading>
      <p role="alert" className="text-xs text-[var(--color-status-failure)]">
        The {what} of this run does not fit the record shape, so nothing from it is shown.
      </p>
      {children}
    </div>
  );
}

export const malformed = (what: string) => (
  <p role="alert" className="text-xs text-[var(--color-status-failure)]">
    The {what} block of this run is malformed, so nothing from it is shown.
  </p>
);

/**
 * How a table stacks on a narrow page: a row becomes a block, the first cell first. The class
 * names are written whole so that the style build finds them.
 */
const STACK = {
  sm: {
    table: 'sm:table-fixed', head: 'max-sm:sr-only', row: 'max-sm:block max-sm:py-1.5',
    first: 'max-sm:block max-sm:pb-1 sm:py-1.5 sm:pr-3', cell: 'max-sm:block sm:py-1.5 sm:pr-3', name: 'sm:hidden',
  },
  md: {
    table: 'md:table-fixed', head: 'max-md:sr-only', row: 'max-md:block max-md:py-1.5',
    first: 'max-md:block max-md:pb-1 md:py-1.5 md:pr-3', cell: 'max-md:block md:py-1.5 md:pr-3', name: 'md:hidden',
  },
};

/**
 * One titled list of records. With `named`, a stacked cell says which column it belongs to,
 * for tables whose cells do not say it themselves.
 */
export function RecordTable({ title, columns, rows, total, empty, defects, command, filter, named = false, atLeast = false }: {
  title: string;
  columns: string[];
  /** Every row that may be shown; the first `ROW_LIMIT` are drawn. */
  rows: ReactNode[][];
  total: number;
  empty: string;
  defects: string[];
  command?: ReactNode;
  /** A control that narrows the rows, under the title it belongs to. */
  filter?: ReactNode;
  named?: boolean;
  /** The list was cut before it reached the page, so `total` is a lower bound. */
  atLeast?: boolean;
}) {
  const stack = named ? STACK.md : STACK.sm;
  const shown = rows.slice(0, ROW_LIMIT);
  return (
    <div className="space-y-1.5">
      <h3 className="text-xs font-semibold text-[var(--color-text)]">{title} ({atLeast ? 'at least ' : ''}{total.toLocaleString('en-US')})</h3>
      {filter}
      {shown.length === 0 ? (
        <p className="text-xs text-[var(--color-text-faint)]">{empty}</p>
      ) : (
        // The roles are written out because a cell that is not laid out as one loses its role.
        <table role="table" aria-label={title} className={`w-full text-[11px] text-left ${stack.table}`}>
          <thead className={`text-[var(--color-text-faint)] ${stack.head}`}>
            <tr role="row">
              {columns.map((c) => <th key={c} role="columnheader" scope="col" className="py-1 pr-3 font-medium align-bottom">{c}</th>)}
            </tr>
          </thead>
          <tbody>
            {shown.map(([first, ...cells], i) => (
              <tr key={i} role="row" className={`border-t border-[var(--color-border)] align-top ${stack.row}`}>
                <th role="rowheader" scope="row" className={`font-normal [overflow-wrap:anywhere] ${stack.first}`}>{first}</th>
                {cells.map((cell, c) => (
                  <td key={c} role="cell" className={`[overflow-wrap:anywhere] ${stack.cell}`}>
                    {named && <span aria-hidden="true" className={`text-[var(--color-text-faint)] ${stack.name}`}>{columns[c + 1]}: </span>}
                    {cell}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {total > shown.length && shown.length >= ROW_LIMIT && (
        <PartNotice testId="records-part" shown={`Showing the first ${ROW_LIMIT} of ${atLeast ? 'at least ' : ''}${total.toLocaleString('en-US')}.`}>
          The command below prints all of them.
        </PartNotice>
      )}
      {defects.map((d) => (
        <p key={d} className="text-[10px] text-[var(--color-status-failure)]">{d}</p>
      ))}
      {command}
    </div>
  );
}
