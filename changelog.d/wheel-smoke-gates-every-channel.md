---
section: Changed
---

- **A release wheel that does not work now releases nothing.** `publish-pypi.yml` installs and
  runs the wheel it built before uploading it, and the GitHub Release, container image and Helm
  chart wait for that same result for the tag's commit before publishing. Experimental: no tag
  run has executed it yet ([release process](docs/release-process.md)).
