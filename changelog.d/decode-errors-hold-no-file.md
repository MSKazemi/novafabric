---
section: Fixed
---

- **An error about a file that is not valid UTF-8 no longer holds that file.** For a damaged
  `capsule.yaml`, a signed manifest or a configuration file, the decoding error behind NovaFabric's own
  error kept all the bytes. No command or server answer printed them, but a log or an error reporter
  that writes the full chain of errors could. The message still names the bad byte and its place.
