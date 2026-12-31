/**
 * What the console leaves in a browser: web storage and the developer console. Neither
 * may take a token, a prompt or other captured content, so every write is listed here
 * with what it holds. A new one fails this test until someone has read what it writes.
 */
import { readdirSync, readFileSync } from 'node:fs';
import { join, relative } from 'node:path';
import { describe, expect, it } from 'vitest';

const ROOT = join(__dirname, '../..');
const SOURCES = ['src', '../../packages/nova-dashboard/src'];

function calls(pattern: RegExp): string[] {
  return SOURCES.flatMap((dir) => readdirSync(join(ROOT, dir), { recursive: true, encoding: 'utf8' })
    .filter((f) => /\.(ts|tsx|astro)$/.test(f))
    .flatMap((f) => {
      const path = join(ROOT, dir, f);
      return [...readFileSync(path, 'utf8').matchAll(pattern)]
        .map((m) => `${relative(ROOT, path)} ${m[1]}`);
    })).sort();
}

describe('web storage', () => {
  it('is written only with these keys', () => {
    expect(calls(/\.setItem\(\s*([\w.]+(?:\[\w+\])?(?:\(\w+\))?|'[^']*')/g)).toEqual([
      // Where the server is, the page key of the cookie session (never a token), and two
      // marks that are removed at once to tell other tabs about a Disconnect or about a
      // sign-in with another token.
      'src/lib/api.ts BASE_KEY',
      'src/lib/api.ts BASE_KEY',
      'src/lib/api.ts DISCONNECT_KEY',
      'src/lib/api.ts SIGN_IN_CHANGED_KEY',
      'src/lib/api.ts TOKEN_KEY',
      // The topology viewer's copy, in its own tab, of the page key of a cookie session.
      '../../packages/nova-dashboard/src/auth/serveToken.ts SESSION_TOKEN_KEY',
      // Identifiers of runs and assets: removed at Disconnect.
      'src/components/dashboard/tabs/HomeTab.tsx RESUME_KEY',
      'src/lib/diffUrlState.ts SESSION_KEY',
      'src/lib/evidenceCart.ts STORAGE_KEY',
      // The user's own views and interface settings.
      'src/components/dashboard/AppearancePanel.tsx ACCENT_KEY',
      'src/components/dashboard/AppearancePanel.tsx DENSITY_KEY',
      'src/components/dashboard/AppearancePanel.tsx THEME_KEY',
      "src/components/dashboard/Sidebar.tsx 'novafabric.sidebar-groups'",
      "src/components/dashboard/Sidebar.tsx 'novafabric.sidebar-groups'",
      'src/components/dashboard/VersionDiagnostics.tsx DISMISS_KEY',
      'src/components/dashboard/tabs/runs/MoreFilters.tsx KEY',
      'src/components/layout/ThemeToggle.tsx STORAGE_KEY',
      'src/lib/layout.ts COLLAPSED_KEY[layout]',
      'src/lib/layout.ts LAYOUT_KEY',
      'src/lib/layout.ts STARTING_VIEW_KEY',
      'src/lib/savedViews.ts storageKeyFor(namespace)',
      'src/lib/shortcuts.ts SINGLE_KEY_SHORTCUTS_KEY',
    ].sort());
  });

  it('has no other store: no database, cache or script-made cookie', () => {
    expect(calls(/\b(indexedDB|caches\.open|document\.cookie)\b/g)).toEqual([]);
  });
});

describe('the developer console', () => {
  it('takes only these messages', () => {
    expect(calls(/\bconsole\.(log|info|warn|error|debug|trace|table|dir)\(/g)).toEqual([
      // A view that crashed: the error and the component stack, no props.
      'src/components/ui/ErrorBoundary.tsx error',
      // The topology viewer's frames that did not parse.
      '../../packages/nova-dashboard/src/tdp/client.ts error',
      '../../packages/nova-dashboard/src/tdp/client.ts error',
      '../../packages/nova-dashboard/src/tdp/client.ts error',
      '../../packages/nova-dashboard/src/tdp/client.ts error',
    ].sort());
  });
});
