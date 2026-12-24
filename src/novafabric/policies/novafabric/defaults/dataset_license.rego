package novafabric.defaults.dataset_license

import future.keywords.if

default allow := true

# Instants are compared, not strings: offsets and fractions do not sort as time.
allow := false if {
    input.resource.dataset_expires_at != null
    not unexpired
}

# Undefined, so denied, when either value is missing or is not RFC 3339.
unexpired if {
    time.parse_rfc3339_ns(input.resource.dataset_expires_at) >= time.parse_rfc3339_ns(input.context.timestamp)
}
