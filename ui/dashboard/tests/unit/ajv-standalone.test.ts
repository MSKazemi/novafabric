// @vitest-environment node
// The generated validators ship in the dashboard's bundle, so the generator leaves out
// what the dashboard never reads. That must not touch what a validator accepts;
// validate-no-eval.test.ts compares the verdicts and errors with Ajv's own.
import { describe, expect, it } from 'vitest';
import { fullFormats } from 'ajv-formats/dist/formats.js';
import {
  generateValidator, requireKnownFormats, trimSchemaCopies, withoutAnnotations,
} from '../../scripts/ajv-standalone.mjs';
import { capsules, schemas } from '@/lib/fixtures';
import { validateCapsule } from '@/lib/validate';

describe('the build-time schema validators', () => {
  it('drops annotations, but not properties and values that are named like one', () => {
    const schema = {
      title: 'T',
      description: 'prose',
      properties: {
        title: { type: 'string', description: 'prose' },
        description: { enum: [{ title: 'a value' }] },
        default: { const: { description: 'a value' } },
      },
      $defs: { examples: { $comment: 'prose', type: 'null' } },
      allOf: [{ title: 'T', required: ['title'] }],
    };
    expect(withoutAnnotations(schema)).toEqual({
      properties: {
        title: { type: 'string' },
        description: { enum: [{ title: 'a value' }] },
        default: { const: { description: 'a value' } },
      },
      $defs: { examples: { type: 'null' } },
      allOf: [{ required: ['title'] }],
    });
  });

  it.each([
    ['run-capsule', schemas.runCapsule],
    ['diff-report', schemas.diffReport],
  ])('%s carries no schema prose and no unread error field', (name, schema) => {
    const code = generateValidator(name);
    expect(schema.description).not.toBe('');
    expect(code).not.toContain(JSON.stringify(schema.description));
    expect(code).not.toMatch(/schemaPath:"/);
    expect(code).toContain('message:"');
    expect(code).toContain(`export const schemaId = ${JSON.stringify(schema.$id)};`);
  });
});

describe('what the generator leaves out of a validator', () => {
  // Only date-time is shipped; these must get the verdict ajv-formats gives.
  it.each([
    '2026-12-25T10:00:00Z', '2026-12-25t10:00:00.5+01:00', '2026-12-25 10:00:00-0230', '2024-02-29T00:00:00Z',
    '2026-02-29T00:00:00Z', '1900-02-29T00:00:00Z', '2026-13-01T00:00:00Z', '2026-04-31T00:00:00Z',
    '2026-12-31T23:59:60Z', '2027-01-01T00:59:60+01:00', '2026-12-31T22:59:60Z', '2026-12-25T24:00:00Z',
    '2026-12-25T10:00:00', '2026-12-25T10:00:00+24:00', '2026-12-25', 'yesterday', '',
  ])('judges the date-time %j as ajv-formats does', (value) => {
    const format = fullFormats['date-time'] as { validate: (s: string) => boolean };
    const capsule = capsules.RUN_A.capsule as unknown as Record<string, unknown>;
    expect(validateCapsule({ ...capsule, created_at: value }).ok).toBe(format.validate(value));
  });

  it('refuses a schema with a format it does not ship', () => {
    expect(() => requireKnownFormats('f = require("virtual:schema-formats").fullFormats["uri"]')).toThrow(/date-time/);
    expect(() => requireKnownFormats('f = require("virtual:schema-formats").fullFormats.uri')).toThrow(/date-time/);
  });

  it('keeps the property names of a schema object, and refuses any other read', () => {
    const code = 'const schema1 = {"type":"object","properties":{"a":{"type":"string"},"b":{"properties":{"c":{}}}}};'
      + 'func1.call(schema1.properties, key0); func1.call(schema1.properties.b.properties, key1);';
    expect(trimSchemaCopies(code)).toContain('const schema1 = {"properties":{"a":0,"b":{"properties":{"c":0}}}};');
    expect(() => trimSchemaCopies(`${code} x = schema1.type;`)).toThrow(/schema1/);
  });
});
