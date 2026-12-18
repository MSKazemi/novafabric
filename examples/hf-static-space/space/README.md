---
title: NovaFabric Evidence Explorer
emoji: 🔍
colorFrom: indigo
colorTo: gray
sdk: static
app_file: index.html
pinned: false
license: apache-2.0
short_description: Synthetic walkthrough of agent run evidence
tags:
  - agents
  - provenance
  - reproducibility
---

# NovaFabric Evidence Explorer

A static, synthetic-only walkthrough of two recorded agent runs: step timelines, a
structural diff, an evidence glossary and a SHA-256 checksum lab.

- Every record is invented; no real run data, prompts, keys or models are involved.
- This page does **not** verify signatures. It reproduces the *checksum* step only; the
  page shows verbatim output of the real `nova verify` and `nova diff` commands.
- It makes no network requests and loads no external resources.
- Independent open-source project: <https://github.com/MSKazemi/novafabric> ·
  <https://novafabric.ai>. Not affiliated with or endorsed by Hugging Face.
