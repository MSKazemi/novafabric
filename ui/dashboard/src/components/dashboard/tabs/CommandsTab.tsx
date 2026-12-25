import { lazy, Suspense, useEffect } from 'react';
import CommandList from '../commands/CommandList';
import CommandBuilder from '../commands/CommandBuilder';
import { COMMANDS, type CommandDef } from '../commands/commandRegistry';
import SegmentedControl from '../../ui/primitives/SegmentedControl';
import { useUrlState, writeUrlParams } from '../../../lib/useUrlState';

// Its own chunk: the coverage table carries the whole parity file.
const CoverageView = lazy(() => import('../commands/CoverageView'));

type View = 'forms' | 'coverage';
const VIEWS = [
  { value: 'forms', label: 'Forms' },
  { value: 'coverage', label: 'Coverage' },
] as const;

export default function CommandsTab() {
  // eslint-disable-next-line @typescript-eslint/no-non-null-assertion
  const first = COMMANDS[0]!;
  // In the address, so the command palette can open a form and a form can be linked.
  const [formParam, setForm] = useUrlState('cmd', first.name);
  const selected = COMMANDS.find((c) => c.name === formParam) ?? first;
  const setSelected = (cmd: CommandDef) => setForm(cmd.name);
  const [viewParam, setView] = useUrlState('cmdview', 'forms', { push: true });
  const view: View = viewParam === 'coverage' ? 'coverage' : 'forms';

  // The view and its filters describe this tab: a link to another tab does not carry them.
  useEffect(() => () => {
    if (new URLSearchParams(window.location.search).get('tab') !== 'commands') {
      writeUrlParams({ cmd: null, cmdview: null, cov: null, covfam: null, covq: null }, 'replace');
    }
  }, []);

  const openForm = (command: string) => {
    const cmd = COMMANDS.find((c) => c.name === command);
    if (cmd) setSelected(cmd);
    writeUrlParams({ cov: null, covfam: null, covq: null }, 'replace');
    setView('forms');
  };

  return (
    <div className="flex flex-col sm:h-full sm:overflow-hidden -m-4">
      <div className="shrink-0 border-b border-[var(--color-border)] px-4 py-2">
        <SegmentedControl<View> aria-label="Commands views" segments={VIEWS} value={view} onChange={setView} />
      </div>
      {view === 'coverage' ? (
        <Suspense fallback={<p role="status" className="p-6 text-sm text-[var(--color-text-muted)]">Loading the coverage table…</p>}>
          <CoverageView onOpenForm={openForm} />
        </Suspense>
      ) : (
        // Below `sm` the list stands above the command: side by side left the command one letter per line.
        <div className="flex max-sm:flex-col sm:flex-1 sm:min-h-0 sm:overflow-hidden">
          <CommandList selectedId={selected.id} onSelect={setSelected} />
          <CommandBuilder key={selected.id} cmd={selected} />
        </div>
      )}
    </div>
  );
}
