/**
 * Trust Center → exported Evidence Bundle → offline `nova verify`, against a real
 * `nova serve` (issue #271).
 *
 * tests/serve/test_trust_center_bundle_verify.py proves the offline check in-process.
 * This spec closes the remaining gap: the bundle comes out of the REAL server through
 * the routes the dashboard calls, is downloaded by the browser, and the exact command
 * the Trust Center displays is then run on it with the CLI, in a separate process with
 * a clean environment (fresh HOME/XDG/NOVAFABRIC_HOME, no NOVA* variable, private
 * audit log; see offlineCliEnv in serve-fixture.ts).
 *
 *   - export:   POST /api/evidence/{run_id} {confirmed: true}  (api.exportEvidence, the
 *               Runs tab "export" action)
 *   - download: the Evidence tab's "Download bundle for run …" button
 *               (POST /api/evidence/{id}/download-ticket, then GET …/download?ticket=)
 *   - command:  the Trust Center's "Exported Evidence Bundle" line,
 *               `nova verify <bundle>.zip` (trust/checks.ts bundleVerifyCommand)
 *
 * The Trust Center only DISPLAYS that command; it holds no verdict on a bundle, so the
 * tampered case cannot be checked there. The Evidence tab does show one (its Verify
 * button runs the same verifier server-side), so the tampered copy is checked there.
 *
 * Skipped (not failed) when no browser or no novafabric interpreter is available,
 * except under NOVA_E2E_REQUIRED=1 (CI), as in serve-smoke.spec.ts.
 */
import { spawnSync } from 'node:child_process';
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { basename, dirname, join } from 'node:path';
import { crc32, deflateRawSync, inflateRawSync } from 'node:zlib';
import { test, expect, type APIRequestContext, type Page } from '@playwright/test';
import { offlineCliEnv, pythonBin, skipReason, startServer, type LiveServer, seedConnection } from './serve-fixture';

const reason = skipReason();
if (reason !== null && process.env.NOVA_E2E_REQUIRED === '1') {
  throw new Error(`live Trust Center export/verify is required here but cannot run: ${reason}`);
}

/** What the Trust Center shows for an exported bundle (trust/checks.ts BUNDLE_PLACEHOLDER). */
const BUNDLE_PLACEHOLDER = '<bundle>.zip';
/** As it stands in the line: quoted, as a shell would write to a file named `.zip`. */
const BUNDLE_WORD = `'${BUNDLE_PLACEHOLDER}'`;
/** The member the tamper test edits: the capsule manifest inside the bundle. */
const CAPSULE_MEMBER = 'run-capsule/capsule.yaml';
/** Bundle id (file stem) of the tampered copy placed in the server's evidence dir. */
const TAMPERED_ID = 'tampered-copy';

// ── a minimal ZIP member rewriter (no ZIP dependency in package.json) ──────────

const EOCD_SIG = 0x06054b50;
const CEN_SIG = 0x02014b50;
const LOC_SIG = 0x04034b50;

/**
 * `zip` rebuilt with `member`'s uncompressed bytes replaced by `edit(bytes)`. The member
 * is re-deflated and its CRC-32 and sizes are recomputed, so the archive stays a valid
 * ZIP: the verifier must catch the change through the bundle's own digests, not through
 * a broken archive. Every other member is copied byte for byte; extra fields, comments
 * and data descriptors are dropped. No ZIP64 (an exported test bundle is small).
 */
