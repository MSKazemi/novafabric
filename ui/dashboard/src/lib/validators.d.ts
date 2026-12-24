// Generated at build time by scripts/ajv-standalone.mjs, one module per schema.
declare module 'virtual:schema-validator/*' {
  /** What the generated code keeps of an Ajv error: the parts lib/validate.ts reads. */
  type SchemaError = Pick<import('ajv/dist/2020.js').ErrorObject, 'instancePath' | 'message' | 'keyword'>;
  export const validate: {
    (data: unknown): boolean;
    errors?: SchemaError[] | null;
  };
  /** The schema's `$id`. */
  export const schemaId: string;
}
