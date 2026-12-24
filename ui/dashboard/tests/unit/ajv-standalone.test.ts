// @vitest-environment node
// The generated validators ship in the dashboard's bundle, so the generator leaves out
// what the dashboard never reads. That must not touch what a validator accepts;
// validate-no-eval.test.ts compares the verdicts and errors with Ajv's own.
import { describe, expect, it } from 'vitest';
import { generateValidator, withoutAnnotations } from '../../scripts/ajv-standalone.mjs';
import { schemas } from '@/lib/fixtures';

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
