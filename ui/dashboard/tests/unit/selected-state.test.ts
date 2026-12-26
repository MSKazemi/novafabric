/**
 * A control that looks selected says so to a screen reader, and shows the shared sign.
 *
 * `global.css` draws one sign, a bar along the bottom edge, on every control whose ARIA state says
 * that it is selected. So a control needs such a state and nothing else, and this static JSX scan
 * (no rendering, so controls behind a click are covered too) fails when a class or a `variant`
 * changes to a selected look and no state that draws the bar (or opens a panel) is there. The bar
 * itself is measured in a browser: tests/e2e/dashboard-a11y.spec.ts.
 *
 * Not seen: a class that a prop or a function of another file brings in.
 */
import { parse } from '@babel/parser';
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

const SRC = join(__dirname, '../../src');
const CONTROLS = ['button', 'Button', 'ActionButton', 'a', 'summary'];
const CONTROL_ROLES = /\b(button|tab|option|radio|switch|checkbox|treeitem|menuitem)/;
/** The looks that mean "this one": the accent, a raised or sunken ground, the full text colour. */
const SELECTED = /(accent|bg-raised|bg-sunken|surface-active|color-text\))/;
/** Not a selection: a control that cannot be used now, or a result shown in its colour. */
const OTHER_MEANING = /cursor-(not-allowed|default|wait)|--color-(status|state|danger|success|pending)/;
/** The name of a condition that chooses one of several, for a painted box that is no control itself. */
const CHOICE = /select|active|current|isSel/i;

/** Read one by one: the look follows a condition, but it is no selection that only colour shows. */
const REVIEWED: Record<string, string> = {
  'components/dashboard/tabs/runs/RunList.tsx isCompareA': 'the text changes with it: "Cmp", "A ×"',
  'components/dashboard/tabs/runs/RunList.tsx canCompareVs': 'the text changes with it: "Cmp", "vs A"',
  'components/dashboard/tabs/AlertsTab.tsx auto': 'the text says the action: "Pause auto-refresh", "Resume auto-refresh"',
  'components/ui/ConfirmDialog.tsx tone === \'danger\'': 'the kind of the dialog, which does not change while it is open',
  'components/lineage/LineageNode.tsx isSelected': 'LineageGraph.tsx puts aria-current on the box around it',
};

type N = any; // Babel AST nodes; loosely typed on purpose.
interface Finding { line: number; tag: string; when: string }

