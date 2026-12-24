/**
 * Command lines built from the generated CLI registry, for the first-run guides.
 *
 * Pure functions, no IO, and the browser never runs the result. The command, its options
 * and the values of a choice option are looked up in the registry (derived from the Typer
 * app by `ui/dashboard/scripts/gen-command-registry.py`), so a command the CLI no longer
 * has is refused instead of shown.
 */
import { buildCommandString } from '../commands/commandRegistry';
import { GENERATED_COMMANDS } from '../commands/generatedCommands';

/**
 * One command line with every value shell-quoted. `values` is keyed by registry field
 * (`'true'` switches a toggle on). Throws when the registry has no such command, option or
 * choice, or when a required argument is missing.
 */
export function registryCommand(name: string, values: Record<string, string> = {}): string {
  const def = GENERATED_COMMANDS.find((c) => c.name === name);
  if (!def) throw new Error(`The command registry has no ${name}.`);
  for (const [key, value] of Object.entries(values)) {
    const field = def.fields.find((f) => f.key === key);
    if (!field) throw new Error(`The command registry has no ${key} for ${name}.`);
    if (field.type === 'select' && !field.options.includes(value)) {
      throw new Error(`${name} does not accept ${key}=${value}.`);
    }
  }
  const missing = def.fields.find((f) => f.required && !values[f.key]);
  if (missing) throw new Error(`${name} needs ${missing.key}.`);
  // Only the named fields: a registry default is what the CLI does anyway.
  return buildCommandString({ ...def, fields: def.fields.filter((f) => f.key in values) }, values);
}

/**
 * What to do with a captured run. `capsuleDir` is the directory the connected server reads
 * (null when unknown): `nova` looks a bare run id up in its own default directories only, so
 * a server on another directory needs the path. The run ids are plain words to replace, not
 * `<run-id>`, which a shell would read as a redirect.
 */
export function nextStepCommands(capsuleDir: string | null): { inspect: string; compare: string; verify: string } {
  const ref = (id: string) => (capsuleDir ? `${capsuleDir.replace(/\/+$/, '')}/${id}` : id);
  return {
    inspect: registryCommand('nova replay', { capsule: ref('RUN_ID'), mode: 'forensic' }),
    compare: registryCommand('nova diff', { 'ref-a': ref('RUN_A'), 'ref-b': ref('RUN_B') }),
    verify: registryCommand('nova verify', { 'capsule-dir': ref('RUN_ID') }),
  };
}

/** A dashboard link that may only look, for the server already running. */
export const readOnlyLinkCommand = (): string => registryCommand('nova serve', { 'new-link': 'true', scope: 'read' });
