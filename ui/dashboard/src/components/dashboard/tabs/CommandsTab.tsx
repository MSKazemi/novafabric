import { useState } from 'react';
import CommandList from '../commands/CommandList';
import CommandBuilder from '../commands/CommandBuilder';
import { COMMANDS, type CommandDef } from '../commands/commandRegistry';

export default function CommandsTab() {
  // eslint-disable-next-line @typescript-eslint/no-non-null-assertion
  const [selected, setSelected] = useState<CommandDef>(COMMANDS[0]!);

  return (
    // Below `sm` the list stands above the command: side by side left the command one letter per line.
    <div className="flex max-sm:flex-col sm:h-full sm:overflow-hidden -m-4">
      <CommandList selectedId={selected.id} onSelect={setSelected} />
      <CommandBuilder key={selected.id} cmd={selected} />
    </div>
  );
}
