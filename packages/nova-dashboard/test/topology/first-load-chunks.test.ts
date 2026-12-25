/**
 * What the browser downloads to open the page, read from a real production build (kept in
 * memory, nothing is written): no file of the first load holds Three.js or the 3D panel,
 * and the build still has them in a file that is imported on demand.
 */
import { join } from "node:path";
import { build, type Rollup } from "vite";
import { beforeAll, describe, expect, it } from "vitest";

const PACKAGE = join(import.meta.dirname, "../..");
const THREE = /[\\/]node_modules[\\/](?:three|three-stdlib|troika-[^\\/]+|@react-three)[\\/]/;
const PANEL = /[\\/]components[\\/]topology[\\/]TV5Panel\.tsx$/;

let chunks: Map<string, Rollup.OutputChunk>;

const holds = (chunk: Rollup.OutputChunk, what: RegExp) => chunk.moduleIds.some((id) => what.test(id));

/** The entry and every chunk it imports statically, directly or not. */
function firstLoad(): Rollup.OutputChunk[] {
  const seen = new Set<string>();
  const queue = [...chunks.values()].filter((c) => c.isEntry).map((c) => c.fileName);
  while (queue.length > 0) {
    const name = queue.pop()!;
    if (seen.has(name)) continue;
    seen.add(name);
    queue.push(...(chunks.get(name)?.imports ?? []));
  }
  return [...seen].map((name) => chunks.get(name)!);
}

beforeAll(async () => {
  const built = (await build({
    root: PACKAGE,
    configFile: join(PACKAGE, "vite.config.ts"),
    logLevel: "error",
    build: { write: false },
  })) as Rollup.RollupOutput;
  chunks = new Map(built.output.filter((o) => o.type === "chunk").map((c) => [c.fileName, c]));
}, 180_000);

describe("the files of the first load", () => {
  it("hold neither Three.js nor the 3D panel", () => {
    const first = firstLoad();
    expect(first.length).toBeGreaterThan(0);
    expect(first.some((c) => c.moduleIds.some((id) => /[\\/]src[\\/]App\.tsx$/.test(id)))).toBe(true);
    expect(first.filter((c) => holds(c, THREE) || holds(c, PANEL)).map((c) => c.fileName)).toEqual([]);
  });

  it("can import the 3D panel and Three.js later", () => {
    expect([...chunks.values()].some((c) => c.isDynamicEntry && holds(c, PANEL))).toBe(true);
    expect([...chunks.values()].some((c) => holds(c, THREE))).toBe(true);
  });
});
