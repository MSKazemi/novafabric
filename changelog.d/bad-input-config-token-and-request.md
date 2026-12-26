---
section: Fixed
---

- **More damaged input is refused in one line instead of a traceback (works today).**
  - `nova server saml-metadata` and `scim-map-group` refuse a `server.yaml` that is not a mapping, or has a setting of
    the wrong type, with exit 2. `scim-map-group` leaves such a file unchanged. `server start` and these two commands
    name the setting and no longer repeat its value.
  - `nova init --force` changes nothing when `novaseal.yaml` has a `key_path` that is not a usable path, and `nova init`
    no longer calls a `novaseal.yaml` it cannot read "configured".
  - `nova serve` refuses a token file it cannot read, as `nova server start` does. It used to replace an unreadable file
    with a new token.
  - `nova api-proxy` answers 502 to a request it cannot forward (a non-ASCII header, a control character in the path).
    The client got no answer and the call was not recorded.
  - `nova events tail` refuses a device such as `/dev/zero`, which it read until memory ran out.
