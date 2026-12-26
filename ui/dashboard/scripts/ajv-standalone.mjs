// Compiles the dashboard's JSON Schemas with Ajv at build time and serves each
// validator as its own module, `virtual:schema-validator/<schema>`, so a page
// carries only the validators it calls.
//
// Ajv at run time builds each validator with `Function(…)`, which the dashboard's
// Content-Security-Policy refuses (no 'unsafe-eval'). The standalone code is
// generated from the vendored schemas on every dev start, test run and build, so
// there is no committed copy that could fall behind them.
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { _ } from 'ajv';
import Ajv2020 from 'ajv/dist/2020.js';
import standaloneCode from 'ajv/dist/standalone/index.js';
import addFormats from 'ajv-formats';

const MODULE_PREFIX = 'virtual:schema-validator/';
const FORMATS_MODULE = 'virtual:schema-formats';

/** Module name after the prefix, and the schema its validator is compiled from. */
const SCHEMAS = {
  'run-capsule': 'run-capsule.schema.json',
  'diff-report': 'diff-report.schema.json',
};

/** The packages Ajv's standalone code may load at run time. None of them evaluates code. */
const RUNTIME_MODULES = ['ajv/dist/runtime/ucs2length'];

const schemaPath = (file) => fileURLToPath(new URL(`../src/data/schemas/${file}`, import.meta.url));

/** Keywords that only describe; and the keywords whose keys are names, not keywords. */
const ANNOTATIONS = new Set(['$comment', 'title', 'description', 'examples', 'default', 'deprecated']);
const NAME_MAPS = new Set(['properties', 'patternProperties', 'dependentSchemas', '$defs', 'definitions']);
const VALUES = new Set(['const', 'enum']);

/** The schema without its annotations: Ajv copies it into the generated code, prose included. */
export function withoutAnnotations(schema) {
  if (Array.isArray(schema)) return schema.map(withoutAnnotations);
  if (schema === null || typeof schema !== 'object') return schema;
  const out = {};
  for (const [key, value] of Object.entries(schema)) {
    if (ANNOTATIONS.has(key)) continue;
    if (VALUES.has(key)) out[key] = value;
    else if (NAME_MAPS.has(key)) {
      out[key] = Object.fromEntries(Object.entries(value).map(([name, sub]) => [name, withoutAnnotations(sub)]));
    } else out[key] = withoutAnnotations(value);
  }
  return out;
}

/** A JavaScript string literal, as Ajv writes them. */
const STRING = String.raw`"(?:[^"\\]|\\.)*"`;

/**
 * Leaves `schemaPath` and `params` out of the error objects. The dashboard shows an
 * error's path, message and keyword (src/lib/validate.ts); the other two were most of
 * the generated code. Throws when Ajv's output no longer has the expected shape.
 */
function dropUnreadErrorFields(code) {
  const out = code.replace(
    new RegExp(`schemaPath:${STRING},keyword:(${STRING}),params:\\{(?:${STRING}|[^"{}])*\\},message:`, 'g'),
    'keyword:$1,message:',
  );
  if (/\b(?:schemaPath|params):/.test(out.replace(new RegExp(STRING, 'g'), '""'))) {
    throw new Error('ajv standalone code has an error object of an unexpected shape');
  }
  return out;
}

/** What `date-time` needs from ajv-formats/dist/formats.js (MIT). */
const DATE_TIME_PARTS = ['isLeapYear', 'DATE', 'DAYS', 'date', 'TIME', 'getTime', 'DATE_TIME_SEPARATOR', 'getDateTime'];

/**
 * The source of `virtual:schema-formats`: the one format our schemas use. The package's
 * module is CommonJS, so importing it would put every format in the bundle.
 */
export function generateFormats() {
  const path = createRequire(import.meta.url).resolve('ajv-formats/dist/formats');
  const source = readFileSync(path, 'utf8');
  const parts = DATE_TIME_PARTS.map((name) => {
    const found =
      source.match(new RegExp(`^function ${name}\\(.*?^}$`, 'ms')) ??
      source.match(new RegExp(`^const ${name} = .*;$`, 'm'));
    if (!found) throw new Error(`ajv-formats no longer declares ${name}`);
    return found[0];
  });
  return `${parts.join('\n')}\nexport const fullFormats = { 'date-time': { validate: getDateTime(true) } };\n`;
}

