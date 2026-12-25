/** Why the dashboard gives a command where a button could never work. */
export const DB_UPGRADE_REASON =
  'The dashboard API does not run schema migrations. Run this on the server host; --track, ' +
  '--backend and --revision choose what it migrates.';

export const JWKS_FLUSH_REASON =
  'nova serve checks no OIDC tokens, so it holds no signing keys to flush. nova server caches ' +
  'them: run this against it, with an admin token (--token), after rotating keys.';
