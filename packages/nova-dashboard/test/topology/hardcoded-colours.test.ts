/**
 * Keeps the number of hard-coded colours in the topology viewer from growing. The viewer has
 * one fixed palette and no token file, so every colour in its source is counted per file. A
 * count that shrank must be lowered here. This does not measure contrast.
 */
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { describe, expect, it } from "vitest";

const SRC = join(import.meta.dirname, "../../src");

/** Hex colours that are a whole string, and colour functions with literal values. */
const COLOUR = /(?<=["'`\s])#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})(?=["'`\s;])|\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch)\(\s*[\d.]/g;

function colours(source: string): string[] {
  const code = source.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|[^:\w'"`])\/\/[^\n]*/gm, "$1");
  return code.match(COLOUR) ?? [];
}

function walk(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return name === "__tests__" ? [] : walk(path);
    return /\.tsx?$/.test(name) ? [path] : [];
  });
}

/** Ratchet only: reuse a colour the file already has through a constant, or lower a count. */
const BASELINE: Record<string, number> = {
  "App.tsx": 28,
  "components/topology/LoadProblem.tsx": 3,
  "components/topology/TV5Panel.tsx": 24,
  "components/topology/TableView.tsx": 5,
  "components/topology/TimeSlider.tsx": 15,
  "components/topology/TreemapView.tsx": 12,
  "graph/model.ts": 9,
  "renderer/renderer.ts": 1,
};

describe("hard-coded colours of the topology viewer", () => {
  it("stay at the count recorded per file", () => {
    const found: Record<string, number> = {};
    for (const path of walk(SRC)) {
      const n = colours(readFileSync(path, "utf8")).length;
      if (n > 0) found[relative(SRC, path).split("\\").join("/")] = n;
    }
    expect(found, "a hard-coded colour was added, or a count can be lowered").toEqual(BASELINE);
  });

  it("are found in strings and borders, not in comments, issue numbers or entities", () => {
    const source = [
      "// fill #c4f0a8 (#278)",
      'const a = "#fff"; const b = "1px solid #e5e7eb"; // was #111827',
      'const c = "0 1px 2px rgba(0,0,0,0.08)"; const d = <b>&#9664;</b>;',
    ].join("\n");
    expect(colours(source)).toEqual(["#fff", "#e5e7eb", "rgba(0"]);
  });
});
