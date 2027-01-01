---
section: Changed
---
- `nova euaiact export` and `POST /api/compliance/euaiact/export` list `human_review_event` only
  for an `approved` or `rejected` decision that NovaFabric recorded in `human_approvals.jsonl`.
  A tool whose name reads like a review step, or an approval stated by a sender, is listed apart
  in `unverified_event_types` and is not counted. Reports made by earlier versions listed
  `human_review_event` from the tool name alone.
