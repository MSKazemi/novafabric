package novafabric.defaults.evidence_export

default allow := false

allow if {
    input.resource.redaction_proof_present == true
    skips_ok
}

# A proof the seal does not cover is never "present"; only the waiver passes it.
allow if {
    input.resource.redaction_proof_uncovered == true
    input.resource.unsafe_skips_waived == true
}

skips_ok if input.resource.unsafe_skips == 0

skips_ok if input.resource.unsafe_skips_waived == true
