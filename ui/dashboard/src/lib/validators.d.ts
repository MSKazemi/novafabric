// Generated at build time by scripts/ajv-standalone.mjs.
declare module 'virtual:capsule-validators' {
  interface Validator {
    (data: unknown): boolean;
    errors?: import('ajv/dist/2020.js').ErrorObject[] | null;
  }
  export const validateCapsule: Validator;
  export const validateDiff: Validator;
}
