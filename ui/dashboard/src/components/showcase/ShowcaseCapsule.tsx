import CapsuleInspector, { type CapsuleSample } from '../capsule/CapsuleInspector';
import { capsules } from '../../lib/fixtures';

const SAMPLE: CapsuleSample = {
  envLock: `# Showcase sample — not a recorded run
schema_version: 0.1.0
host:
  arch: x86_64
  os: Linux 6.14.0
  python: 3.12.4
  cpu_count: 16
  memory_bytes: 67108864000
  gpu: null
runtime:
  novafabric: 0.6.12
  openai: 1.55.0
  anthropic: 0.45.0
  mcp: 1.2.1
  pydantic: 2.10.4
  requests: 2.32.3
locale:
  LANG: C.UTF-8
  TZ: UTC
captured_at: "2026-04-15T10:00:00+00:00"`,
  redactionProof: `// Showcase sample — not a recorded run
{
  "schema_version": "0.1.0",
  "scanner": "novafabric.redact@0.6.12",
  "scanned_at": "2026-04-15T10:00:04+00:00",
  "findings": [],
  "rules_applied": [
    "openai.api_key",
    "anthropic.api_key",
    "github.token",
    "aws.access_key",
    "generic.password",
    "generic.bearer_token"
  ],
  "redaction_strategy": "replace-with-placeholder",
  "chain_hash": "a3f8c4e9b1d6f2a7c5e8b1d4f9a2c7e0b3d6f9a2c5e8b1d4f7a0c3e6b9d2f5"
}`,
  sizes: {
    'capsule.yaml': '1.8 KB',
    'trace.jsonl': '0.6 KB',
    'model-calls.jsonl': '1.2 KB',
    'tool-calls.jsonl': '0.9 KB',
    'env.lock': '4.7 KB',
    'redaction-proof.json': '1.9 KB',
  },
};

/** The capsule inspector over the showcase's sample run. */
export default function ShowcaseCapsule() {
  return <CapsuleInspector capsuleData={capsules.RUN_A} sample={SAMPLE} />;
}
