/**
 * Guard: every text-like form field keeps the 3:1 edge (WCAG 2.2 SC 1.4.11).
 *
 * A field's resting border is the boundary that identifies it, so it must use
 * `--color-border-control` through `FIELD_EDGE` / `FIELD_BORDER_COLOR`
 * (`src/lib/fieldClass.ts`), never the decorative `--color-border` /
 * `--color-border-strong` (1.15–2.06:1). This scans `src/` for `<input`,
 * `<select`, `<textarea` and the `Input` / `Select` / `Textarea` primitives.
 *
 * The rule, per field: no piece of its class may name a decorative border
 * token. A "piece" is each string literal and each template literal's own text,
 * so every branch of a ternary or `&&` is judged on its own, and a decorative
 * token next to `FIELD_EDGE` (two competing border colours) fails too.
 * Identifiers in the class expression are followed into the `const` or
 * `function` they name, in the same file or through the file's own `import`
 * (relative or `@/` paths), up to three levels deep — never by matching a
 * same-named definition elsewhere in the repo.
 *
 * Not text-like, so not checked: checkboxes and radios (they keep the
 * browser's own rendering), and file/range/colour/hidden/button inputs.
 * The one documented exception is listed in `ALLOWED` with an exact count.
 *
 * Limits (not checked): a class that arrives through spread props
 * (`{...props}`) or a component prop, a class built by a function from another
 * package, and a class computed at run time from data. Comment stripping is
 * line-based: a `/*` counts as a comment start only outside a quoted string on
 * its own line.
 */
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, posix, relative, sep } from 'node:path';
import { describe, expect, it } from 'vitest';

const SRC = join(__dirname, '../../src');

const FIELD_TAG = /<(input|select|textarea|Input|Select|Textarea)\b/g;
const NOT_TEXT_TYPES = new Set([
  'checkbox', 'radio', 'file', 'range', 'color', 'hidden', 'submit', 'button', 'reset', 'image',
]);
/** A decorative border token: `--color-border` or `--color-border-strong`, not `-control`. */
const DECORATIVE = /--color-border(?!-control)(?:-strong)?\b/;
const MAX_DEPTH = 3;

/**
 * Documented exceptions (docs/dashboard.md, accessibility section), by file,
 * with the exact number of offending fields. A new offender fails, and so does
 * a fixed one (shrink the list).
 */
const ALLOWED: Record<string, { count: number; why: string }> = {
  'components/ui/CommandPalette.tsx': {
    count: 1,
    why: 'the palette search box has no resting edge; its --color-border rule is a divider above the result list',
  },
};

// ---------------------------------------------------------------------------
// Lexing helpers
// ---------------------------------------------------------------------------

/** True when `col` on `line` sits inside a quoted string opened earlier on that line. */
function insideQuote(line: string, col: number): boolean {
  let open: string | null = null;
  for (let i = 0; i < col; i++) {
    const c = line[i];
    if (c === '\\') { i++; continue; }
    if (open) { if (c === open) open = null; }
    else if (c === '"' || c === "'" || c === '`') open = c;
  }
  return open !== null;
}

/**
 * Block comments and whole-line `//` comments blanked, newlines kept (line
 * numbers stay right). A `/*` inside a quoted string on its line is not a comment.
 */
