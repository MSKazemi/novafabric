// Serves commandParity.json to the dashboard as `virtual:command-parity`, packed: the
// file repeats the same status, tab and reason for hundreds of commands, and carries an
// `api` route and a `limited` note that no screen reads. The file itself stays the source
// that people edit and that the Python guard reads. A screen that starts to show one of
// the two has to add it to the packed table here.
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const ID = 'virtual:command-parity';
const PREFIX = 'nova ';

/** *value* as a literal in generated source: angle brackets and line separators are written as escapes. */
const literal = (value) =>
  JSON.stringify(value).replace(/[<>\u2028\u2029]/g, (c) => `\\u${c.charCodeAt(0).toString(16).padStart(4, '0')}`);

/** The module's source for the parity object *parity*. */
export function packCommandParity(parity) {
  const groups = new Map();
  for (const [command, { status, tab, reason, api: _api, limited: _limited, ...unknown }] of Object.entries(parity)) {
    if (Object.keys(unknown).length > 0) {
      throw new Error(`commandParity.json: ${command} has a field the dashboard build does not know: ${Object.keys(unknown)}`);
    }
    if (!command.startsWith(PREFIX) || command.includes('|')) {
      throw new Error(`commandParity.json: a command starts with "nova " and has no "|": ${command}`);
    }
    const key = JSON.stringify([status, tab ?? 0, reason ?? 0]);
    groups.set(key, [...(groups.get(key) ?? []), command.slice(PREFIX.length)]);
  }
  const packed = [...groups].map(([key, names]) => [...JSON.parse(key), names.join('|')]);
  return [
    `const groups = ${literal(packed)};`,
    'export default Object.fromEntries(groups.flatMap(([status, tab, reason, names]) =>',
    `  names.split('|').map((name) => [${literal(PREFIX)} + name, { status, tab: tab || undefined, reason: reason || undefined }])));`,
  ].join('\n');
}

export function commandParity() {
  // Resolved on load, not on import: a test imports astro.config.mjs where this module's URL is not a file.
  const source = () => fileURLToPath(new URL('../src/components/dashboard/commands/commandParity.json', import.meta.url));
  return {
    name: 'nova-command-parity',
    resolveId: (id) => (id === ID ? `\0${ID}` : null),
    load(id) {
      if (id !== `\0${ID}`) return null;
      const path = source();
      this.addWatchFile(path);
      return packCommandParity(JSON.parse(readFileSync(path, 'utf8')));
    },
  };
}