export function selectedWithoutState(src: string): Finding[] {
  const ast = parse(src, { sourceType: 'module', plugins: ['jsx', 'typescript'] });
  const text = (n: N) => src.slice(n.start, n.end).replace(/\s+/g, ' ');
  const children = (n: N): N[] => Object.entries(n).flatMap(([k, v]) =>
    k === 'loc' ? [] : (Array.isArray(v) ? v : [v]).filter((c: N) => c && typeof c.type === 'string'));
  const consts = new Map<string, N>();
  const collect = (n: N) => {
    if (n.type === 'VariableDeclarator' && n.id.type === 'Identifier' && n.init) consts.set(n.id.name, n.init);
    children(n).forEach(collect);
  };
  collect(ast.program);

  /** Every class a value can bring, through the constants of the same file. */
  const classes = (n: N | null, depth = 0): string[] => {
    if (!n || depth > 4) return [];
    if (n.type === 'StringLiteral') return n.value.split(/\s+/);
    if (n.type === 'TemplateElement') return n.value.raw.split(/\s+/);
    if (n.type === 'Identifier') return consts.has(n.name) ? classes(consts.get(n.name), depth + 1) : [];
    if (n.type === 'ConditionalExpression') return [...classes(n.consequent, depth), ...classes(n.alternate, depth)];
    if (n.type === 'LogicalExpression') return classes(n.right, depth);
    return children(n).flatMap((c) => classes(c, depth));
  };
  /** The conditions under which a value takes a selected look. */
  const looks = (n: N, variant: boolean, depth = 0): string[] => {
    if (depth > 4) return [];
    const nested = children(n).flatMap((c) => looks(c, variant, depth));
    if (n.type === 'Identifier' && consts.has(n.name)) return looks(consts.get(n.name), variant, depth + 1);
    const branches = n.type === 'ConditionalExpression' ? [n.test, n.consequent, n.alternate]
      : n.type === 'LogicalExpression' && n.operator === '&&' ? [n.left, n.right, null] : null;
    if (!branches) return nested;
    const [test, on, off] = branches;
    if (variant) return [text(test)];
    const [a, b] = [classes(on), classes(off)];
    if (OTHER_MEANING.test([...a, ...b].join(' '))) return nested;
    const still = (c: string[]) => c.filter((x) => SELECTED.test(x) && !/^[a-z-]+:/.test(x));
    return still(a).some((x) => !still(b).includes(x)) ? [text(test), ...nested] : nested;
  };

  const attr = (el: N, name: string) => el.openingElement.attributes.find((a: N) => a.name?.name === name);
  /**
   * A state that global.css draws the bar for, or `aria-expanded`, where the panel that opens is the
   * visible sign. Others (`aria-current="step"`, `aria-selected` on a plain button) draw nothing, so
   * they would leave a selected look to colour alone.
   */
  const hasState = (el: N) => {
    const role = attr(el, 'role')?.value;
    const is = (roles: RegExp) => !!role && roles.test(text(role));
    const current = attr(el, 'aria-current')?.value;
    return !!attr(el, 'aria-pressed')
      || text(el.openingElement.name) === 'ToggleButton' // its required `pressed` becomes aria-pressed
      || !!attr(el, 'aria-expanded')
      || (!!attr(el, 'aria-current') && !(current && /['"](step|location|date|time)['"]/.test(text(current))))
      || (!!attr(el, 'aria-checked') && is(/\bradio\b/))
      || (!!attr(el, 'aria-selected') && is(/\b(tab|option|treeitem)\b/));
  };
  const holdsState = (n: N): boolean => (n.type === 'JSXElement' && hasState(n)) || children(n).some(holdsState);

  const found: Finding[] = [];
  const visit = (n: N, inState: boolean) => {
    if (n.type === 'JSXElement') {
      const tag = text(n.openingElement.name);
      const role = attr(n, 'role')?.value;
      const control = CONTROLS.includes(tag) || (role && CONTROL_ROLES.test(text(role)));
      inState ||= hasState(n);
      if (!inState) {
        const when = ['className', 'style', ...(control ? ['variant'] : [])].flatMap((name) => {
          const value = attr(n, name)?.value;
          return value ? looks(value, name === 'variant') : [];
        });
        // A painted row may leave the state to the button inside it.
        const missing = control ? when : when.filter((w) => CHOICE.test(w) && !holdsState(n));
        for (const w of new Set(missing)) found.push({ line: n.loc.start.line, tag, when: w });
      }
    }
    children(n).forEach((c) => visit(c, inState));
  };
  visit(ast.program, false);
  return found;
}

describe('scanner self-test', () => {
  const scan = (jsx: string) => selectedWithoutState(`const ON = 'text-[var(--color-accent)]'; const X = () => (${jsx});`);

  it.each([
    ['clsx', '<button className={clsx("p-1", on ? "bg-[var(--color-accent)]" : "text-x")} />'],
    ['a template and a constant', '<button className={`p-1 ${on ? ON : ""}`} />'],
    ['a joined list', '<button className={["p-1", on ? "border-[var(--color-accent)]" : "border-x"].join(" ")} />'],
    ['&&', '<button className={clsx(on && "bg-[var(--color-bg-raised)]")} />'],
    ['a role', '<li role="option" className={on ? ON : ""} />'],
    ['a button variant', '<Button variant={on ? "primary" : "ghost"} />'],
    ['a row without a state inside', '<div className={isSelected ? ON : ""}><button /></div>'],
    ['aria-selected on a plain button, which draws no bar', '<button aria-selected={on} className={on ? ON : ""} />'],
    ['aria-checked outside a radio', '<button role="switch" aria-checked={on} className={on ? ON : ""} />'],
    ['aria-current="step"', '<button aria-current={on ? "step" : undefined} className={on ? ON : ""} />'],
    ['the variant of an action button', '<ActionButton variant={on ? "primary" : "ghost"} />'],
  ])('finds a selected look without a state: %s', (_, jsx) => expect(scan(jsx)).toHaveLength(1));

  it.each([
    ['a state', '<button aria-pressed={on} className={on ? ON : ""} />'],
    ['the shared toggle, which sets the state itself', '<ToggleButton pressed={active} className={active ? ON : ""} />'],
    ['a radio', '<button role="radio" aria-checked={on} className={on ? ON : ""} />'],
    ['a tab', '<button role="tab" aria-selected={on} className={on ? ON : ""} />'],
    ['a role chosen by a condition', '<button role={radio ? "radio" : "tab"} aria-selected={radio ? undefined : on} className={on ? ON : ""} />'],
    ['an open panel, which is its own sign', '<button aria-expanded={on} className={on ? ON : ""} />'],
    ['the current page', '<a aria-current={on ? "page" : undefined} className={on ? ON : ""} />'],
    ['a state on the button in the row', '<div className={isSelected ? ON : ""}><button aria-current={on} /></div>'],
    ['a look inside a control with a state', '<button aria-current={on}><span className={active ? ON : ""} /></button>'],
    ['the hover look only', '<button className={on ? "hover:text-[var(--color-accent)]" : ""} />'],
    ['a disabled button', '<button className={busy ? "cursor-not-allowed" : ON} />'],
    ['a result', '<button className={ok ? "text-[var(--color-status-success)]" : ON} />'],
  ])('accepts %s', (_, jsx) => expect(scan(jsx)).toEqual([]));
});

describe('every control that can look selected', () => {
  const files = (readdirSync(SRC, { recursive: true }) as string[]).filter((f) => f.endsWith('.tsx'));
  const found = files.flatMap((file) =>
    selectedWithoutState(readFileSync(join(SRC, file), 'utf8')).map((f) => ({ ...f, file, key: `${file} ${f.when}` })));

  it('scans a non-trivial set of files', () => expect(files.length).toBeGreaterThan(150));

  it('has an ARIA state that says so', () => {
    expect(found.filter((f) => !(f.key in REVIEWED)).map((f) => `${f.file}:${f.line} <${f.tag}> when ${f.when}`)).toEqual([]);
  });

  it('has no reviewed exception that is gone', () => {
    expect(Object.keys(REVIEWED).filter((k) => !found.some((f) => f.key === k))).toEqual([]);
  });
});
