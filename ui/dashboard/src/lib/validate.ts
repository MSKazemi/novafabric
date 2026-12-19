/**
 * In-browser JSON-Schema validation. The schemas are the same files committed
 * under /schemas/ in the main repo — vendored into the bundle so the showcase
 * page proves the format is real, not marketing.
 *
 * The validators are compiled at build time (scripts/ajv-standalone.mjs), so
 * validating needs no `Function`/`eval`.
 */

import type { ErrorObject } from 'ajv/dist/2020.js';
import {
  validateCapsule as runCapsuleValidator,
  validateDiff as diffReportValidator,
} from 'virtual:capsule-validators';
import { schemas } from './fixtures';

export interface ValidationResult {
  ok: boolean;
  schemaVersion: string;
  errors?: Array<{ path: string; message: string; keyword: string }>;
  durationMs: number;
}

function run(
  validate: typeof runCapsuleValidator,
  schema: object,
  fallbackVersion: string,
  data: unknown,
): ValidationResult {
  const schemaVersion = (schema as { $id?: string }).$id ?? fallbackVersion;
  const t0 = performance.now();
  const ok = validate(data);
  const durationMs = performance.now() - t0;
  if (ok) {
    return { ok: true, schemaVersion, durationMs };
  }
  return {
    ok: false,
    schemaVersion,
    durationMs,
    errors: (validate.errors ?? []).map((e: ErrorObject) => ({
      path: e.instancePath || '/',
      message: e.message ?? 'unknown error',
      keyword: e.keyword,
    })),
  };
}

export function validateCapsule(data: unknown): ValidationResult {
  return run(runCapsuleValidator, schemas.runCapsule, 'run-capsule.schema.json', data);
}

export function validateDiff(data: unknown): ValidationResult {
  return run(diffReportValidator, schemas.diffReport, 'diff-report.schema.json', data);
}
