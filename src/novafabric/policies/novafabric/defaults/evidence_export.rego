package novafabric.defaults.evidence_export

default allow := false

allow if {
    input.resource.redaction_proof_present == true
    skips_ok
}

skips_ok if input.resource.unsafe_skips == 0

skips_ok if input.resource.unsafe_skips_waived == true
