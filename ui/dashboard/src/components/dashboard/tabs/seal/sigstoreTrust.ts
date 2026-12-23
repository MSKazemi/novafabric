// The trust flags a Sigstore answer carries, in words. A Sigstore signature covers
// the manifest alone; these say what the capsule itself showed.

/** The additive trust fields of a sign or verify answer; absent on an older server. */
export interface SigstoreTrust {
  seal_check?: 'verified' | 'absent' | 'invalid';
  capture_incomplete?: boolean;
  capture_tampered?: string | null;
}

export function sealLine({ seal_check }: SigstoreTrust): string {
  switch (seal_check) {
    case 'verified':
      return 'Capsule seal: verified';
    case 'absent':
      return 'Capsule seal: not checked (the capsule carries no seal)';
    case 'invalid':
      return 'Capsule seal: FAILED';
    default:
      return 'Capsule seal: not checked (the server did not report it)';
  }
}

export function captureProblems({ capture_incomplete, capture_tampered }: SigstoreTrust): string[] {
  const found: string[] = [];
  if (capture_incomplete) {
    found.push('capture_incomplete: the capture stopped before it finished');
  }
  if (capture_tampered) {
    found.push(`capture_tampered: the capture recorded tampering by the workload (${capture_tampered})`);
  }
  return found;
}
