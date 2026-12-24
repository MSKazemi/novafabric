# Run the verifier challenge cases

**Status: works today** (test cases in this repository, not a `nova` command).

The cases let you check that NovaFabric's own verifiers refuse altered evidence. Each
one creates temporary keys, builds a valid synthetic capsule and Evidence Bundle,
makes one alteration, and requires a non-zero exit and a non-pass report.

## Run them

You need a clone of the repository, [uv](https://docs.astral.sh/uv/) and `openssl`
on `PATH`. After the install, the cases use no network, service or database.

```bash
uv sync --all-extras
uv run pytest tests/assurance_challenge/test_tamper_matrix.py -n 0 -v -rx
```

`-rx` prints the reason beside every known gap.

## What is covered

| Alteration | Capsule: `nova verify`, `nova assure` | Evidence Bundle: `nova verify` |
|---|---|---|
| one byte changed | refused | refused |
| a file removed | refused | refused |
| a file added | **accepted by default**; refused with `--strict` | refused |
| a signature replaced by another genuine one | refused | refused |
| the manifest cut in half | refused | refused |
| two records of a record log swapped | refused | refused |

`--strict` above means `nova verify --strict` or `nova assure --strict`; the bundle
check has no such option. Both also refuse a signer that no CA you supply vouches for:
`nova verify` takes it as `--ca-bundle`, `nova assure` as `ca_bundle` in `novaseal.yaml`. A file added to a sealed capsule is listed by `nova verify`
under the files the seal does not cover, but the exit code stays 0. If your gate must
refuse it, use `--strict`. The two default cases are marked `xfail(strict=True)`: the
run reports them as `XFAIL`, and it fails if they start to be refused, so the table
cannot go stale unnoticed.

`nova verify` on a capsule is run with `--ca-bundle`, and on a bundle with
`--public-key`. Without a key or CA that you obtained separately, a valid signature
does not tell you who signed.

## What these cases do not prove

- They are **self-run**: the project wrote the cases, the artifacts and the verifiers.
  They are not an independent audit, a penetration test or a certification.
- One alteration per case, six kinds. Passing says nothing about alterations that are
  not listed, or about several combined.
- An intact seal does not show that capture was complete: an event that was never
  written leaves nothing to detect, with or without `--strict`.
- The swapped records are lines inside one run's record log. Reordering the audit log,
  the accountability ledger or the transparency-log database is not covered here, and
  neither are timestamp tokens or revocation.

For a second verdict from code that imports nothing from NovaFabric, run the wider
[assurance challenge kit](../tests/assurance_challenge/README.md). It is written by
the same project, so it is not independent review either.
