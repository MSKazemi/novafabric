/**
 * In-browser JSON-Schema validation. The schemas are the same files committed
 * under /schemas/ in the main repo — vendored into the bundle so the showcase
 * page proves the format is real, not marketing.
 *
 * The validators are compiled at build time (scripts/ajv-standalone.mjs), so
 * validating needs no `Function`/`eval`.
 */

import * as runCapsule from 'virtual:schema-validator/run-capsule';
import * as diffReport from 'virtual:schema-validator/diff-report';

export interface ValidationResult {
  ok: boolean;
  schemaVersion: string;
  errors?: Array<{ path: string; message: string; keyword: string }>;
  durationMs: number;
}

function run(
  validate: typeof runCapsule.validate,
  schemaVersion: string,
  data: unknown,
): ValidationResult {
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
    errors: (validate.errors ?? []).map((e) => ({
      path: e.instancePath || '/',
      message: e.message ?? 'unknown error',
      keyword: e.keyword,
    })),
  };
}

export function validateCapsule(data: unknown): ValidationResult {
  return run(runCapsule.validate, runCapsule.schemaId, data);
}

export function validateDiff(data: unknown): ValidationResult {
  return run(diffReport.validate, diffReport.schemaId, data);
}
