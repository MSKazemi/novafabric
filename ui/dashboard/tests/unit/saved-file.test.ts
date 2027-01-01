import { describe, expect, it } from 'vitest';
import { auditReportFile, specFile } from '@/lib/savedFile';

describe('the file named beside a paste form', () => {
  it('takes the name an asset spec gives itself', () => {
    expect(specFile('name: my-agent\nversion: "1.0.0"')).toBe('my-agent.yaml');
    expect(specFile('version: "1"\r\nname: "triage"  # the bot\r\n')).toBe('triage.yaml');
  });

  it('falls back when the spec names nothing plain', () => {
    for (const yaml of ['', 'name: my agent', 'name: ../x', 'name: -rf', "name: a'b", 'owner:\n  name: nested']) {
      expect(specFile(yaml), yaml).toBe('spec.yaml');
    }
  });

  it('takes the report id of an audit report, and only a plain one', () => {
    expect(auditReportFile('{"report_id": "01J0REPORT"}')).toBe('01J0REPORT.json');
    for (const json of ['', '{', 'null', '{"report_id": 7}', '{"report_id": "a/b"}']) {
      expect(auditReportFile(json), json).toBe('audit-report.json');
    }
  });
});