/** Throws when a schema uses a format that `virtual:schema-formats` does not have. */
export function requireKnownFormats(code) {
  const other = code.match(/\.fullFormats(?!\["date-time"\]).{0,40}/);
  if (other) throw new Error(`a schema uses a format other than date-time: ${other[0]}`);
  return code;
}

/**
 * Ajv copies each schema object it looks property names up in, types and all. Keep the
 * names. Throws when a schema object is read in any other way.
 */
export function trimSchemaCopies(code) {
  const declarations = [];
  for (const match of code.matchAll(/const (schema\d+) = /g)) {
    const start = match.index + match[0].length;
    // Ajv writes each as one line of JSON ending in `;`: find the `}` that completes it.
    let end = code.indexOf('};', start);
    let schema;
    while (end !== -1 && schema === undefined) {
      try {
        schema = JSON.parse(code.slice(start, end + 1));
      } catch {
        end = code.indexOf('};', end + 1);
      }
    }
    if (schema === undefined) throw new Error(`ajv standalone code: ${match[1]} is not JSON`);
    declarations.push({ name: match[1], start, end: end + 1, schema });
  }
  let out = code;
  for (const { name, start, end, schema } of declarations.reverse()) {
    const rest = code.slice(0, start) + code.slice(end);
    const lookups = [...rest.matchAll(new RegExp(`func\\d+\\.call\\(${name}((?:\\.[A-Za-z_$][\\w$]*)+), key\\d+\\)`, 'g'))];
    const uses = rest.match(new RegExp(`\\b${name}\\b`, 'g')).length - 1; // less the declaration
    if (lookups.length !== uses) throw new Error(`ajv standalone code reads ${name} other than by property name`);
    if (uses === 0) continue; // unused: the bundler drops it
    const kept = {};
    for (const [, path] of lookups) {
      let from = schema;
      let to = kept;
      for (const key of path.slice(1).split('.')) {
        from = from?.[key];
        if (typeof to[key] !== 'object') to[key] = {};
        to = to[key];
      }
      if (from === null || typeof from !== 'object') throw new Error(`${name}${path} is not in the schema`);
      for (const key of Object.keys(from)) to[key] ??= 0;
    }
    out = out.slice(0, start) + JSON.stringify(kept) + out.slice(end);
  }
  return out;
}

/**
 * Ajv writes `require("m").name` even in ES module output; turn each into an
 * import. The modules are CommonJS, so the value is read in either interop shape.
 */
function requiresToImports(code) {
  const imports = new Map();
  let count = 0;
  const body = code.replace(/require\("([^"]+)"\)\.([A-Za-z_$][\w$]*)/g, (_match, id, name) => {
    if (id !== FORMATS_MODULE && !RUNTIME_MODULES.includes(id)) {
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

/** The source of `virtual:schema-validator/<name>`. */
export function generateValidator(name) {
  const schema = JSON.parse(readFileSync(schemaPath(SCHEMAS[name]), 'utf8'));
  const ajv = new Ajv2020({
    allErrors: true,
    strict: false,
    validateFormats: true,
    code: { source: true, esm: true, formats: _`require("virtual:schema-formats").fullFormats` },
  });
  addFormats(ajv);
  ajv.addSchema(withoutAnnotations(schema), name);
  const generated = requireKnownFormats(dropUnreadErrorFields(standaloneCode(ajv, { validate: name })));
  const code = requiresToImports(trimSchemaCopies(generated));
  return `${code}\nexport const schemaId = ${JSON.stringify(schema.$id)};\n`;
}

export function ajvStandalone() {
  const nameOf = (id) => {
    const name = id.startsWith(MODULE_PREFIX) ? id.slice(MODULE_PREFIX.length) : '';
    return Object.hasOwn(SCHEMAS, name) ? name : null;
  };
  return {
    name: 'nova-ajv-standalone',
    // The dev server must pre-bundle the CommonJS modules it cannot see in a virtual module.
    config: () => ({ optimizeDeps: { include: RUNTIME_MODULES } }),
    // No side effects: a page that calls only one validator does not carry the other.
    resolveId: (id) => (id === FORMATS_MODULE || nameOf(id) ? { id: `\0${id}`, moduleSideEffects: false } : null),
    load(id) {
      if (id === `\0${FORMATS_MODULE}`) return generateFormats();
      const name = id.startsWith('\0') ? nameOf(id.slice(1)) : null;
      if (!name) return null;
      this.addWatchFile(schemaPath(SCHEMAS[name]));
      return generateValidator(name);
    },
  };
}