function rewriteZipMember(zip: Buffer, member: string, edit: (data: Buffer) => Buffer): Buffer {
  let eocd = -1;
  for (let i = zip.length - 22; i >= Math.max(0, zip.length - 22 - 0xffff); i--) {
    if (zip.readUInt32LE(i) === EOCD_SIG) {
      eocd = i;
      break;
    }
  }
  if (eocd < 0) throw new Error('not a ZIP: no end-of-central-directory record');
  const entries = zip.readUInt16LE(eocd + 10);
  const cdOffset = zip.readUInt32LE(eocd + 16);
  if (entries === 0xffff || cdOffset === 0xffffffff) throw new Error('ZIP64 archives are not handled');

  const locals: Buffer[] = [];
  const central: Buffer[] = [];
  let offset = 0;
  let p = cdOffset;
  let found = false;
  for (let n = 0; n < entries; n++) {
    if (zip.readUInt32LE(p) !== CEN_SIG) throw new Error(`bad central directory entry at byte ${p}`);
    const flags = zip.readUInt16LE(p + 8) & ~0x08; // no data descriptor: sizes are in the header
    const method = zip.readUInt16LE(p + 10);
    let crc = zip.readUInt32LE(p + 16);
    const compressedSize = zip.readUInt32LE(p + 20);
    let size = zip.readUInt32LE(p + 24);
    const nameLen = zip.readUInt16LE(p + 28);
    const extraLen = zip.readUInt16LE(p + 30);
    const commentLen = zip.readUInt16LE(p + 32);
    const localAt = zip.readUInt32LE(p + 42);
    const name = Buffer.from(zip.subarray(p + 46, p + 46 + nameLen));
    if (zip.readUInt32LE(localAt) !== LOC_SIG) throw new Error(`bad local header at byte ${localAt}`);
    const start = localAt + 30 + zip.readUInt16LE(localAt + 26) + zip.readUInt16LE(localAt + 28);
    let data: Buffer = Buffer.from(zip.subarray(start, start + compressedSize));

    if (name.toString('utf8') === member) {
      if (method !== 0 && method !== 8) throw new Error(`${member}: compression method ${method} is not handled`);
      const edited = edit(method === 8 ? inflateRawSync(data) : data);
      data = method === 8 ? deflateRawSync(edited) : edited;
      crc = crc32(edited) >>> 0;
      size = edited.length;
      found = true;
    }

    const loc = Buffer.alloc(30);
    loc.writeUInt32LE(LOC_SIG, 0);
    loc.writeUInt16LE(zip.readUInt16LE(p + 6), 4); // version needed to extract
    loc.writeUInt16LE(flags, 6);
    loc.writeUInt16LE(method, 8);
    loc.writeUInt16LE(zip.readUInt16LE(p + 12), 10); // mod time
    loc.writeUInt16LE(zip.readUInt16LE(p + 14), 12); // mod date
    loc.writeUInt32LE(crc, 14);
    loc.writeUInt32LE(data.length, 18);
    loc.writeUInt32LE(size, 22);
    loc.writeUInt16LE(nameLen, 26);
    loc.writeUInt16LE(0, 28);
    locals.push(loc, name, data);

    const cen = Buffer.from(zip.subarray(p, p + 46));
    cen.writeUInt16LE(flags, 8);
    cen.writeUInt32LE(crc, 16);
    cen.writeUInt32LE(data.length, 20);
    cen.writeUInt32LE(size, 24);
    cen.writeUInt16LE(0, 30); // extra length
    cen.writeUInt16LE(0, 32); // comment length
    cen.writeUInt32LE(offset, 42);
    central.push(cen, name);

    offset += 30 + nameLen + data.length;
    p += 46 + nameLen + extraLen + commentLen;
  }
  if (!found) throw new Error(`${member} is not in the archive`);

  const cd = Buffer.concat(central);
  const end = Buffer.alloc(22);
  end.writeUInt32LE(EOCD_SIG, 0);
  end.writeUInt16LE(entries, 8);
  end.writeUInt16LE(entries, 10);
  end.writeUInt32LE(cd.length, 12);
  end.writeUInt32LE(offset, 16);
  return Buffer.concat([...locals, cd, end]);
}

/** A copy of `data` with its first byte flipped. */
function flipFirstByte(data: Buffer): Buffer {
  if (data.length === 0) throw new Error('cannot flip a byte of an empty member');
  const out = Buffer.from(data);
  out.writeUInt8(out.readUInt8(0) ^ 0x01, 0);
  return out;
}

// ── the live suite ─────────────────────────────────────────────────────────────

interface Exported {
  runId: string;
  /** The bundle as the server wrote it (`bundle_path` from the export response). */
  serverPath: string;
  /** The bundle as the browser downloaded it. */
  downloaded: string;
}

