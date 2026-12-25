/**
 * `tests/fixtures/dashboard/trust-commands.json` lists the commands the Trust Center shows.
 * The Python tests run each one through the real CLI (tests/serve/_trust_commands.py), so
 * the list has to be what the page writes, no more and no less.
 */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { expect, it } from 'vitest';

import { BUNDLE_PLACEHOLDER, bundleVerifyCommand, validateCommand, verifyCommands } from '@/components/dashboard/trust/checks';

const FIXTURE = join(__dirname, '../../../../tests/fixtures/dashboard/trust-commands.json');
const DIR = '/capsules/run-1';

it('lists every command the Trust Center shows, as it is shown', () => {
  const shown = { ...verifyCommands(DIR), validateCommand: validateCommand(DIR), bundleVerifyCommand: bundleVerifyCommand() };
  const templates = Object.fromEntries(
    Object.entries(shown).map(([key, line]) => [key, line.replace(DIR, '{artifact}').replace(`'${BUNDLE_PLACEHOLDER}'`, '{artifact}')]),
  );
  expect(JSON.parse(readFileSync(FIXTURE, 'utf8'))).toEqual(templates);
});
