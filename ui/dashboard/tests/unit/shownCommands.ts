/** Reads the `nova` command lines a source file shows, from its syntax tree. */
import { join } from 'node:path';
import { parseAst } from 'vite';
import { COMMANDS } from '@/components/dashboard/commands/commandRegistry';

export const SRC = join(__dirname, '../../src');
export type Node = { type: string; [key: string]: unknown };
const isNode = (v: unknown): v is Node => typeof v === 'object' && v !== null && typeof (v as Node).type === 'string';

export function children(n: Node): Node[] {
  return Object.values(n).flatMap((v) => (Array.isArray(v) ? v.filter(isNode) : isNode(v) ? [v] : []));
}

/** Text of an expression; ‹value› for what is only known at run time. */
function textOf(n: Node): string {
  if (n.type === 'Literal') return String(n.value);
  if (n.type === 'TemplateLiteral') {
    const quasis = n.quasis as Array<{ value: { cooked: string } }>;
    const inner = n.expressions as Node[];
    return quasis.map((q, i) => q.value.cooked + (i < inner.length ? textOf(inner[i]) : '')).join('');
  }
  if (n.type === 'BinaryExpression' && n.operator === '+') return textOf(n.left as Node) + textOf(n.right as Node);
  return '‹value›';
}

/** Every string literal under a node. */
function literals(n: Node): string[] {
  if (n.type === 'Literal') return typeof n.value === 'string' ? [n.value] : [];
  if (n.type === 'TemplateLiteral') return [textOf(n)];
  return children(n).flatMap(literals);
}

/** The command lines of a source file, as far as its text gives them. */
export function lines(source: string, lang: 'ts' | 'tsx'): string[] {
  const found: string[] = [];
  const add = (text: string) => {
    for (const m of text.matchAll(/(?<![\w./-])nova [a-z][^\n`;|]*/g)) found.push(m[0]);
  };
  const walk = (n: Node) => {
    if (n.type === 'CallExpression' && (n.callee as Node).type === 'Identifier' && (n.callee as { name: string }).name === 'novaCommand') {
      // The command is the first argument, its options the literals of the second.
      const [name, rest] = n.arguments as Node[];
      const flags = rest ? literals(rest).filter((t) => t.startsWith('--')) : [];
      for (const command of literals(name)) add([command, ...flags].join(' '));
      for (const arg of n.arguments as Node[]) children(arg).forEach(walk);
      return;
    }
    if (n.type === 'Literal' && typeof n.value === 'string') add(n.value);
    else if (n.type === 'TemplateLiteral') add(textOf(n));
    else if (n.type === 'JSXElement' || n.type === 'JSXFragment') {
      add((n.children as Node[]).map((c) => (c.type === 'JSXText' ? String(c.value) : c.type === 'JSXExpressionContainer' && isNode(c.expression) ? textOf(c.expression) : '\n')).join('').replace(/\s+/g, ' '));
    }
    children(n).forEach(walk);
  };
  walk(parseAst(source, { lang }) as unknown as Node);
  return found;
}

const BY_NAME = new Map(COMMANDS.map((c) => [c.name, c]));
/** Command groups, at any depth: `nova seal`, `nova kg alias`. */
const GROUPS = new Set(COMMANDS.flatMap((c) => {
  const words = c.name.split(' ');
  return words.slice(1, -1).map((_, i) => words.slice(0, i + 2).join(' '));
}));
/** Sentences that begin like a command line and are not one. */
const PROSE = [
  /^nova commands?\b/, // "No nova command writes this chain", "nova commands could not be loaded"
  /^nova db commands\b/,
  /^nova server that uses\b/,
  /^nova export-\*/,
  /^nova view "‹value›"/, // "What nova view "x" stores"
];

/** The options a shown line gives its command. */
function shownOptions(command: (typeof COMMANDS)[number], words: string[]): string[] {
  const flag = (word: string) => /^\[?(--[a-z][a-z0-9-]*)/.exec(word)?.[1];
  // A command that hands the rest to a workload reads options only before it.
  if (!command.fields.some((f) => f.argv)) return words.map(flag).filter((f): f is string => !!f);
  const toggles = new Set(command.fields.filter((f) => f.type === 'toggle').map((f) => f.flag ?? `--${f.key}`));
  const found: string[] = [];
  for (let i = 0; i < words.length; i += 1) {
    const name = flag(words[i]);
    if (!name) break;
    found.push(name);
    if (!toggles.has(name) && !words[i].includes('=')) i += 1;
  }
  return found;
}

function takes(command: (typeof COMMANDS)[number]): Set<string> {
  return new Set(['--help', ...command.fields.flatMap((f) => [
    ...(f.positional ? [] : [f.flag ?? `--${f.key}`]),
    ...('offFlag' in f && f.offFlag ? [f.offFlag] : []),
    ...(f.runnerOption ? ['--runner-option'] : []),
  ])]);
}

/** The command a shown line names, or null. */
export function commandOf(line: string): string | null {
  const words = line.split(/\s+/).map((w) => w.replace(/[.,:)"]+$/, ''));
  for (let at = words.length; at > 1; at -= 1) {
    const name = words.slice(0, at).join(' ');
    if (BY_NAME.has(name)) return name;
  }
  return null;
}

/** What is wrong with one shown line, or null. */
export function fault(line: string): string | null {
  if (PROSE.some((p) => p.test(line))) return null;
  // The command ends where its sentence does.
  const words = line.split(/\. |\s+[—–]\s+|’/)[0].trim().split(/\s+/).map((w, i) => (i < 4 ? w.replace(/[.,:)"]+$/, '') : w));
  for (let at = words.length; at > 1; at -= 1) {
    const name = words.slice(0, at).join(' ');
    const command = BY_NAME.get(name);
    if (command) {
      // Such a command exits with an error and does nothing.
      if (command.description.startsWith('NOT IMPLEMENTED')) return `${name} is not implemented`;
      const options = takes(command);
      const unknown = shownOptions(command, words.slice(at)).filter((f) => !options.has(f));
      return unknown.length ? `${name} does not take ${[...new Set(unknown)].join(', ')}` : null;
    }
    if (GROUPS.has(name)) {
      const rest = words.slice(at);
      // Alone, with --help, or naming several of its commands: `list/approve/reject`.
      const listed = rest[0]?.includes('/') && rest[0].split('/').every((sub) => BY_NAME.has(`${name} ${sub}`) || GROUPS.has(`${name} ${sub}`));
      return !rest.length || rest[0] === '--help' || listed ? null : `${name} is a group of commands`;
    }
  }
  return 'no such command';
}