test.describe('live Trust Center: exported Evidence Bundle verifies offline (#271)', () => {
  test.skip(reason !== null, reason ?? '');
  test.describe.configure({ mode: 'serial' });

  let server: LiveServer;
  let scratch = '';
  let exported: Exported | null = null;

  test.beforeAll(async ({}, testInfo) => {
    // One sealed capture: `nova seal init` runs in the throwaway home before seeding.
    server = await startServer(1, {
      seal: true,
      logFile: join(testInfo.project.outputDir, 'nova-serve-trust-export.log'),
    });
    scratch = mkdtempSync(join(tmpdir(), 'nova-live-auditor-'));
  });
  test.afterAll(async () => {
    await server?.stop();
    if (scratch) rmSync(scratch, { recursive: true, force: true });
  });

  const auth = () => ({ Authorization: `Bearer ${server.token}` });
  const open = async (page: Page, query: string) => {
    await seedConnection(page, server);
    await page.goto(`${server.base}/dashboard?${query}`);
  };

  /** `nova <args>` run by an auditor: separate process, clean env, empty cwd. */
  const auditorNova = (args: string[]) => {
    const root = mkdtempSync(join(scratch, 'auditor-'));
    const cwd = join(root, 'cwd');
    mkdirSync(cwd);
    const r = spawnSync(pythonBin(), ['-m', 'novafabric.cli.main', ...args], {
      cwd,
      env: offlineCliEnv(root),
      encoding: 'utf8',
      timeout: 120_000,
    });
    const stdout = r.stdout ?? '';
    const stderr = r.stderr ?? '';
    return { status: r.status, stdout, stderr, all: `${stdout}\n${stderr}${r.error ? `\n${r.error}` : ''}` };
  };

  /** The command the Trust Center shows for an exported bundle, with the placeholder filled in. */
  const filledIn = (displayed: string, bundle: string): string[] => {
    const argv = displayed.trim().split(/\s+/);
    expect(argv).toEqual(['nova', 'verify', BUNDLE_WORD]);
    return argv.slice(1).map((a) => (a === BUNDLE_WORD ? bundle : a));
  };

  /** The seeded run's id, from the real runs list. */
  const seededRunId = async (request: APIRequestContext): Promise<string> => {
    const r = await request.get(`${server.base}/api/runs`, { headers: auth() });
    expect(r.ok()).toBeTruthy();
    const body = (await r.json()) as { runs?: Array<{ run_id?: string }> };
    expect(body.runs ?? []).toHaveLength(1);
    const runId = String(body.runs?.[0]?.run_id ?? '');
    expect(runId).not.toBe('');
    return runId;
  };

  /** Export through the server's route, then download through the Evidence tab's button. */
  const exportAndDownload = async (page: Page, request: APIRequestContext, runId: string): Promise<Exported> => {
    const r = await request.post(`${server.base}/api/evidence/${encodeURIComponent(runId)}`, {
      headers: auth(),
      data: { confirmed: true },
    });
    expect(r.status(), await r.text()).toBe(200);
    const body = (await r.json()) as { ok?: boolean; bundle_path?: string; size_bytes?: number };
    expect(body.ok).toBe(true);
    expect(body.size_bytes ?? 0).toBeGreaterThan(0);
    const serverPath = String(body.bundle_path ?? '');
    expect(basename(serverPath)).toBe(`${runId}.zip`);

    await open(page, 'tab=evidence');
    await expect(page.getByRole('region', { name: 'Evidence bundles' })).toBeVisible();
    const row = page.locator('tr', { has: page.locator(`[id="evidence-select-${runId}"]`) });
    await expect(row).toHaveCount(1);
    const [download] = await Promise.all([
      page.waitForEvent('download'),
      row.getByRole('button', { name: `Download bundle for run ${runId}`, exact: true }).click(),
    ]);
    expect(await download.failure()).toBeNull();
    expect(download.suggestedFilename()).toMatch(/\.zip$/);
    // A fixed local name: the server-suggested one is not used as a path.
    const downloaded = join(scratch, 'download', 'evidence-bundle.zip');
    mkdirSync(dirname(downloaded), { recursive: true });
    await download.saveAs(downloaded);
    return { runId, serverPath, downloaded };
  };

  test('the Trust Center shows `nova verify <bundle>.zip`, and that command passes on the downloaded bundle', async ({
    page,
    request,
  }) => {
    const runId = await seededRunId(request);

    // Trust Center (Runs → Integrity) for the seeded, sealed run.
    await open(page, `tab=runs&run=${encodeURIComponent(runId)}&view=integrity`);
    await page.getByRole('button', { name: 'Verify seal', exact: true }).click();
    await expect(page.getByTestId('trust-checks')).toBeVisible();
    // The run really is sealed: its signature check passed on the server.
    await expect(page.getByTestId('trust-check-signature')).toHaveAttribute('data-status', 'passed');
    const command = page.getByTestId('trust-bundle-command').locator('code');
    await expect(command).toHaveText(`nova verify ${BUNDLE_WORD}`);
    const displayed = (await command.textContent()) ?? '';

    exported = await exportAndDownload(page, request, runId);
    const bytes = readFileSync(exported.downloaded);
    expect(bytes.length).toBeGreaterThan(0);
    expect(bytes.subarray(0, 4).equals(Buffer.from([0x50, 0x4b, 0x03, 0x04]))).toBe(true); // "PK\3\4"
    // The browser got exactly the bundle the server exported.
    expect(bytes.equals(readFileSync(exported.serverPath))).toBe(true);

    // The displayed command, run for real by an auditor with nothing but the ZIP.
    const res = auditorNova(filledIn(displayed, exported.downloaded));
    expect(res.status, res.all).toBe(0);
    expect(res.stdout).toContain(`Evidence Bundle verification: ${basename(exported.downloaded)}`);
    // The CLI's own verdict line, exactly: not the weaker "PASSED — signed content only".
    const lines = res.stdout.split('\n').map((l) => l.trim());
    expect(lines).toContain('Evidence Bundle verification PASSED');
    expect(res.stdout).not.toContain('signed content only');
    // It claims consistency under the key shipped in the bundle, not a known signer.
    expect(res.stdout).toContain('signer not pinned');
    expect(res.all).not.toContain('Traceback');
  });

  test('one flipped byte in the capsule file: `nova verify` fails, and the Evidence tab never shows a pass', async ({
    page,
    request,
  }) => {
    const runId = exported?.runId ?? (await seededRunId(request));
    const bundle = exported ?? (await exportAndDownload(page, request, runId));

    const original = readFileSync(bundle.downloaded);
    const tampered = rewriteZipMember(original, CAPSULE_MEMBER, flipFirstByte);
    expect(tampered.equals(original)).toBe(false);
    const tamperedPath = join(scratch, 'tampered', `${TAMPERED_ID}.zip`);
    mkdirSync(dirname(tamperedPath), { recursive: true });
    writeFileSync(tamperedPath, tampered);

    // The same displayed command, on the tampered copy: the verifier's own exit 1,
    // naming the edited member (a well-formed ZIP, so this is the digest check).
    const res = auditorNova(filledIn(`nova verify ${BUNDLE_WORD}`, tamperedPath));
    expect(res.status, res.all).toBe(1);
    expect(res.stdout).toContain('Evidence Bundle verification FAILED');
    expect(res.stdout).toContain(`modified: ${CAPSULE_MEMBER}`);
    expect(res.stdout).not.toContain('Evidence Bundle verification PASSED');
    expect(res.all).not.toContain('Traceback');

    // The Trust Center has no bundle verdict to check (it only displays the command).
    // The Evidence tab does: put the tampered copy beside the real one on this
    // throwaway server and verify it there.
    copyFileSync(tamperedPath, join(dirname(bundle.serverPath), `${TAMPERED_ID}.zip`));
    await open(page, 'tab=evidence');
    await expect(page.getByRole('region', { name: 'Evidence bundles' })).toBeVisible();
    const row = page.locator('tr', { has: page.locator(`[id="evidence-select-${TAMPERED_ID}"]`) });
    await expect(row).toHaveCount(1);
    await expect(row).toContainText('Manifest hash mismatch'); // list-level verdict: not verified
    await row.getByRole('button', { name: 'Verify', exact: true }).click();
    const badges = row.locator('span');
    await expect(badges.filter({ hasText: /^invalid ✗/ })).toHaveCount(1);
    await expect(badges.filter({ hasText: /^valid ✓/ })).toHaveCount(0);
  });
});
