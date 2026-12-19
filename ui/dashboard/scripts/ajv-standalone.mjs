// Compiles the dashboard's JSON Schemas with Ajv at build time and serves the
// generated code as the module `virtual:capsule-validators`.
//
// Ajv at run time builds each validator with `Function(…)`, which the dashboard's
// Content-Security-Policy refuses (no 'unsafe-eval'). The standalone code is
// generated from the vendored schemas on every dev start, test run and build, so
// there is no committed copy that could fall behind them.
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { _ } from 'ajv';
import Ajv2020 from 'ajv/dist/2020.js';
import standaloneCode from 'ajv/dist/standalone/index.js';
import addFormats from 'ajv-formats';

const MODULE_ID = 'virtual:capsule-validators';
const RESOLVED_ID = `\0${MODULE_ID}`;

/** Export name of each validator, and the schema it is compiled from. */
const SCHEMAS = {
  validateCapsule: 'run-capsule.schema.json',
  validateDiff: 'diff-report.schema.json',
};

/** The modules Ajv's standalone code may load at run time. None of them evaluates code. */
const RUNTIME_MODULES = ['ajv/dist/runtime/ucs2length', 'ajv-formats/dist/formats'];

const schemaPath = (file) => fileURLToPath(new URL(`../src/data/schemas/${file}`, import.meta.url));

/**
 * Ajv writes `require("m").name` even in ES module output; turn each into an
 * import. The modules are CommonJS, so the value is read in either interop shape.
 */
function requiresToImports(code) {
  const imports = new Map();
  let count = 0;
  const body = code.replace(/require\("([^"]+)"\)\.([A-Za-z_$][\w$]*)/g, (_match, id, name) => {
    if (!RUNTIME_MODULES.includes(id)) {
      throw new Error(`ajv standalone code loads an unexpected module: ${id}`);
    }
    if (!imports.has(id)) imports.set(id, `__ajvRuntime${count++}`);
    return `__pick(${imports.get(id)}, ${JSON.stringify(name)})`;
  });
  if (body.includes('require("')) {
    throw new Error('ajv standalone code has a require() that was not rewritten');
  }
  const head = [...imports].map(([id, local]) => `import * as ${local} from ${JSON.stringify(id)};`);
  head.push(
    'const __pick = (ns, name) => {',
    '  const value = ns[name] ?? ns.default?.[name];',
    "  return name === 'default' && typeof value !== 'function' ? value?.default : value;",
    '};',
  );
  return `${head.join('\n')}\n${body}`;
}

/** The source of `virtual:capsule-validators`. */
export function generateValidators() {
  const ajv = new Ajv2020({
    allErrors: true,
    strict: false,
    validateFormats: true,
    code: { source: true, esm: true, formats: _`require("ajv-formats/dist/formats").fullFormats` },
  });
  addFormats(ajv);
  const exported = {};
  for (const [name, file] of Object.entries(SCHEMAS)) {
    ajv.addSchema(JSON.parse(readFileSync(schemaPath(file), 'utf8')), name);
    exported[name] = name;
  }
  return requiresToImports(standaloneCode(ajv, exported));
}

export function ajvStandalone() {
  return {
    name: 'nova-ajv-standalone',
    // The dev server must pre-bundle the CommonJS modules it cannot see in a virtual module.
    config: () => ({ optimizeDeps: { include: RUNTIME_MODULES } }),
    resolveId: (id) => (id === MODULE_ID ? RESOLVED_ID : null),
    load(id) {
      if (id !== RESOLVED_ID) return null;
      for (const file of Object.values(SCHEMAS)) this.addWatchFile(schemaPath(file));
      return generateValidators();
    },
  };
}
