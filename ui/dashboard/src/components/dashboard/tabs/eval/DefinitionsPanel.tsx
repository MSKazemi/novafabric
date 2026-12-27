/**
 * Score definitions: the newest version of each (`nova eval score config list`), all
 * versions of one (`config show`) and one by name, version or digest (`config get`).
 */
import { useCallback, useEffect, useState } from 'react';
import { Button } from '../../../ui/primitives';
import DataTable, { type Column } from '../../../ui/DataTable';
import EmptyState from '../../../ui/EmptyState';
import PartNotice from '../../../ui/PartNotice';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import { cellText } from '../../commands/resultShape';
import { readOperationOf } from '../../commands/consoleRead';
import ResultView from '../../commands/ResultView';
import { HEADING, INPUT, LABEL, MUTED, PANEL, ReadFailed, Reading, useRead } from './reads';

interface Definition {
  name?: string;
  version?: number;
  value_type?: string;
  description?: string;
}

const COLUMNS: Column<Definition>[] = [
  { key: 'name', header: 'Name', sortValue: (d) => d.name ?? '', render: (d) => <span className="truncate font-mono" title={d.name}>{d.name}</span> },
  { key: 'version', header: 'Version', className: 'w-20', render: (d) => cellText(d.version) },
  { key: 'value_type', header: 'Type', className: 'w-28', render: (d) => d.value_type ?? '' },
  { key: 'description', header: 'Description', className: 'flex-[2]', render: (d) => <span className="truncate" title={d.description}>{d.description}</span> },
];

export default function DefinitionsPanel() {
  const list = useRead();
  const one = useRead();
  const [ref, setRef] = useState('');
  const [command, setCommand] = useState('nova eval score config get');

  const load = useCallback(() => list.run('eval-score-config-list', {}), [list.run]);
  useEffect(load, [load]);

  const look = (name: string, params: Record<string, string>) => {
    setCommand(name);
    one.run(readOperationOf(name).slug, params);
  };

  const outcome = list.outcome;
  const rows = outcome?.state === 'done' && Array.isArray(outcome.answer.result) ? (outcome.answer.result as Definition[]) : [];

  return (
    <section aria-label="Score definitions" className={PANEL}>
      <h3 className={HEADING}>Score definitions</h3>
      {outcome?.state === 'loading' && <Reading>Reading the definitions…</Reading>}
      {outcome && !['loading', 'done', 'cancelled'].includes(outcome.state) && (
        <ReadFailed what="the score definitions" outcome={outcome as Parameters<typeof ReadFailed>[0]['outcome']} onRetry={load} />
      )}
      {outcome?.state === 'done' && outcome.answer.truncated && (
        <PartNotice testId="definitions-part" shown={rows.length ? 'The server cut this list.' : 'Partial:'}>
          {rows.length ? 'It is not complete.' : 'the server cut this list and sent no definition.'} Run the command in a terminal for all of it.
        </PartNotice>
      )}
      {outcome?.state === 'done' &&
        (rows.length === 0 ? (
          // A cut list proves nothing about what it left out: no "none yet" then.
          !outcome.answer.truncated && <EmptyState message="No score definitions yet." cliCommand="nova eval score config add" />
        ) : (
          <DataTable
            label="Score definitions"
            columns={COLUMNS}
            rows={rows}
            rowKey={(d, index) => d.name ?? String(index)}
            minWidth={620}
            maxHeight={240}
            rowActions={(d) => (
              <Button size="sm" variant="ghost" aria-label={`Versions of ${d.name}`} onClick={() => look('nova eval score config show', { name: d.name ?? '' })}>
                Versions
              </Button>
            )}
          />
        ))}
      <form
        className="flex flex-wrap items-end gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          if (ref.trim()) look('nova eval score config get', { ref: ref.trim() });
        }}
      >
        <label className={`${LABEL} grow basis-64 sm:max-w-md`}>
          Name, name@version or digest
          <input value={ref} onChange={(e) => setRef(e.target.value)} className={`${FIELD_EDGE} ${INPUT}`} />
        </label>
        <Button type="submit" disabled={!ref.trim()}>Show definition</Button>
      </form>
      <ResultView outcome={one.outcome} command={command} onCancel={one.cancel} />
    </section>
  );
}
