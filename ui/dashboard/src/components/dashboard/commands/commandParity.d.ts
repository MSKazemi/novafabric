// scripts/command-parity.mjs packs commandParity.json into this module at build time.
declare module 'virtual:command-parity' {
  const parity: Record<string, { status: string; tab?: string; reason?: string }>;
  export default parity;
}
