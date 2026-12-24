"""SYNTHETIC support agent: prints one invented ticket answer. No model, no network."""

import sys

TICKETS = {
    "1": "SYNTHETIC ticket 1: the invoice total was corrected",
    "2": "SYNTHETIC ticket 2: the delivery date was confirmed",
    "3": "SYNTHETIC ticket 3: this run stays with the exporter",
}

sys.stdout.write(TICKETS[sys.argv[1]] + "\n")
