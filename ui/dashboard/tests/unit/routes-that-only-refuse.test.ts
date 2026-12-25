/**
 * No console code calls a server route that can only refuse.
 *
 * Read from the server's source: a route whose handler starts with `raise HTTPException(...)` refuses
 * whatever it is sent. Covered: the handlers in `serve/app.py` and `serve/routers/`. Not covered: a
 * handler that computes something first and then always refuses.
 */
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

const SRC = join(__dirname, '../../src');
const SERVE = join(__dirname, '../../../../src/novafabric/serve');

const ROUTE = /^\s*@\w+\.(?:get|post|put|patch|delete)\(/;

interface Route { path: string; refuses: boolean }

/** The routes of one server file, and whether the first statement of the handler is a refusal. */
function routes(source: string): Route[] {
  const lines = source.split('\n');
  return lines.flatMap((line, at) => {
    if (!ROUTE.test(line)) return [];
    const path = /"(\/[^"]*)"/.exec(lines.slice(at, at + 3).join(' '))?.[1];
    if (!path) return [];
    let i = at + 1;
    while (i < lines.length && !/^\s*(async )?def /.test(lines[i])) i++;
    // The signature ends on its own line, or on the line that closes it at the indent of the `def`.
    const indent = /^\s*/.exec(lines[i] ?? '')![0];
    if (!/:\s*$/.test(lines[i] ?? '')) while (i < lines.length && !lines[i].startsWith(`${indent})`)) i++;
    i++;
    const blank = () => { while (/^\s*(#.*)?$/.test(lines[i] ?? 'end')) i++; };
    blank();
    if (/^\s*"""/.test(lines[i] ?? '')) {
      if (!/""".*"""/.test(lines[i])) { i++; while (i < lines.length && !lines[i].includes('"""')) i++; }
      i++;
      blank();
    }
    return [{ path, refuses: /^\s*raise HTTPException\(/.test(lines[i] ?? '') }];
  });
}

/** A path as console code writes it: its parameters are `${...}`. */
const asWritten = (path: string) =>
  new RegExp(path.split(/\{[^}]+\}/).map((s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('\\$\\{[^}]+\\}') + '(?![\\w/-])');

const read = (dir: string, ending: RegExp) => readdirSync(dir, { recursive: true, encoding: 'utf8' })
  .filter((f) => ending.test(f)).map((f) => ({ file: f, text: readFileSync(join(dir, f), 'utf8') }));

const withoutComments = (s: string) => s.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:\w'"`])\/\/[^\n]*/gm, '$1');

describe('routes that only refuse', () => {
  const server = read(SERVE, /^(app|routers\/\w+)\.py$/);
  const all = server.flatMap(({ text }) => routes(text));
  const refusing = all.filter((r) => r.refuses).map((r) => r.path);

  it('finds the known one, and reads a handler that may answer as such', () => {
    expect(refusing).toContain('/api/db/upgrade');
    expect(all.length).toBeGreaterThan(200);
    const handler = (body: string) => `    @app.post("/api/x")\n    async def x(\n        a: str = Body(...),\n    ) -> dict[str, Any]:\n        """Doc."""\n${body}`;
    expect(routes(handler('        # why\n        raise HTTPException(status_code=501)\n'))).toEqual([{ path: '/api/x', refuses: true }]);
    expect(routes(handler('        if len(a):\n            raise HTTPException(status_code=501)\n'))).toEqual([{ path: '/api/x', refuses: false }]);
  });

  it('are called by no console code', () => {
    const calls = read(SRC, /\.(ts|tsx|astro)$/).flatMap(({ file, text }) => {
      const code = withoutComments(text);
      return refusing.filter((path) => asWritten(path).test(code)).map((path) => `${file}: ${path}`);
    });
    expect(calls).toEqual([]);
  });

  it('a call would be seen', () => {
    expect(asWritten('/api/db/upgrade').test("postJson('/api/db/upgrade', {})")).toBe(true);
    expect(asWritten('/api/a/{id}/b').test('request(`/api/a/${encodeURIComponent(id)}/b`)')).toBe(true);
    expect(asWritten('/api/db/upgrade').test("get('/api/db/upgrade-plan')")).toBe(false);
  });
});
