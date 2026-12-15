"""Docs and docstrings about replay attestations say what the records show."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _flat(rel: str) -> str:
    return " ".join((ROOT / rel).read_text().split())


def test_the_tour_does_not_call_an_attestation_a_proof_of_reproducibility() -> None:
    text = _flat("docs/tutorials/feature-tour.md")
    assert "faithfully reproducible" not in text
    assert "A replay attestation is bound for the recorded run (this does not show the run is reproducible)" in text
    assert "eligibility and integrity" in text and "not a measurement" in text


def test_the_determinism_module_names_the_real_certify_command() -> None:
    text = _flat("src/novafabric/replay/determinism.py")
    assert "nova evidence attest-replay --certify" in text
    assert "consumed by ``nova replay --certify``" not in text


def test_the_tour_shows_what_a_build_without_a_replay_key_produces() -> None:
    text = _flat("docs/tutorials/feature-tour.md")
    assert "[SUPPORTED] — A replay attestation is bound" not in text
    assert "[UNKNOWN] — A replay attestation is bound" in text
    assert "--replay-pubkey $PUB" in text
