package novafabric.defaults.dataset_license

import future.keywords.if

default allow := true

allow := false if {
    input.resource.dataset_expires_at != null
    input.resource.dataset_expires_at < input.context.timestamp
}

# An expiry that cannot be compared is not "not expired".
allow := false if {
    input.resource.dataset_expires_at != null
    not is_string(object.get(input, ["context", "timestamp"], null))
}
