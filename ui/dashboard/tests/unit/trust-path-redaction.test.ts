/**
 * Trust Center summary — an unquoted local path whose last component contains
 * a space is redacted whole, and the words that merely follow a path stay.
 */
import { describe, expect, it } from 'vitest';
import { LOCAL_PATH, redactLocalPaths } from '@/components/dashboard/trust/checks';

describe('redactLocalPaths: last component with a space', () => {
  it.each([
    ['/home/alice/my capsules/run 1', LOCAL_PATH],
    ['NovaSeal config: /home/alice/My Documents: unreadable', `NovaSeal config: ${LOCAL_PATH}: unreadable`],
    ['C:\\Users\\alice\\My Documents', LOCAL_PATH],
    ['C:\\Users\\alice\\My Documents expired', `${LOCAL_PATH} expired`],
    ['cannot read /home/alice/run 1.yaml: no such file', `cannot read ${LOCAL_PATH}: no such file`],
    ['no anchor in /srv/run 7.', `no anchor in ${LOCAL_PATH}.`],
    ['(/home/alice/Run 2)', `(${LOCAL_PATH})`],
    ['- line\n/home/a/Run 1\nnext', `- line\n${LOCAL_PATH}\nnext`],
    ['/a/b x /c/d', `${LOCAL_PATH} x ${LOCAL_PATH}`],
  ])('redacts %j whole', (input, expected) => {
    expect(redactLocalPaths(input)).toBe(expected);
  });

  it.each([
    ['missing /home/alice/x.yaml in run', `missing ${LOCAL_PATH} in run`],
    ['/home/alice/novaseal.yaml Bad Config', `${LOCAL_PATH} Bad Config`],
    ['files under /srv/capsules differ', `files under ${LOCAL_PATH} differ`],
    ['the log at /var/lib/novaseal is stale', `the log at ${LOCAL_PATH} is stale`],
    ['anchor missing in /var/lib/novaseal at startup: retry', `anchor missing in ${LOCAL_PATH} at startup: retry`],
    ['/srv/run 3 files changed', `${LOCAL_PATH} 3 files changed`],
    ['/srv/x TSA response invalid', `${LOCAL_PATH} TSA response invalid`],
    ['/srv/run The end.', `${LOCAL_PATH} The end.`],
    ['/srv/run v1.2 ok', `${LOCAL_PATH} v1.2 ok`],
  ])('keeps the prose after the path in %j', (input, expected) => {
    expect(redactLocalPaths(input)).toBe(expected);
  });

  // A word after a path never takes the start of the next path (`C` of `C:\…`,
  // `~` of `~/…`), so that path is still redacted on its own.
  it.each([
    ['error at /home/u/a.yaml and C:\\Users\\mohsen\\secret.pem', `error at ${LOCAL_PATH} and ${LOCAL_PATH}`],
    ['read /home/u/x see ~/clients/acme/key.pem', `read ${LOCAL_PATH} see ${LOCAL_PATH}`],
    ['/srv/a C:\\Users\\mohsen\\k', `${LOCAL_PATH} ${LOCAL_PATH}`],
    ['copy /home/u/a.yaml to /srv/b.yaml', `copy ${LOCAL_PATH} to ${LOCAL_PATH}`],
  ])('redacts both paths in %j', (input, expected) => {
    expect(redactLocalPaths(input)).toBe(expected);
  });
});
