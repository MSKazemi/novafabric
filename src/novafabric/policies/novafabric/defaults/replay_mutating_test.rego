package novafabric.defaults.replay_mutating_test

import data.novafabric.defaults.replay_mutating

test_admin_allowed if {
    replay_mutating.allow with input as {"subject": {"roles": ["admin"]}}
}

test_writer_denied if {
    not replay_mutating.allow with input as {"subject": {"roles": ["writer"]}}
}

test_no_roles_denied_with_reason if {
    not replay_mutating.allow with input as {"subject": {"roles": []}}
    replay_mutating.reason == "the built-in policy allows only a subject with the admin role" with input as {"subject": {"roles": []}}
}

test_admin_reason if {
    replay_mutating.reason == "subject has the admin role" with input as {"subject": {"roles": ["admin"]}}
}
