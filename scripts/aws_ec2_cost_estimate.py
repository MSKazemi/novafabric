#!/usr/bin/env python3
"""Illustrative monthly cost of the ``deploy/iac/examples/aws-ec2`` host.

Standard library only, no network. **No price is built in**: prices differ by
region and change, so read each rate from the AWS pricing page for your region
and pass it in. The result is arithmetic on your inputs, not a quote; taxes,
internet data transfer, extra EBS IOPS or throughput and anything you add
around the example (load balancer, database, KMS) are not counted. It assumes
no free tier and no discount.

Exit status: 0 within budget (or no budget), 1 over ``--budget``, 2 bad input.

Usage::

    python3 scripts/aws_ec2_cost_estimate.py --instance-hourly R --gp3-gb-month R
"""

from __future__ import annotations

import argparse
import sys
from decimal import Decimal, InvalidOperation

HOURS_IN_LONGEST_MONTH = 744


def amount(text: str) -> Decimal:
    """A finite, non-negative number."""
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if not value.is_finite() or value < 0:
        raise argparse.ArgumentTypeError(f"must be zero or more: {text!r}")
    return value


def parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    def rate(option: str, text: str, *, required: bool = False) -> None:
        parser.add_argument(option, type=amount, metavar="N", required=required, help=text)

    rate("--instance-hourly", "instance price per hour", required=True)
    rate("--gp3-gb-month", "gp3 price per GB-month", required=True)
    parser.add_argument(
        "--hours", type=amount, default=Decimal(730), help="instance hours per month (730)"
    )
    parser.add_argument("--os-disk-gib", type=amount, default=Decimal(20), help="root volume (20)")
    parser.add_argument("--disk-gib", type=amount, default=Decimal(50), help="data volume (50)")
    rate("--public-ipv4-hourly", "only with a public IPv4 address")
    rate("--nat-hourly", "only if you run a NAT gateway for this host")
    rate("--nat-gb", "GB through the NAT gateway per month")
    rate("--nat-per-gb", "NAT processing price per GB")
    rate("--snapshot-gb", "GB of EBS snapshots kept")
    rate("--snapshot-gb-month", "snapshot price per GB-month")
    rate("--budget", "exit 1 when the total is above this")
    args = parser.parse_args(argv)
    if args.hours > HOURS_IN_LONGEST_MONTH:
        parser.error(f"--hours cannot exceed {HOURS_IN_LONGEST_MONTH}")
    if (args.nat_gb is None) != (args.nat_per_gb is None):
        parser.error("--nat-gb and --nat-per-gb go together")
    if (args.snapshot_gb is None) != (args.snapshot_gb_month is None):
        parser.error("--snapshot-gb and --snapshot-gb-month go together")
    return args


def lines(args: argparse.Namespace) -> list[tuple[str, Decimal]]:
    """Each cost line. A NAT gateway and a public address bill whether the host runs or not."""
    always = Decimal(730)
    items = [
        ("instance", args.hours * args.instance_hourly),
        ("root and data volumes", (args.os_disk_gib + args.disk_gib) * args.gp3_gb_month),
    ]
    if args.public_ipv4_hourly is not None:
        items.append(("public IPv4 address", always * args.public_ipv4_hourly))
    if args.nat_hourly is not None:
        items.append(("NAT gateway hours", always * args.nat_hourly))
    if args.nat_gb is not None:
        items.append(("NAT data processed", args.nat_gb * args.nat_per_gb))
    if args.snapshot_gb is not None:
        items.append(("EBS snapshots", args.snapshot_gb * args.snapshot_gb_month))
    return items


def main(argv: list[str] | None = None) -> int:
    args = parse(sys.argv[1:] if argv is None else argv)
    items = lines(args)
    total = sum((cost for _, cost in items), Decimal(0))
    for label, cost in [*items, ("total per month", total)]:
        print(f"{label:<24}{cost:>12.2f}")
    print("Illustrative arithmetic on the rates you gave, not a quote; no free tier assumed.")
    if args.budget is not None and total > args.budget:
        print(f"over budget: {total:.2f} > {args.budget:.2f}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
