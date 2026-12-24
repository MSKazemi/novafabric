package novafabric.defaults.regression_gate

default allow := false
default reason := "regression detected or report missing"

allow if {
    input.resource.regression_report.regression_detected == false
    # Runs that cannot be compared are not a pass, whatever the flag says.
    not input.resource.regression_report.comparable == false
}

reason := "regression detected in eval comparison" if {
    input.resource.regression_report.regression_detected == true
}

reason := "eval results are not comparable" if {
    input.resource.regression_report.regression_detected == false
    input.resource.regression_report.comparable == false
}

reason := "regression_report not present in policy input" if {
    not input.resource.regression_report
}
