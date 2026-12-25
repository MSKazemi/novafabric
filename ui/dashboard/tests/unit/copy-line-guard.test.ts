// @vitest-environment node
/**
 * A `nova` command line with a value in it is built by `novaCommand` (src/lib/shell.ts),
 * which quotes every value and keeps one that starts with `-` out of the options.
 *
 * This reads the syntax tree of every source file and refuses a line put together by hand:
 * a template string, JSX text, a `+` or an array that starts a `nova` command and then
 * takes a value. It also refuses a `<gap>` with more of the command after it, unless it is
 * quoted: a shell reads the `>` as a redirection to the next word. It does not follow variables (`const base = 'nova x'; base + id`) and
 * does not see a line the server sends.
 */
import { readdirSync, readFileSync } from 'node:fs';
import { join, relative } from 'node:path';
import { parseAst } from 'vite';
import { describe, expect, it } from 'vitest';

const SRC = join(__dirname, '../../src');

/** Not a command line to copy, or safe by its own rule: file and the start of the text. */
const ALLOWED: ReadonlyArray<[file: string, text: string]> = [
  // The registry's own command names, from the generated list.
  ['components/dashboard/commands/compactCommands.ts', 'nova ‹value›'],
  // Quotes every word and writes `--` before the workload itself.
  ['components/dashboard/onboarding/captureCommand.ts', 'nova capture ‹value›'],
  // The flag comes from the constant table in the same file.
  ['lib/featureGate.ts', 'nova serve --experimental ‹value›'],
  // Sentences that name a command and then a value.
  ['lib/featureGate.ts', 'nova serve option that mounts this view (‹value›'],
  ['components/dashboard/trust/checks.ts', 'nova verify exits 0, but these checks rest on'],
  ['components/dashboard/trust/checks.ts', 'nova verify --json: ‹value›'],
  ['components/dashboard/trust/checks.ts', 'nova export-evidence (--json is for capsule directories): ‹value›'],
  ['components/dashboard/tabs/runs/CaptureIncomplete.tsx', 'nova validate fails it.‹value›'],
  ['components/dashboard/tabs/runs/RunsSavedViewsBar.tsx', 'nova view "‹value›'],
  ['components/dashboard/tabs/runs/actionMeta.ts', 'nova replay --dry-run for that. ‹value›'],
];

const VALUE = '‹value›';
/** Ends a run of text: another element, or something that is not a word of the command. */
const BREAK = '\n\u0000\n';
const HAND_MADE = new RegExp(`(?:^|[^\\w.\\-/])(nova (?:[a-z][^\`\\u0000]*?)?${VALUE})`);

type Node = { type: string; [key: string]: unknown };
const isNode = (v: unknown): v is Node => typeof v === 'object' && v !== null && typeof (v as Node).type === 'string';

/** The text of an expression, with ‹value› for what is only known at run time. */
function textOf(n: Node): string {
  if (n.type === 'Literal') return String(n.value);
  if (n.type === 'TemplateLiteral') {
    const quasis = n.quasis as Array<{ value: { cooked: string } }>;
    const inner = n.expressions as Node[];
    return quasis.map((q, i) => q.value.cooked + (i < inner.length ? textOf(inner[i]) : '')).join('');
  }
  if (n.type === 'BinaryExpression' && n.operator === '+') return textOf(n.left as Node) + textOf(n.right as Node);
  return VALUE;
}

const decoded = (text: string) => text.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&apos;/g, "'").replace(/&quot;/g, '"').replace(/&amp;/g, '&');

function jsxText(children: Node[]): string {
  return children
    .map((c) => {
      if (c.type === 'JSXText') return decoded(String(c.value));
      if (c.type !== 'JSXExpressionContainer') return BREAK;
      const e = c.expression as Node;
      return e.type === 'JSXEmptyExpression' ? '' : textOf(e);
    })
    .join('')
    .replace(/[ \t\r\n]+/g, ' ');
}

