"""Fixture scorer for the NF-230 suite-chain golden fixture. Never imported or run."""


def score(expected: str, actual: str) -> bool:
    return expected.strip() == actual.strip()
