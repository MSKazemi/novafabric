# Changelog fragments

*Status: works today.*

A pull request does not edit `CHANGELOG.md`. It adds one file here, `changelog.d/<slug>.md`, so two
pull requests never touch the same lines. A maintainer folds the fragments into
`## [Unreleased]` when a release is prepared ([release process](../docs/release-process.md),
step 5).

## Format

```markdown
---
section: Fixed
---

- **What changed, in one sentence.** The effect on a user, and the upgrade step if there is one.
  Continuation lines are indented two spaces, as in `CHANGELOG.md`.
```

- **`section`** is exactly one of `Added`, `Changed`, `Deprecated`, `Removed`, `Fixed`, `Security`.
  It is the only front matter key.
- **The entry** starts with a `- ` bullet and is written as it will read in the changelog. It can have
  several paragraphs and code blocks, but no `#` headings: the section comes from the front matter.
- **Links** are relative to the repository root, as in `CHANGELOG.md`, because that is where the text
  ends up (`make check-links` reads fragments that way).
- **The slug** is the file name, `<slug>.md`: lower case letters, digits, `.`, `_` and `-`. Name the
  change; entries within a section are ordered by slug.
- One fragment can hold several bullets of the same section. Use two files for two sections.
- Public text: no private issue numbers or private paths, as everywhere else in the repository.

## Folding (maintainers)

```bash
uv run python scripts/fold-changelog.py --check     # validate only; writes nothing
uv run python scripts/fold-changelog.py             # fold into [Unreleased], delete the fragments
uv run python scripts/fold-changelog.py --version X.Y.Z --date YYYY-MM-DD   # also cut the release
```

- Sections come out in Keep a Changelog order (Added, Changed, Deprecated, Removed, Fixed, Security).
  Inside a section, entries already in `[Unreleased]` stay first and the fragments follow, by slug.
  The same fragments always give the same bytes.
- Nothing is dropped or repeated. An entry already present in its section (a fold that stopped before
  the fragments were deleted) is not added a second time. A section already in `[Unreleased]` that is
  not one of the six is kept.
- Every problem in every fragment is reported before anything is written or deleted. A bad fragment, or
  a changelog without a `## [Unreleased]` heading, changes nothing.
- A run with no fragments leaves `CHANGELOG.md` byte for byte as it was, so running it twice is safe.
- `--version` and `--date` go together. They rename `## [Unreleased]` to `## [X.Y.Z] - DATE`, leave an
  empty `## [Unreleased]` above it, and refuse a version already in the changelog or an empty release.
  The summary paragraph under the version heading, the version bump and the other date surfaces are
  still done by hand.
- Exit codes: `0` done or nothing to do, `1` an invalid fragment or argument, `2` the changelog cannot
  take the fold.

`CHANGELOG.md` keeps the released history and whatever is already under `## [Unreleased]`; this folder
holds only what has not been folded yet. Guards that read the changelog look in both
(`tests/_changelog.py`).
