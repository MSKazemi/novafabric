// The short form in which generatedCommands.ts stores the CLI, and its expansion.
//
// The generated list is one of the largest things the dashboard ships, and most of a
// full CommandDef repeats itself: the id is the name with dashes, an option's label is
// its flag, its key is the flag without `--`. Only what cannot be derived is stored.
// ui/dashboard/scripts/gen-command-registry.py writes this form and refuses to write a
// command it would not restore exactly; keep `expand_command` there equal to this file.
import type { CommandDef, CommandField, FieldType, Journey } from './commandRegistry';

/** What a field states beyond its name and hint; `type` is absent for a text field. */
export interface CompactExtra {
  type?: Exclude<FieldType, 'text'>;
  required?: true;
  argv?: true;
  /** A repeatable option: the form takes one value per line and writes the flag for each. */
  multiple?: true;
  defaultValue?: string;
  options?: readonly string[];
  offFlag?: string;
}

/** `--flag` for an option, the bare name for a positional; '' for the stock hint. */
export type CompactField = readonly [name: string, hint: string, extra?: CompactExtra];

/** The name is without its leading `nova `. */
export type CompactCommand = readonly [
  name: string,
  journey: Journey,
  description: string,
  fields: readonly CompactField[],
];

/** The values of a repeatable field: one per line, blank lines left out. */
export function linesOf(value: string): string[] {
  return value.split('\n').filter((line) => line.trim() !== '');
}

/** `clash`: an option has the name of this argument, and a form holds one value per key. */
function expandField([name, hint, extra]: CompactField, clash: boolean): CommandField {
  const positional = !name.startsWith('--');
  const own = positional
    ? { key: clash ? `${name}-argument` : name, hint: hint || `Positional argument <${name.replaceAll('-', '_')}>.`, positional: true }
    : { key: name.slice(2), hint: hint || `Option ${name}.`, flag: name };
  return { label: name, type: 'text', ...own, ...extra } as CommandField;
}

export function expandCommands(
  commands: readonly CompactCommand[],
  shared: { docsPath: string },
): readonly CommandDef[] {
  return commands.map(([rest, journey, description, fields]) => {
    const name = `nova ${rest}`;
    const options = new Set(fields.map(([field]) => field));
    return {
      id: name.replaceAll(' ', '-'),
      name,
      journey,
      description,
      fields: fields.map((f) => expandField(f, options.has(`--${f[0]}`))),
      docsPath: shared.docsPath,
      generated: true,
    };
  });
}
