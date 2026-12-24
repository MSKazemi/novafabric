// The dashboard is served without 'unsafe-eval', so the schema validators must
// be compiled at build time and must give the same verdicts as Ajv itself.
import Ajv2020, { type ValidateFunction } from 'ajv/dist/2020.js';
import addFormats from 'ajv-formats';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { capsules, diffReport, schemas } from '../../src/lib/fixtures';
import { validateCapsule, validateDiff } from '../../src/lib/validate';

const valid = capsules.RUN_A.capsule as Record<string, unknown>;

const capsuleSamples: Array<[string, unknown]> = [
  ['RUN_A', valid],
  ['RUN_B', capsules.RUN_B.capsule],
  ['RUN_C', capsules.RUN_C.capsule],
  ['null', null],
  ['empty object', {}],
  ['unknown property', { ...valid, surprise: 1 }],
  ['wrong type', { ...valid, run_id: 7 }],
  ['bad date-time', { ...valid, created_at: 'yesterday' }],
  ['name too short', { ...valid, inputs: [{ name: '' }] }],
  ['value too long', { ...valid, outputs: [{ name: 'o', inline_value: 'x'.repeat(65537) }] }],
];

const diffSamples: Array<[string, unknown]> = [
  ['fixture', diffReport],
  ['empty object', {}],
  ['wrong type', { ...diffReport, run_a_id: 7 }],
];

function withoutEval<T>(fn: () => T): T {
  const refuse = () => {
    throw new EvalError('refused by Content-Security-Policy');
  };
  vi.stubGlobal('Function', refuse);
  vi.stubGlobal('eval', refuse);
  try {
    return fn();
  } finally {
    vi.unstubAllGlobals();
  }
}

const compiled = new Map<object, ValidateFunction>();

/** What Ajv, compiling at run time, says about `data`. */
function reference(schema: object, data: unknown) {
  let validate = compiled.get(schema);
  if (!validate) {
    const ajv = new Ajv2020({ allErrors: true, strict: false, validateFormats: true });
    addFormats(ajv);
    validate = ajv.compile(schema);
    compiled.set(schema, validate);
  }
  const ok = validate(data);
  const errors = ok
    ? undefined
    : (validate.errors ?? []).map((e) => ({
        path: e.instancePath || '/',
        message: e.message ?? 'unknown error',
        keyword: e.keyword,
      }));
  return { ok, errors };
}

afterEach(() => vi.unstubAllGlobals());

describe('schema validation without eval', () => {
  // First in the file: nothing has been compiled or cached yet.
  it('validates while Function and eval are refused', () => {
    const [good, bad, diff] = withoutEval(() => [
      validateCapsule(valid),
      validateCapsule({}),
      validateDiff(diffReport),
    ]);
    expect(good.ok).toBe(true);
    expect(bad.ok).toBe(false);
    expect(bad.errors?.length).toBeGreaterThan(0);
    expect(diff.schemaVersion).toContain('diff-report');
  });

  it.each(capsuleSamples)('matches Ajv on a capsule: %s', (_name, data) => {
    const got = withoutEval(() => validateCapsule(data));
    const want = reference(schemas.runCapsule, data);
    expect({ ok: got.ok, errors: got.errors }).toEqual(want);
  });

  it.each(diffSamples)('matches Ajv on a diff report: %s', (_name, data) => {
    const got = withoutEval(() => validateDiff(data));
    const want = reference(schemas.diffReport, data);
    expect({ ok: got.ok, errors: got.errors }).toEqual(want);
  });

  it.each([
    ['capsule', schemas.runCapsule, validateCapsule, valid],
    ['diff report', schemas.diffReport, validateDiff, diffReport as unknown as Record<string, unknown>],
  ])('matches Ajv on a %s with any field missing or of another type', (_name, schema, validate, good) => {
    const wrong: unknown[] = [];
    for (const key of Object.keys((schema as { properties: object }).properties)) {
      const { [key]: _dropped, ...rest } = good;
      wrong.push(rest, ...[7, '', null, [{}], { surprise: 1 }].map((v) => ({ ...rest, [key]: v })));
    }
    expect(wrong.length).toBeGreaterThan(20);
    for (const data of wrong) {
      const got = validate(data);
      expect({ ok: got.ok, errors: got.errors }).toEqual(reference(schema, data));
    }
  });
});
