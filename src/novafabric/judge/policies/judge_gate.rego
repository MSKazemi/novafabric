package novafabric.judge

import rego.v1

# Deny promotion if inter-judge kappa is below threshold
deny contains reason if {
    input.judgment.inter_judge_agreement != null
    input.judgment.inter_judge_agreement < 0.6
    reason := sprintf(
        "inter-judge agreement (kappa=%.2f) below threshold 0.6",
        [input.judgment.inter_judge_agreement]
    )
}

# Without a kappa (a single item), deny on the share of agreeing judge pairs
deny contains reason if {
    input.judgment.inter_judge_agreement == null
    input.judgment.raw_agreement != null
    input.judgment.raw_agreement < 0.6
    reason := sprintf(
        "judge pairwise agreement (%.2f) below threshold 0.6",
        [input.judgment.raw_agreement]
    )
}

# A judgment that is neither pass nor fail (every judge failed, no judges, or a
# tie) is not a pass
consensus_decided if input.judgment.consensus_verdict in {"pass", "fail"}

deny contains reason if {
    not consensus_decided
    reason := "judge consensus: no pass or fail verdict"
}

# Deny if consensus verdict is fail
deny contains reason if {
    input.judgment.consensus_verdict == "fail"
    reason := sprintf(
        "judge consensus: fail (score=%.2f)",
        [input.judgment.consensus_score]
    )
}
