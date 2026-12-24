package novafabric.defaults.dataset_license_test

import data.novafabric.defaults.dataset_license

test_allow_no_expiry if {
    dataset_license.allow with input as {
        "resource": {"dataset_expires_at": null},
        "context": {"timestamp": "2026-05-10T00:00:00Z"},
    }
}

test_deny_expired if {
    not dataset_license.allow with input as {
        "resource": {"dataset_expires_at": "2026-01-01T00:00:00Z"},
        "context": {"timestamp": "2026-05-10T00:00:00Z"},
    }
}

test_deny_expiry_without_timestamp if {
    not dataset_license.allow with input as {
        "resource": {"dataset_expires_at": "2026-01-01T00:00:00Z"},
        "context": {},
    }
}

# 01:00+02:00 is 23:00Z the day before: already expired at 23:30Z, though the
# string sorts after it.
test_deny_expired_across_offsets if {
    not dataset_license.allow with input as {
        "resource": {"dataset_expires_at": "2026-05-10T01:00:00+02:00"},
        "context": {"timestamp": "2026-05-09T23:30:00Z"},
    }
}

test_allow_unexpired_across_offsets if {
    dataset_license.allow with input as {
        "resource": {"dataset_expires_at": "2026-05-09T23:00:00-02:00"},
        "context": {"timestamp": "2026-05-10T00:00:00Z"},
    }
}

test_deny_unparsable_expiry if {
    not dataset_license.allow with input as {
        "resource": {"dataset_expires_at": "never"},
        "context": {"timestamp": "2026-05-10T00:00:00Z"},
    }
}

test_deny_unparsable_timestamp if {
    not dataset_license.allow with input as {
        "resource": {"dataset_expires_at": "2027-01-01T00:00:00Z"},
        "context": {"timestamp": "now"},
    }
}
