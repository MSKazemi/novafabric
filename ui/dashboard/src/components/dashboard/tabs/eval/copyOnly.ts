/**
 * The `nova eval` commands the Eval screen does not run, each with the reason.
 *
 * `line` is the command line its form builds with no value filled in. It is written
 * here so the screen does not load the whole command registry; a unit test compares
 * each line with what the form builds.
 */
export interface CopyOnly {
  command: string;
  line: string;
  why: string;
  /** A check says something about a score; a write changes a file or a store. */
  kind: 'check' | 'write';
}

export const COPY_ONLY: readonly CopyOnly[] = [
  {
    command: 'nova eval inter-rater',
    line: 'nova eval inter-rater --capsule ‹value›',
    why: 'How far the human raters agree. It reads a capsule directory, and the server offers no read for it yet.',
    kind: 'check',
  },
  {
    command: 'nova eval contamination-check',
    line: 'nova eval contamination-check ‹capsule›',
    why: 'Whether the benchmark is contaminated or superseded. It reads a capsule directory and a registry file, and the server offers no read for it yet.',
    kind: 'check',
  },
  {
    command: 'nova eval suite-chain verify',
    line: 'nova eval suite-chain verify ‹document›',
    why: 'Whether a task or scorer of the suite is missing or altered. It needs a suite document you hold, and the console cannot send a file yet.',
    kind: 'check',
  },
  {
    command: 'nova eval dataset-version verify',
    line: 'nova eval dataset-version verify ‹chain›',
    why: 'Whether the dataset split was swapped. It needs a chain file you hold, and the console cannot send a file yet.',
    kind: 'check',
  },
  {
    command: 'nova eval offline',
    line: 'nova eval offline --capsule ‹value› --check ‹value› --field output --records-file tool-calls.jsonl',
    why: 'A structural check of a stored run. It reads a capsule directory and check files, and with --emit-score it also writes.',
    kind: 'check',
  },
  {
    command: 'nova eval evidence-gate',
    line: 'nova eval evidence-gate ‹baseline› ‹candidate› --metric ‹value› --direction ‹value› --p0 0.9 --p1 0.7 --alpha 0.05 --beta 0.05',
    why: 'Pass, fail or unknown for a candidate, as a report only. It reads two experiments, and the server offers no read for it yet.',
    kind: 'check',
  },
  {
    command: 'nova eval score add',
    line: 'nova eval score add --card ‹value› --subject ‹value› --value ‹value› --value-type numeric --source judge --name score --subject-kind span',
    why: 'Appends a score to a log file. It changes state.',
    kind: 'write',
  },
  {
    command: 'nova eval score config add',
    line: 'nova eval score config add --name ‹value› --value-type ‹value› --description ‹value›',
    why: 'Registers a score definition, which cannot be changed later. It changes state.',
    kind: 'write',
  },
  {
    command: 'nova eval card new',
    line: 'nova eval card new --source ‹value› --card-id ‹value› --name ‹value› --version 0.1.0 --endpoint-ref env:NOVA_JUDGE_ENDPOINT --n 0 --metric cohen_kappa',
    why: 'Writes a new, unsigned card file on your machine.',
    kind: 'write',
  },
  {
    command: 'nova eval card sign',
    line: 'nova eval card sign ‹card-file›',
    why: 'Signs a card file with a private key on your machine. The console never takes a private key.',
    kind: 'write',
  },
  {
    command: 'nova eval card register',
    line: 'nova eval card register ‹card-file›',
    why: 'Adds a card to the registry from a card file you hold. It changes state.',
    kind: 'write',
  },
  {
    command: 'nova eval import-inspect',
    line: 'nova eval import-inspect ‹log› --capsule ‹value›',
    why: 'Adds scores to a capsule from a log file you hold. It changes state.',
    kind: 'write',
  },
  {
    command: 'nova eval export-inspect',
    line: 'nova eval export-inspect ‹capsule›',
    why: 'Writes a log file from a capsule directory.',
    kind: 'write',
  },
  {
    command: 'nova eval cost',
    line: 'nova eval cost ‹document›',
    why: 'Renders a cost document you hold, and the console cannot send a file yet.',
    kind: 'write',
  },
];
