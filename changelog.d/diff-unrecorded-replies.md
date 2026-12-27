---
section: Fixed
---

- **Fixed:** `nova diff` no longer passes two runs over a reply it never saw. A call that did not
  fail and whose reply was not recorded (a Bedrock `InvokeModel` call, a wire body that was
  switched off or not read, an `aiohttp` call below `forensic`) is reported as not comparable, and
  so is a Responses API reply with a computer, shell, patch, MCP, code interpreter or image
  generation item. With nothing else different, `--assert-no-regressions` now exits `2` instead of
  `0`, so a gate over such calls needs replies that are recorded.
- **Fixed:** an Amazon Nova `InvokeModel` capture records the system prompt and the
  `inferenceConfig` settings, so a change in them is reported. A baseline captured before reads as
  changed against an identical run: capture it again.
