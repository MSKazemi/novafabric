/**
 * Proof status in a real browser (issue #261): the dashboard never shows a
 * run as verified, or a total as computed, when the server's answer says
 * otherwise.
 *
 * Unit suites pin the verdict logic (trust-checks, proof-status-loading-and-
 * error); this drives the production build end to end, through the same
 * mocked server as the other dashboard specs, for the answers a verifier or
 * an aggregate can give that must never read green:
 *
 * - a tampered capsule (the signature verifies, an evidence file does not);
 * - a verdict of `valid: true` sent with a failed signature check;
 * - a server that verified nothing and returned no verdict, and one that
 *   returned component checks but no verdict;
 * - a verify request that failed;
 * - an aggregate the server refused to compute, sent with totals anyway.
 */
import { test, expect, type Page } from '@playwright/test';
import { gotoDashboard, mockApi, type RouteSpec } from './fixtures/dashboard';

const RUN = 'run-001';
const capsule = {
  run_id: RUN, capsule_path: `/capsules/${RUN}`, manifest: { run_id: RUN },
  trace: [], model_calls: [], tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
};

/** `nova verify` on a capsule whose model-calls.jsonl changed after sealing. */
const TAMPERED = {
  sealed: true, configured: true, capsule_id: 'c0ffee', valid: false,
  errors: ['evidence file model-calls.jsonl: sha256 does not match the sealed digest'],
  signature_ok: true, pae_encoding: 'dsse-v1', signing_intent: null, signing_intent_status: 'signed',
  timestamp_ok: null, timestamp_present: false, timestamp_strict: false, timestamp_trust: 'absent',
  log_integrity_ok: true, log_inclusion: 'carried-proof', sealer_log: 'no-log', log_notes: [],
  unanchored_claims: [],
  capsule_binding_ok: false, capsule_id_ok: true, manifest_file: 'capsule.yaml',
  manifest_present: true, manifest_ok: true, unsealed_manifests: [], unsealed_refs: [],
  evidence_digests_present: true, evidence_digests_ok: false,
  binding_errors: ['evidence file model-calls.jsonl: sha256 does not match the sealed digest'],
  identity_trust: 'self-asserted', signer_subject: 'CN=sealer', local_seal_identity: true,
  ca_chain_checked: false, ca_chain_ok: null, ca_chain_reason: null,
  tsa_chain_checked: false, tsa_chain_ok: null, tsa_chain_reason: null,
  capture_tampered: null, special_entries: [],
};

async function verifyWith(page: Page, answer: RouteSpec) {
  await mockApi(page, {
    [`/api/runs/${RUN}`]: { body: capsule },
    [`/api/runs/${RUN}/verify`]: answer,
  });
  await gotoDashboard(page, `tab=runs&run=${RUN}&view=integrity`);
  await page.getByRole('button', { name: 'Verify seal' }).click();
  return page.getByRole('region', { name: 'Seal verification' });
}

/** Nothing in the panel may read as a passed verification. */
async function expectNothingVerified(page: Page) {
  await expect(page.getByText('Seal verified')).toHaveCount(0);
  await expect(page.getByText('Every check passed.')).toHaveCount(0);
}

test('a tampered capsule reads as failed, even though its signature verifies', async ({ page }) => {
  const panel = await verifyWith(page, { body: TAMPERED });

  await expect(panel.getByTestId('integrity-verdict')).toContainText('Seal verification FAILED');
  await expect(page.getByTestId('trust-verdict')).toContainText('Verification failed');
  await expect(page.getByRole('article', { name: 'Evidence binding (per-file sha256)' })).toContainText('Failed');
  await expect(panel.getByText(/model-calls\.jsonl: sha256 does not match/).first()).toBeVisible();
  await expectNothingVerified(page);
});

test('valid: true with a failed signature does not read as verified', async ({ page }) => {
  const panel = await verifyWith(page, {
    body: {
      ...TAMPERED, valid: true, errors: [], signature_ok: false,
      capsule_binding_ok: true, evidence_digests_ok: true, binding_errors: [],
    },
  });

  await expect(panel.getByTestId('integrity-verdict')).toContainText('Seal verification FAILED');
  await expect(page.getByTestId('trust-verdict')).toContainText('Verification failed');
  await expect(page.getByRole('article', { name: 'Signature (DSSE ECDSA P-256)' })).toContainText('Failed');
  await expectNothingVerified(page);
});

test('component checks without a verdict read "No verdict", not verified', async ({ page }) => {
  // Component fields present, `valid` absent: the Integrity headline renders and
  // must say "No verdict", as the Trust Center does, never "Seal verified".
  const panel = await verifyWith(page, {
    body: { sealed: true, configured: true, signature_ok: true, timestamp_ok: null, log_integrity_ok: true },
  });

  const headline = panel.getByTestId('integrity-verdict');
  await expect(headline).toContainText('No verdict');
  await expect(headline).toHaveAttribute('data-headline', 'no-verdict');
  await expect(page.getByTestId('trust-verdict')).toContainText('No verdict');
  await expect(panel.getByText('RFC 3161 timestamp').locator('..')).toContainText('not checked');
  await expectNothingVerified(page);
});

test('a server that returns no verdict shows no passed check', async ({ page }) => {
  await verifyWith(page, { body: { sealed: true, configured: true } });

  await expect(page.getByTestId('trust-verdict')).toContainText('No verdict');
  const list = page.getByRole('list', { name: 'Verification checks' });
  await expect(list.getByRole('article').first()).toBeVisible();
  await expect(list.locator('[data-status="passed"]')).toHaveCount(0);
  await expectNothingVerified(page);
});

test('a failed verify request shows the error and no verdict', async ({ page }) => {
  const panel = await verifyWith(page, { status: 500, body: { detail: 'verifier unavailable' } });

  await expect(panel.getByRole('alert')).toContainText('verifier unavailable');
  await expect(panel.getByTestId('integrity-verdict')).toHaveCount(0);
  await expect(page.getByTestId('trust-checks')).toHaveCount(0);
  await expectNothingVerified(page);
});

test('a refused aggregate shows the refusal, not the totals sent with it', async ({ page }) => {
  await mockApi(page, {
    '/api/analytics/summary': {
      body: {
        // An inconsistent answer on purpose: refused, yet carrying numbers.
        buckets: [{ bucket: '2026-11-27', run_count: 12480, failed_count: 0 }],
        totals: { run_count: 12480, failed_count: 0, model_call_count: 0, tool_call_count: 0 },
        since: null,
        until: null,
        aggregate: {
          computable: false,
          condition: 'truncated_source',
          reason: 'The run index is behind the capsules on disk.',
          remedy: 'Rebuild the index, then reload.',
        },
      },
    },
  });
  await gotoDashboard(page, 'tab=runs');

  const strip = page.getByTestId('aggregate-strip');
  await expect(strip.getByTestId('aggregate-strip-refusal')).toContainText('The run index is behind the capsules on disk.');
  await expect(strip.getByTestId('aggregate-totals')).toHaveCount(0);
  await expect(strip.getByText(/12[.,\s]?480/)).toHaveCount(0);
  for (const name of ['runs', 'failed', 'p95']) {
    await expect(strip.getByRole('button', { name, exact: true })).toBeDisabled();
  }
});