/** A gap that is not quoted, and more of the command after it. */
const LOOSE_GAP = /(?:^|[^\w.\-/])(nova [a-z][^`\n\u0000]*?(?<!')<[^<>`\n]+>(?!'|[.,;:)"\]]*(?:\s*$|[`\n]))[^`\n\u0000]*)/;

const handMade = (code: string) => scan(code, HAND_MADE);
const looseGaps = (code: string) => [...new Set(scan(code, LOOSE_GAP))];

function scan(code: string, pattern: RegExp): string[] {
  const found: string[] = [];
  const check = (text: string) => {
    const hit = pattern.exec(text);
    if (hit) found.push(hit[1]);
  };
  const visit = (n: Node) => {
    let whole = false;
    if (pattern === LOOSE_GAP && n.type === 'Literal' && typeof n.value === 'string') check(n.value);
    if (n.type === 'TemplateLiteral' || (n.type === 'BinaryExpression' && n.operator === '+')) {
      check(textOf(n));
      whole = n.type === 'BinaryExpression';
    } else if (n.type === 'JSXElement' || n.type === 'JSXFragment') {
      check(jsxText(n.children as Node[]));
    } else if (n.type === 'ArrayExpression') {
      const words = (n.elements as Array<Node | null>).filter(isNode);
      const start = words.findIndex((w) => w.type === 'Literal' && w.value === 'nova');
      if (start >= 0) check(words.slice(start).map(textOf).join(' '));
    } else if (n.type === 'CallExpression' && (n.callee as Node).name === 'novaCommand') {
      const name = (n.arguments as Node[])[0];
      if (name?.type !== 'Literal') found.push('novaCommand with a name that is not written out');
    }
    for (const value of Object.values(n)) {
      if (whole && (value === n.left || value === n.right) && (value as Node).type === 'BinaryExpression') {
        // Part of the text already checked: look only for lines inside its operands.
        for (const side of [(value as Node).left, (value as Node).right]) if (isNode(side)) visit(side);
      } else if (Array.isArray(value)) value.filter(isNode).forEach(visit);
      else if (isNode(value)) visit(value);
    }
  };
  visit(parseAst(code, { lang: 'tsx' }) as unknown as Node);
  return found;
}

const files = readdirSync(SRC, { recursive: true, encoding: 'utf8' })
  .filter((f) => /\.tsx?$/.test(f) && !f.endsWith('.d.ts'))
  .map((f) => join(SRC, f));

describe('a nova command line with a value in it', () => {
  it('is built by novaCommand everywhere in the dashboard', () => {
    const used = new Set<string>();
    const offenders = files.flatMap((path) => {
      const file = relative(SRC, path);
      return handMade(readFileSync(path, 'utf8')).flatMap((text) => {
        const allowed = ALLOWED.find(([f, start]) => f === file && text.startsWith(start));
        if (allowed) used.add(allowed.join());
        return allowed ? [] : [`${file}: ${text}`];
      });
    });
    expect(offenders).toEqual([]);
    expect(files.length).toBeGreaterThan(100);
    expect(ALLOWED.filter((entry) => !used.has(entry.join())), 'no longer needed in ALLOWED').toEqual([]);
  }, 60_000);

  it('has no unquoted gap before another word, which a shell reads as a redirection', () => {
    const offenders = files.flatMap((path) => looseGaps(readFileSync(path, 'utf8')).map((text) => `${relative(SRC, path)}: ${text}`));
    // Not parsed: each line of a page as it is written.
    const pages = readdirSync(SRC, { recursive: true, encoding: 'utf8' }).filter((f) => f.endsWith('.astro'));
    for (const page of pages) {
      const hits = decoded(readFileSync(join(SRC, page), 'utf8')).split(/[\n"]/).map((line) => LOOSE_GAP.exec(line.replace(/<\/?(?:code|span)\b[^>]*>/g, ''))?.[1]);
      offenders.push(...hits.filter((hit) => hit).map((hit) => `${page}: ${hit}`));
    }
    expect(offenders).toEqual([]);
    expect(pages.length).toBeGreaterThan(5);
  }, 60_000);

  it.each([
    "const a = 'nova verify <dir> --json';",
    'const a = `nova diff <a> ${b}`;',
    'const a = <Row cmd="nova migrate <source> --output <output>" />;',
    'const a = <code>nova hold create &lt;registry&gt; --reason …</code>;',
    "const a = 'nova verify <bundle>.zip';",
  ])('is found with a loose gap: %s', (code) => {
    expect(looseGaps(code)).toHaveLength(1);
  });

  it.each([
    "const a = 'nova diff --json <run-b>';",
    'const a = "nova verify \'<dir>\' --json";',
    'const a = "run `nova verify <dir>` first";',
    'const a = <p>Run <code>nova verify &lt;dir&gt;</code> first.</p>;',
    "const a = 'Run nova verify <dir>.';",
  ])('is not claimed as a loose gap: %s', (code) => {
    expect(looseGaps(code)).toEqual([]);
  });

  it.each([
    'const a = `nova verify ${dir} --json`;',
    'const a = `run: nova verify --key "${key}"`;',
    'const a = `nova ${sub}`;',
    "const a = 'nova verify ' + dir;",
    "const a = 'nova verify ' + dir + ' --json';",
    "const a = ['nova', 'verify', dir].join(' ');",
    "const a = [...env, 'nova', 'verify', ...words].join(' ');",
    'const a = <p>$ nova verify {dir} --json</p>;',
    'const a = <p>\n  $ nova verify\n  {dir}\n</p>;',
    "const a = <code>nova verify {dir || '<dir>'}</code>;",
    'const a = novaCommand(name, { args: [dir] });',
  ])('is found when written by hand: %s', (code) => {
    expect(handMade(code)).toHaveLength(1);
  });

  it.each([
    'const a = `nova verify <dir> --json`;',
    "const a = `nova verify ${'<dir>'}`;",
    "const a = <p>nova verify {'<dir>'}</p>;",
    'const a = <p><code>nova verify</code> {result}</p>;',
    'const a = `check that \\`nova serve\\` runs, then ${next}`;',
    "const a = novaCommand('nova verify', { args: [dir] });",
    "const a = ['nova', 'verify', '--json'];",
    'const a = `${count} runs`;',
  ])('is not claimed for: %s', (code) => {
    expect(handMade(code)).toEqual([]);
  });
});
