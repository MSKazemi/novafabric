import SealStatusNotice from '../../ui/SealStatusNotice';

interface Coverage {
  proof_not_covered_by_seal?: boolean;
  outside_seal_files?: string[];
  tampered_files?: string[];
  not_scanned?: string[];
  seal_status?: string;
  seal_reason?: string;
}

/** True when the recorded scan does not speak for the whole capsule, so it is never "clean". */
export function scanIsPartial(data: Coverage): boolean {
  return (
    Boolean(data.seal_status) ||
    data.proof_not_covered_by_seal === true ||
    (data.outside_seal_files?.length ?? 0) > 0 ||
    (data.tampered_files?.length ?? 0) > 0 ||
    (data.not_scanned?.length ?? 0) > 0
  );
}

type Verdict = Coverage & {
  findings_count?: { total?: number };
  findings?: unknown[];
  fail_on?: string | null;
  triggered?: boolean;
  triggered_count?: number;
};

/** The verdict of a secret scan in one sentence, for a status line: a FAIL says so. */
export function scanSpoken(data: Verdict): string {
  if (data.triggered && data.triggered_count === 0) {
    return 'Secret scan: FAIL, the seal does not vouch for everything it read.';
  }
  const total = data.findings_count?.total ?? data.findings?.length ?? 0;
  const found = total === 0 ? 'no findings' : `${total} finding${total === 1 ? '' : 's'}`;
  const head = data.triggered ? 'FAIL, ' : data.fail_on ? 'PASS, ' : '';
  const over = data.triggered ? `, ${data.triggered_count} at or above ${data.fail_on}` : '';
  const partial = scanIsPartial(data) ? ', but the seal does not cover everything' : '';
  return `Secret scan: ${head}${found}${over}${partial}.`;
}

const listed = (files: string[]) => `(${files.length}): ${files.slice(0, 10).join(', ')}`;

/** What a secret scan has to say about files and proofs the seal does not cover. */
export default function ScanCoverage({ data }: { data: Coverage }) {
  if (!scanIsPartial(data)) return null;
  const added = data.outside_seal_files ?? [];
  const tampered = data.tampered_files ?? [];
  const unread = data.not_scanned ?? [];
  return (
    <div data-testid="scan-not-covered" className="text-[10px] text-[var(--color-status-pending)] break-all">
      <SealStatusNotice source={data} />
      {data.proof_not_covered_by_seal && (
        <p>The seal does not cover redaction-proof.json: what it reports is not evidence.</p>
      )}
      {tampered.length > 0 && (
        <p className="text-[var(--color-status-failure)]">Tampered, changed since sealing {listed(tampered)}</p>
      )}
      {added.length > 0 && <p>Added after sealing, outside the seal, scanned now {listed(added)}</p>}
      {unread.length > 0 && <p>Not scanned {listed(unread)}</p>}
    </div>
  );
}
