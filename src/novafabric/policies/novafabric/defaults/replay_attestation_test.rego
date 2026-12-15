package novafabric.defaults.replay_attestation_test

import data.novafabric.defaults.replay_attestation

# The gate reads facts the input builder (evidence/replay_gate.py) verified. A class string
# alone is never enough; see the Python tests for the builder.

verified := {"signature_verified": true, "comparison_verified": true, "certificate_sha256": "cc"}

unmeasured := {"signature_verified": true, "comparison_verified": false, "certificate_sha256": "cc"}

exception := {"verified": true, "maker": "key-a", "checker": "key-b", "certificate_sha256": "cc"}

inp(cls, evidence) := {"action": "replay_attestation", "resource": {
	"replay_attestation": {"determinism_class": cls},
	"replay_evidence": evidence,
}}

inp_exc(cls, evidence, exc) := {"action": "replay_attestation", "resource": {
	"replay_attestation": {"determinism_class": cls},
	"replay_evidence": evidence,
	"replay_exception": exc,
}}

test_allow_bit_exact_with_verified_comparison if {
	replay_attestation.allow with input as inp("BIT_EXACT", verified)
	replay_attestation.equivalence_established with input as inp("BIT_EXACT", verified)
	replay_attestation.basis == "measured_equivalence" with input as inp("BIT_EXACT", verified)
}

test_allow_bounded_only_with_verified_comparison if {
	replay_attestation.allow with input as inp("BOUNDED_EQUIVALENT", verified)
	not replay_attestation.allow with input as inp("BOUNDED_EQUIVALENT", unmeasured)
}

# A class string with no comparison evidence (every certificate signed before the
# comparison existed) is not equivalence.
test_deny_bit_exact_class_string_alone if {
	not replay_attestation.allow with input as {
		"action": "replay_attestation",
		"resource": {"replay_attestation": {"determinism_class": "BIT_EXACT"}},
	}
}

test_deny_legacy_bit_exact_without_comparison if {
	not replay_attestation.allow with input as inp("BIT_EXACT", unmeasured)
	not replay_attestation.equivalence_established with input as inp("BIT_EXACT", unmeasured)
}

test_deny_bit_exact_when_signature_not_verified if {
	not replay_attestation.allow with input as inp("BIT_EXACT", {"signature_verified": false, "comparison_verified": true})
}

test_deny_a_typed_in_flag_without_evidence_block if {
	not replay_attestation.allow with input as {
		"action": "replay_attestation",
		"resource": {"replay_attestation": {"determinism_class": "BIT_EXACT", "comparison_verified": true}},
	}
}

test_deny_non_deterministic_by_default if {
	not replay_attestation.allow with input as inp("NON_DETERMINISTIC", verified)
}

test_deny_missing_or_null_attestation if {
	not replay_attestation.allow with input as {"action": "replay_attestation", "resource": {}}
	not replay_attestation.allow with input as {
		"action": "replay_attestation",
		"resource": {"replay_attestation": null, "replay_evidence": null},
	}
}

# Exceptions: a verified approval by a different key, bound to this certificate.
test_allow_non_deterministic_with_verified_exception if {
	replay_attestation.allow with input as inp_exc("NON_DETERMINISTIC", verified, exception)
}

test_exception_is_not_equivalence if {
	replay_attestation.allow with input as inp_exc("BIT_EXACT", unmeasured, exception)
	not replay_attestation.equivalence_established with input as inp_exc("BIT_EXACT", unmeasured, exception)
	replay_attestation.basis == "exception" with input as inp_exc("BIT_EXACT", unmeasured, exception)
}

test_deny_self_approved_exception if {
	not replay_attestation.allow with input as inp_exc(
		"NON_DETERMINISTIC", verified,
		{"verified": true, "maker": "key-a", "checker": "key-a", "certificate_sha256": "cc"},
	)
}

test_deny_unverified_exception if {
	not replay_attestation.allow with input as inp_exc(
		"NON_DETERMINISTIC", verified,
		{"verified": false, "maker": "key-a", "checker": "key-b", "certificate_sha256": "cc"},
	)
}

test_deny_exception_for_another_certificate if {
	not replay_attestation.allow with input as inp_exc(
		"NON_DETERMINISTIC", verified,
		{"verified": true, "maker": "key-a", "checker": "key-b", "certificate_sha256": "other"},
	)
}

test_deny_exception_when_signature_not_verified if {
	not replay_attestation.allow with input as inp_exc(
		"NON_DETERMINISTIC", {"signature_verified": false, "certificate_sha256": "cc"}, exception,
	)
}

test_deny_the_old_unverified_bypass_flag if {
	not replay_attestation.allow with input as {
		"action": "replay_attestation",
		"resource": {
			"replay_attestation": {"determinism_class": "NON_DETERMINISTIC"},
			"replay_evidence": verified,
			"bypass": {"signed": true, "maker": "alice", "checker": "bob"},
		},
	}
}

# Reasons keep measured equivalence and exceptions apart.
test_reason_measured_equivalence if {
	replay_attestation.reason == "measured equivalence: signature and comparison verified" with input as inp("BIT_EXACT", verified)
}

test_reason_exception_says_no_equivalence if {
	replay_attestation.reason == "approval exception: no equivalence established, approved by a different key" with input as inp_exc("NON_DETERMINISTIC", verified, exception)
}

test_reason_non_deterministic_means_no_guarantee if {
	replay_attestation.reason == "no determinism guarantee established (NON_DETERMINISTIC) and no verified exception" with input as inp("NON_DETERMINISTIC", verified)
}

test_reason_unverifiable_equivalence if {
	replay_attestation.reason == "equivalence claimed without verifiable comparison evidence, and no verified exception" with input as inp("BIT_EXACT", unmeasured)
}

test_reason_missing_attestation if {
	replay_attestation.reason == "replay attestation not present in policy input" with input as {"action": "replay_attestation", "resource": {}}
}

test_reason_unverified_signature if {
	replay_attestation.reason == "certificate signature not verified" with input as inp("BIT_EXACT", {"signature_verified": false})
}
