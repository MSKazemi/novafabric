package novafabric.defaults.replay_attestation

# Release gate for the deterministic replay attestation (ADR-0094 B, amended).
# Modeled on regression_gate.rego (ADR-0080 sibling).
#
# Status: library-only: a library policy, tested on its own. No CLI command or server route builds its input
# or evaluates it today (planned); it is not an automatic gate on any flow.
#
# A determinism class is a string; it proves nothing by itself. The gate allows on
# *measured equivalence* only when the input says the certificate's signature verified
# and its comparison was verified, and those two facts come from
# `evidence/replay_gate.py::build_replay_gate_input`, which checks them (verifies the
# signature, re-derives the digest pair from the original and replay capsules). Do not
# build this input by hand: a rule cannot tell a verified fact from a typed one.
#
#   BIT_EXACT, signature verified, comparison verified   -> allow (measured equivalence)
#   anything else with a verified approval exception     -> allow (exception; no
#                                                          equivalence is established)
#   everything else                                      -> deny
#
# A BIT_EXACT or BOUNDED_EQUIVALENT certificate with no verifiable comparison (every
# certificate signed before the comparison existed) is denied, as is NON_DETERMINISTIC,
# which means "no determinism guarantee established", not "found nondeterministic".
# BOUNDED_EQUIVALENT can pass only when the builder verified a comparison for it; no
# builder does today. An exception is a signed maker-checker approval: a different key
# approved this exact certificate. It is reported as an exception, never as equivalence.

default allow := false

default reason := "replay attestation missing, unverified or without a verifiable comparison"

default equivalence_established := false

default basis := "none"

class := input.resource.replay_attestation.determinism_class

# A missing key and an explicit null (the builder's output for an unverified certificate)
# are both "not present".
attestation_present if is_object(object.get(input, ["resource", "replay_attestation"], null))

signature_verified if {
	input.resource.replay_evidence.signature_verified == true
}

# Measured equivalence: a verified signature AND a verified comparison, for a class that
# claims equivalence.
measured_equivalence if {
	signature_verified
	class in {"BIT_EXACT", "BOUNDED_EQUIVALENT"}
	input.resource.replay_evidence.comparison_verified == true
}

# An approval exception: verified, bound to this certificate's payload, and approved by a
# key other than the one that signed the certificate.
valid_exception if {
	signature_verified
	exception := input.resource.replay_exception
	exception.verified == true
	exception.maker != null
	exception.checker != null
	exception.maker != exception.checker
	exception.certificate_sha256 == input.resource.replay_evidence.certificate_sha256
}

allow if measured_equivalence

allow if {
	not measured_equivalence
	valid_exception
}

equivalence_established if measured_equivalence

basis := "measured_equivalence" if measured_equivalence

basis := "exception" if {
	not measured_equivalence
	valid_exception
}

reason := "measured equivalence: signature and comparison verified" if {
	measured_equivalence
} else := "approval exception: no equivalence established, approved by a different key" if {
	valid_exception
} else := "replay attestation not present in policy input" if {
	not attestation_present
} else := "certificate signature not verified" if {
	not signature_verified
} else := "no determinism guarantee established (NON_DETERMINISTIC) and no verified exception" if {
	class == "NON_DETERMINISTIC"
} else := "equivalence claimed without verifiable comparison evidence, and no verified exception" if {
	class in {"BIT_EXACT", "BOUNDED_EQUIVALENT"}
}
