"""The deployment matrix's per-provider cost and identity rows match the examples (issue #242).

``docs/ops/deployment-matrix.md`` tells an operator, per provider, what a path bills, what keeps
billing after teardown, where the data lives and which cloud identity the host gets. Those claims
are only true while the OpenTofu examples keep the defaults they cite, so each cited default is
written in the doc as ``var = value`` (or ``var`` (required)) and checked here against the
example's ``variables.tf``. A changed default fails this test until the doc says the same.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
MATRIX = REPO / "docs" / "ops" / "deployment-matrix.md"
EXAMPLES = REPO / "deploy" / "iac" / "examples"

BILL = "Cost and resource sizing"
IDENTITY = "Data residency and identity ownership"

#: (table, example, variable, default as written in variables.tf; None = required).
CITED_DEFAULTS: list[tuple[str, str, str, str | None]] = [
    (BILL, "aws-ec2", "region", None),
    (BILL, "aws-ec2", "associate_public_ip_address", "false"),
    (BILL, "aws-ec2", "keep_disk_on_destroy", "true"),
    (BILL, "aws-ec2", "disk_gib", "50"),
    (BILL, "aws-ec2", "os_disk_gib", "20"),
    (IDENTITY, "aws-ec2", "region", None),
    (IDENTITY, "aws-ec2", "iam_instance_profile", "null"),
    (IDENTITY, "aws-ec2", "key_name", "null"),
    (IDENTITY, "aws-ec2", "admin_cidrs", "[]"),
    (BILL, "gcp-compute", "region", None),
    (BILL, "gcp-compute", "zone", None),
    (BILL, "gcp-compute", "assign_public_ip", "false"),
    (BILL, "gcp-compute", "keep_disk_on_destroy", "true"),
    (BILL, "gcp-compute", "disk_gib", "50"),
    (BILL, "gcp-compute", "os_disk_gib", "20"),
    (IDENTITY, "gcp-compute", "region", None),
    (IDENTITY, "gcp-compute", "zone", None),
    (IDENTITY, "gcp-compute", "service_account_email", "null"),
    (IDENTITY, "gcp-compute", "admin_cidrs", "[]"),
]

ROW = {"aws-ec2": "AWS (`aws-ec2`)", "gcp-compute": "Google Cloud (`gcp-compute`)"}


def _default(example: str, variable: str) -> str | None:
    text = (EXAMPLES / example / "variables.tf").read_text(encoding="utf-8")
    m = re.search(rf'variable "{variable}" \{{(.*?)\n\}}', text, re.DOTALL)
    assert m, f"{example}/variables.tf has no variable {variable!r}"
    d = re.search(r"^\s*default\s*=\s*(.+?)\s*$", m.group(1), re.MULTILINE)
    return d.group(1) if d else None


def _section(heading: str) -> str:
    text = MATRIX.read_text(encoding="utf-8")
    start = text.index(f"\n## {heading}\n")
    end = text.find("\n## ", start + 1)
    return text[start : end if end != -1 else None]


def _row(section: str, first_cell: str) -> str:
    rows = [ln for ln in section.splitlines() if ln.startswith(f"| {first_cell}")]
    assert len(rows) == 1, f"expected one row starting {first_cell!r}"
    return rows[0]


@pytest.mark.parametrize(("table", "example", "variable", "default"), CITED_DEFAULTS)
def test_each_cited_default_is_the_examples_default(
    table: str, example: str, variable: str, default: str | None
) -> None:
    assert _default(example, variable) == default


@pytest.mark.parametrize(("table", "example", "variable", "default"), CITED_DEFAULTS)
def test_each_table_cites_its_defaults_as_written(
    table: str, example: str, variable: str, default: str | None
) -> None:
    row = _row(_section(table), ROW[example])
    cited = f"`{variable}` (required)" if default is None else f"`{variable} = {default}`"
    assert cited in row, f"the {example} row of {table!r} should cite {cited}"


@pytest.mark.parametrize(
    ("example", "tiers"),
    [
        ("aws-ec2", ("t3.medium", "m7i.xlarge", "m7i.2xlarge")),
        ("gcp-compute", ("e2-medium", "e2-standard-4", "e2-standard-8")),
    ],
)
def test_the_size_tiers_cited_are_the_examples_mapping(
    example: str, tiers: tuple[str, ...]
) -> None:
    main = (EXAMPLES / example / "main.tf").read_text(encoding="utf-8")
    for size, kind in zip(("small", "medium", "large"), tiers, strict=True):
        assert re.search(rf'^\s*{size}\s*=\s*"{re.escape(kind)}"', main, re.MULTILINE), (size, kind)
    row = _row(_section(BILL), ROW[example])
    assert ", ".join(f"`{t}`" for t in tiers[:2]) + f" and `{tiers[2]}`" in row


def test_both_gcp_disks_are_pd_balanced() -> None:
    main = (EXAMPLES / "gcp-compute" / "main.tf").read_text(encoding="utf-8")
    assert len(re.findall(r'"pd-balanced"', main)) == 2
    assert not re.search(r'"pd-(ssd|standard|extreme)"', main)
    assert _row(_section(BILL), ROW["gcp-compute"]).count("`pd-balanced`") == 2


def test_gcp_access_row_matches_the_instance_metadata() -> None:
    main = (EXAMPLES / "gcp-compute" / "main.tf").read_text(encoding="utf-8")
    assert re.search(r'enable-oslogin\s*=\s*"TRUE"', main)
    assert re.search(r'block-project-ssh-keys\s*=\s*"TRUE"', main)
    row = _row(_section(IDENTITY), ROW["gcp-compute"])
    assert "OS Login on and project-wide SSH keys blocked" in row
    # The example only adds rules: the network's own rules (the default network's open SSH) stay.
    assert "existing rules still apply" in row


def test_no_public_ip_means_the_bill_row_names_a_route_out() -> None:
    for example, nat in (("aws-ec2", "a NAT gateway"), ("gcp-compute", "Cloud NAT")):
        row = _row(_section(BILL), ROW[example])
        assert nat in row and "`package_index_url`" in row, example


def test_the_encryption_each_row_claims_is_what_the_example_sets() -> None:
    aws = (EXAMPLES / "aws-ec2" / "main.tf").read_text(encoding="utf-8")
    gcp = (EXAMPLES / "gcp-compute" / "main.tf").read_text(encoding="utf-8")
    residency = _section("Data residency and identity ownership")
    # Both EBS volumes (root and data) are encrypted in the AWS example.
    assert len(re.findall(r"\bencrypted\s*=\s*true\b", aws)) == 2
    assert not re.search(r"\bencrypted\s*=\s*false\b", aws)
    assert "kms_key" not in aws
    aws_row = _row(residency, "AWS (`aws-ec2`)")
    assert "encrypted gp3" in aws_row and "your account's default for EBS encryption" in aws_row
    assert "customer-managed" not in aws_row
    # The GCP example sets no customer-managed key; the row must not claim one.
    assert "disk_encryption_key" not in gcp and "kms_key" not in gcp
    assert "no customer-managed key" in _row(residency, "Google Cloud (`gcp-compute`)")


def test_azure_is_described_as_having_no_example() -> None:
    assert not any("azure" in p.name.lower() for p in EXAMPLES.iterdir())
    for heading in (BILL, IDENTITY):
        assert "no example" in _row(_section(heading), "Azure").lower()
