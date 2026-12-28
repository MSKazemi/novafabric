package novafabric.defaults.replay_mutating

default allow := false

default reason := "the built-in policy allows only a subject with the admin role"

allow if {
    "admin" in input.subject.roles
}

reason := "subject has the admin role" if allow
