package novafabric.defaults.evidence_export_test

import data.novafabric.defaults.evidence_export

test_allow_clean if {
    evidence_export.allow with input as {
        "resource": {"redaction_proof_present": true, "unsafe_skips": 0},
    }
}

test_deny_missing_proof if {
    not evidence_export.allow with input as {
        "resource": {"redaction_proof_present": false, "unsafe_skips": 0},
    }
}

test_allow_waived_skips if {
    evidence_export.allow with input as {
        "resource": {"redaction_proof_present": true, "unsafe_skips": 2, "unsafe_skips_waived": true},
    }
}

test_deny_unwaived_skips if {
    not evidence_export.allow with input as {
        "resource": {"redaction_proof_present": true, "unsafe_skips": 2, "unsafe_skips_waived": false},
    }
}

test_deny_waived_without_proof if {
    not evidence_export.allow with input as {
        "resource": {"redaction_proof_present": false, "unsafe_skips": 2, "unsafe_skips_waived": true},
    }
}

test_allow_waived_uncovered_proof if {
    evidence_export.allow with input as {
        "resource": {"redaction_proof_present": false, "redaction_proof_uncovered": true, "unsafe_skips": 1, "unsafe_skips_waived": true},
    }
}

test_deny_unwaived_uncovered_proof if {
    not evidence_export.allow with input as {
        "resource": {"redaction_proof_present": false, "redaction_proof_uncovered": true, "unsafe_skips": 1, "unsafe_skips_waived": false},
    }
}