export function stripComments(text: string): string {
  const lines = text.split('\n');
  let inBlock = false;
  for (let n = 0; n < lines.length; n++) {
    let line = lines[n];
    if (!inBlock && /^\s*\/\//.test(line)) { lines[n] = ''; continue; }
    let out = '';
    let i = 0;
    while (i < line.length) {
      if (inBlock) {
        const end = line.indexOf('*/', i);
        if (end === -1) { out += ' '.repeat(line.length - i); i = line.length; break; }
        out += ' '.repeat(end + 2 - i);
        i = end + 2;
        inBlock = false;
        continue;
      }
      let start = line.indexOf('/*', i);
      while (start !== -1 && insideQuote(line, start)) start = line.indexOf('/*', start + 2);
      if (start === -1) { out += line.slice(i); break; }
      out += line.slice(i, start);
      i = start;
      inBlock = true;
    }
    lines[n] = out;
    line = out;
  }
  return lines.join('\n');
}

/** Index just past the string or template literal starting at `i`. */
function skipLiteral(code: string, i: number): number {
  const q = code[i];
  let j = i + 1;
  while (j < code.length) {
    const c = code[j];
    if (c === '\\') { j += 2; continue; }
    if (q === '`' && c === '$' && code[j + 1] === '{') { j = skipBalanced(code, j + 1); continue; }
    if (c === q) return j + 1;
    if (q !== '`' && c === '\n') return j; // an unterminated quote ends at the line
    j++;
  }
  return j;
}

/** Index just past the bracket group (`{`, `(`, `[`) starting at `i`, strings skipped. */
function skipBalanced(code: string, i: number): number {
  let depth = 0;
  let j = i;
  while (j < code.length) {
    const c = code[j];
    if (c === '"' || c === "'" || c === '`') { j = skipLiteral(code, j); continue; }
    if (c === '{' || c === '(' || c === '[') depth++;
    else if (c === '}' || c === ')' || c === ']') { depth--; if (depth === 0) return j + 1; }
    j++;
  }
  return j;
}

/** The opening tag starting at `start`: up to the first `>` outside `{…}` and quotes. */
export function openingTag(code: string, start: number): string {
  let j = start + 1;
  while (j < code.length) {
    const c = code[j];
    if (c === '{') { j = skipBalanced(code, j); continue; }
    if (c === '"' || c === "'") { j = skipLiteral(code, j); continue; }
    if (c === '>') return code.slice(start, j + 1);
    j++;
  }
  return code.slice(start);
}

/** The pieces of an expression: string literals, template texts, and identifiers outside both. */
export function pieces(expr: string): { texts: string[]; idents: string[] } {
  const texts: string[] = [];
  const idents: string[] = [];
  let code = '';
  let j = 0;
  while (j < expr.length) {
    const c = expr[j];
    if (c === '"' || c === "'") {
      const end = skipLiteral(expr, j);
      texts.push(expr.slice(j + 1, end - 1));
      code += ' ';
      j = end;
      continue;
    }
    if (c === '`') {
      const end = skipLiteral(expr, j);
      const body = expr.slice(j + 1, end - 1);
      let own = '';
      let k = 0;
      while (k < body.length) {
        if (body[k] === '\\') { own += body.slice(k, k + 2); k += 2; continue; }
        if (body[k] === '$' && body[k + 1] === '{') {
          const close = skipBalanced(body, k + 1);
          const inner = pieces(body.slice(k + 2, close - 1));
          texts.push(...inner.texts);
          idents.push(...inner.idents);
          own += ' ';
          k = close;
          continue;
        }
        own += body[k++];
      }
      texts.push(own);
      code += ' ';
      j = end;
      continue;
    }
    code += c;
    j++;
  }
  // Property access (`a.b`) names the object only; `.b` is not a definition to follow.
  for (const m of code.matchAll(/(?<![.\w$])[A-Za-z_$][\w$]*/g)) idents.push(m[0]);
  return { texts, idents };
}

// ---------------------------------------------------------------------------
// Definitions and imports
// ---------------------------------------------------------------------------

/** `NAME -> definition text` for every top-level-looking `const NAME = …` and `function NAME(…) {…}`. */
export function definitions(code: string): Map<string, string> {
  const out = new Map<string, string>();
  for (const m of code.matchAll(/\bconst\s+([A-Za-z_$][\w$]*)\s*(?::[^=;]+)?=(?!=)\s*/g)) {
    const from = (m.index ?? 0) + m[0].length;
    let j = from;
    while (j < code.length && code[j] !== ';' && !(code[j] === '\n' && /\n\s*(?:export|const|let|function|import|interface|type)\b/.test(code.slice(j, j + 40)))) {
      const c = code[j];
      if (c === '"' || c === "'" || c === '`') { j = skipLiteral(code, j); continue; }
      if (c === '{' || c === '(' || c === '[') { j = skipBalanced(code, j); continue; }
      j++;
    }
    if (!out.has(m[1])) out.set(m[1], code.slice(from, j));
  }
  for (const m of code.matchAll(/\bfunction\s+([A-Za-z_$][\w$]*)\s*(?:<[^>]*>)?\s*\(/g)) {
    const paren = (m.index ?? 0) + m[0].length - 1;
    const afterParams = skipBalanced(code, paren);
    const body = code.indexOf('{', afterParams);
    if (body === -1) continue;
    if (!out.has(m[1])) out.set(m[1], code.slice(body, skipBalanced(code, body)));
  }
  return out;
}

/** `local name -> { spec, imported name }` for every named import. */
export function namedImports(code: string): Map<string, { spec: string; name: string }> {
  const out = new Map<string, { spec: string; name: string }>();
  for (const m of code.matchAll(/\bimport\s+(?:type\s+)?(?:[A-Za-z_$][\w$]*\s*,\s*)?\{([^}]*)\}\s*from\s*['"]([^'"]+)['"]/g)) {
    for (const part of m[1].split(',')) {
      const p = part.trim().replace(/^type\s+/, '');
      if (!p) continue;
      const [name, alias] = p.split(/\s+as\s+/).map((s) => s.trim());
      out.set(alias ?? name, { spec: m[2], name });
    }
  }
  return out;
}

/** A source tree: path relative to `src/` (posix) -> comment-stripped code. */
export type Tree = Map<string, string>;

/** The file an import specifier names, if it is inside the tree. */
function resolveImport(tree: Tree, fromFile: string, spec: string): string | null {
  let base: string;
  if (spec.startsWith('@/')) base = spec.slice(2);
  else if (spec.startsWith('.')) base = posix.normalize(posix.join(posix.dirname(fromFile), spec));
  else return null; // a package: not ours to read
  for (const cand of [base, `${base}.ts`, `${base}.tsx`, `${base}/index.ts`, `${base}/index.tsx`]) {
    if (tree.has(cand)) return cand;
  }
  return null;
}

class Resolver {
  private defs = new Map<string, Map<string, string>>();
  private imps = new Map<string, Map<string, { spec: string; name: string }>>();
  constructor(private tree: Tree) {}

  private defsOf(file: string) {
    let d = this.defs.get(file);
    if (!d) { d = definitions(this.tree.get(file) ?? ''); this.defs.set(file, d); }
    return d;
  }

  private importsOf(file: string) {
    let d = this.imps.get(file);
    if (!d) { d = namedImports(this.tree.get(file) ?? ''); this.imps.set(file, d); }
    return d;
  }

  /** The definition `name` refers to inside `file`: local first, else through its import. */
  lookup(file: string, name: string): { file: string; text: string } | null {
    const local = this.defsOf(file).get(name);
    if (local !== undefined) return { file, text: local };
    const imp = this.importsOf(file).get(name);
    if (!imp) return null;
    const target = resolveImport(this.tree, file, imp.spec);
    if (!target) return null;
    const there = this.defsOf(target).get(imp.name);
    return there !== undefined ? { file: target, text: there } : null;
  }
}

// ---------------------------------------------------------------------------
// The check
// ---------------------------------------------------------------------------

/** The class expression of a tag (`"…"` or `{…}`), or null when it has none. */
function classExpression(tag: string): string | null {
  const m = /\bclassName\s*=\s*/.exec(tag);
  if (!m) return null;
  const at = (m.index ?? 0) + m[0].length;
  if (tag[at] === '{') return tag.slice(at + 1, skipBalanced(tag, at) - 1);
  if (tag[at] === '"' || tag[at] === "'") return tag.slice(at, skipLiteral(tag, at));
  return null;
}

function isTextLike(element: string, tag: string): boolean {
  if (element.toLowerCase() !== 'input') return true; // select, textarea
  const t = /\btype\s*=\s*["']([^"']+)["']/.exec(tag);
  return !t || !NOT_TEXT_TYPES.has(t[1].toLowerCase());
}

/** The decorative pieces reachable from `expr` (as written in `file`). */
function decorativePieces(resolver: Resolver, file: string, expr: string, depth: number, seen: Set<string>): string[] {
  const { texts, idents } = pieces(expr);
  const bad = texts.filter((t) => DECORATIVE.test(t)).map((t) => t.trim());
  if (depth >= MAX_DEPTH) return bad;
  for (const id of idents) {
    const def = resolver.lookup(file, id);
    if (!def) continue;
    const key = `${def.file}#${id}`;
    if (seen.has(key)) continue;
    seen.add(key);
    bad.push(...decorativePieces(resolver, def.file, def.text, depth + 1, seen));
  }
  return bad;
}

/** Every offending field in `file`, as `line: snippet`. */
function fileOffenders(tree: Tree, resolver: Resolver, file: string): string[] {
  const code = tree.get(file) ?? '';
  const out: string[] = [];
  for (const m of code.matchAll(FIELD_TAG)) {
    const start = m.index ?? 0;
    const tag = openingTag(code, start);
    if (!isTextLike(m[1], tag)) continue;
    const expr = classExpression(tag);
    if (expr === null) continue;
    const bad = decorativePieces(resolver, file, expr, 0, new Set());
    if (bad.length) {
      const line = code.slice(0, start).split('\n').length;
      out.push(`${line}: ${tag.replace(/\s+/g, ' ').slice(0, 90)} [${bad[0].slice(0, 60)}]`);
    }
  }
  return out;
}

/** Offenders per file across a whole tree. */
export function scanTree(raw: Map<string, string>): Record<string, string[]> {
  const tree: Tree = new Map([...raw].map(([f, t]) => [f, stripComments(t)]));
  const resolver = new Resolver(tree);
  const found: Record<string, string[]> = {};
  for (const file of tree.keys()) {
    if (!file.endsWith('.tsx')) continue;
    const sites = fileOffenders(tree, resolver, file);
    if (sites.length) found[file] = sites;
  }
  return found;
}

/** Offenders in one snippet treated as `snippet.tsx`, with optional neighbour files. */
function offenders(src: string, others: Record<string, string> = {}): string[] {
  return scanTree(new Map([['snippet.tsx', src], ...Object.entries(others)]))['snippet.tsx'] ?? [];
}

function readTree(): Map<string, string> {
  const out = new Map<string, string>();
  const walk = (dir: string) => {
    for (const name of readdirSync(dir)) {
      const full = join(dir, name);
      if (statSync(full).isDirectory()) walk(full);
      else if (/\.(ts|tsx)$/.test(name) && !/\.test\.tsx?$/.test(name)) {
        out.set(relative(SRC, full).split(sep).join('/'), readFileSync(full, 'utf8'));
      }
    }
  };
  walk(SRC);
  return out;
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

describe('the scan catches the shapes it must', () => {
  it('flags a text input with the decorative border', () => {
    expect(offenders('<input type="text" className="border border-[var(--color-border)] px-2" />')).toHaveLength(1);
    expect(offenders('<input className="border border-[var(--color-border-strong)]" />')).toHaveLength(1);
    expect(offenders('<textarea className="border-[var(--color-border)]" />')).toHaveLength(1);
    expect(offenders('<select className="border-[var(--color-border)]">')).toHaveLength(1);
  });

  it('flags a primitive whose className overrides the edge with the decorative token', () => {
    expect(offenders('<Input className="border-[var(--color-border)]" />')).toHaveLength(1);
    expect(offenders('<Input className="w-40" />')).toHaveLength(0);
  });

  it('judges every branch of a conditional on its own', () => {
    expect(offenders("<input className={bad ? 'border-[var(--color-status-failure)]' : 'border border-[var(--color-border)]'} />")).toHaveLength(1);
    expect(offenders("<input className={bad ? FIELD_EDGE : 'border border-[var(--color-border)]'} />")).toHaveLength(1);
    expect(offenders("<input className={clsx(FIELD_EDGE, wide && 'border-b border-[var(--color-border)]')} />")).toHaveLength(1);
    expect(offenders("<input className={`px-2 ${bad ? 'border-[var(--color-border)]' : FIELD_EDGE}`} />")).toHaveLength(1);
    // The primitives' own pattern: an invalid colour in one branch, the field edge in the other.
    expect(offenders("<input className={clsx('border', bad ? 'border-[var(--color-status-failure)]' : FIELD_BORDER_COLOR)} />")).toHaveLength(0);
  });

  it('follows a class held in a const or built by a function in the same file', () => {
    const viaConst = `const inputCls = 'w-full border border-[var(--color-border)]';
export function F() { return <input value={v} onChange={(e) => set(e.target.value)} className={inputCls} />; }`;
    expect(offenders(viaConst)).toEqual([expect.stringMatching(/^2: <input value=/)]);
    const viaFunction = `function fieldCls(bad: boolean): string {
  return bad ? 'border-[var(--color-status-failure)]' : 'border border-[var(--color-border)]';
}
const x = <input className={fieldCls(err)} />;`;
    expect(offenders(viaFunction)).toHaveLength(1);
    const arrow = `const fieldCls = (bad: boolean) => { return bad ? 'x' : \`\${FIELD_EDGE} px-2\`; };
const x = <input className={fieldCls(err)} />;`;
    expect(offenders(arrow)).toHaveLength(0);
  });

  it('follows an imported class through its import path, not a same-named definition elsewhere', () => {
    const good = { 'good.ts': "export const inputClass = `${FIELD_EDGE} px-2`;" };
    const bad = { 'bad.ts': "export const inputClass = 'border border-[var(--color-border)]';" };
    const user = (from: string) => `import { inputClass } from '${from}';\nconst x = <input className={inputClass} />;`;
    expect(offenders(user('./good'), { ...bad, ...good })).toHaveLength(0);
    expect(offenders(user('./bad'), { ...good, ...bad })).toHaveLength(1);
    expect(offenders(user('@/bad'), { ...good, ...bad })).toHaveLength(1);
    expect(offenders("import { inputClass as ic } from './bad';\nconst x = <input className={ic} />;", bad)).toHaveLength(1);
    // A local definition wins over nothing-imported; an unrelated file's definition is never used.
    expect(offenders('const x = <input className={inputClass} />;', bad)).toHaveLength(0);
  });

  it('does not follow words inside a class string as if they were consts', () => {
    const src = `const max = 'border-[var(--color-border)]';
<Select className="w-auto max-w-[16rem]" />
<input className={\`max-w-sm \${FIELD_EDGE}\`} />`;
    expect(offenders(src)).toHaveLength(0);
  });

  it('reads a multi-line tag with arrow functions and ">" in strings to its real end', () => {
    const multi = `<input
      type="search"
      placeholder="a > b"
      onChange={(e) => e.target.value.length > 3 && go()}
      className={clsx('px-2', 'border-[var(--color-border)]')}
    />`;
    expect(offenders(multi)).toHaveLength(1);
  });

  it('passes fields on the 3:1 edge, and skips checkboxes, radios and non-text inputs', () => {
    expect(offenders('<input className={`px-2 ${FIELD_EDGE}`} />')).toHaveLength(0);
    expect(offenders('<input className={clsx(FIELD_BORDER_COLOR, "border")} />')).toHaveLength(0);
    expect(offenders('<input className="border border-[var(--color-border-control)]" />')).toHaveLength(0);
    expect(offenders('<input type="checkbox" className="border-[var(--color-border)]" />')).toHaveLength(0);
    expect(offenders('<input type="radio" className="border-[var(--color-border)]" />')).toHaveLength(0);
    expect(offenders('<input type="file" className="border-[var(--color-border)]" />')).toHaveLength(0);
  });

  it('does not mistake a decorative border on a sibling element for the field', () => {
    expect(offenders('<div className="border-[var(--color-border)]"><input className={FIELD_EDGE} /></div>')).toHaveLength(0);
    expect(offenders('<InputGroup className="border-[var(--color-border)]" />')).toHaveLength(0);
  });

  it('ignores commented-out code, but not code after a "/*" inside a string', () => {
    expect(offenders('// <input className="border-[var(--color-border)]" />')).toHaveLength(0);
    expect(offenders('/* <input className="border-[var(--color-border)]" /> */')).toHaveLength(0);
    expect(offenders('{/* <input className="border-[var(--color-border)]" /> */}')).toHaveLength(0);
    const globs = `const a = '/api/*';
const x = <input className="border border-[var(--color-border)]" />;
const b = '*/';`;
    expect(offenders(globs)).toHaveLength(1);
  });
});

describe('every text-like field in src/ keeps the 3:1 field edge', () => {
  it('has no offender outside the documented exceptions', () => {
    const found = scanTree(readTree());
    const unexpected = Object.entries(found)
      .filter(([file, sites]) => ALLOWED[file]?.count !== sites.length)
      .map(([file, sites]) => `${file}\n    ${sites.join('\n    ')}`);
    expect(
      unexpected,
      'A text-like field names the decorative --color-border in its class. Use FIELD_EDGE / '
        + 'FIELD_BORDER_COLOR (src/lib/fieldClass.ts), or an Input/Select/Textarea primitive.',
    ).toEqual([]);

    // Every exception still exists exactly as listed (shrink the list when one is fixed).
    for (const [file, { count }] of Object.entries(ALLOWED)) {
      expect(found[file]?.length ?? 0, `${file}: allowlisted count is stale`).toBe(count);
    }
  });

  it('fails when a shared class constant is broken (kg/shared.ts inputClass)', () => {
    const tree = readTree();
    const shared = 'components/dashboard/tabs/kg/shared.ts';
    const text = tree.get(shared);
    expect(text, `${shared} moved; point this test at the shared field class`).toBeDefined();
    expect(text).toMatch(/export const inputClass\s*=/);
    tree.set(shared, text!.replace(/\$\{FIELD_EDGE\}/, 'border border-[var(--color-border)]'));
    const found = scanTree(tree);
    const kgFiles = Object.keys(found).filter((f) => f.startsWith('components/dashboard/tabs/kg/'));
    expect(kgFiles.length).toBeGreaterThan(0);
    expect(scanTree(readTree())['components/dashboard/tabs/kg/KGQueryPanel.tsx']).toBeUndefined();
  });
});
