"""``deploy/hpc/leaf-node.conf.tmpl`` says that nothing renders it.

Its header said it was "Generated per-job by Slurm Prolog via
novafabric-hpc-hub", and the HPC README cites its 1 GB JetStream bound. Neither
the prolog nor the collector reads the file: the Go leaf writes its own
built-in config, without size bounds. These checks keep the label true: if a
renderer is added, they fail until the header is updated with it.
"""

from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
TEMPLATE = REPO / "deploy" / "hpc" / "leaf-node.conf.tmpl"
LEAF_GO = REPO / "collector" / "internal" / "hpc" / "leaf.go"
PROLOG = REPO / "deploy" / "hpc" / "prolog.sh"


def _header() -> str:
    lines = []
    for line in TEMPLATE.read_text().splitlines():
        if not line.startswith("#"):
            break
        lines.append(line)
    return "\n".join(lines)


def test_header_labels_the_file_future_design() -> None:
    header = _header()
    assert "FUTURE DESIGN" in header
    assert "Nothing renders this file" in header
    assert "Generated per-job by Slurm Prolog" not in header


def test_neither_the_prolog_nor_the_go_leaf_reads_the_template() -> None:
    """The label's premise: if either starts reading the file, relabel it."""
    assert "leaf-node.conf" not in PROLOG.read_text()
    assert "leaf-node.conf" not in LEAF_GO.read_text()


def test_the_built_in_go_config_has_no_size_bound() -> None:
    """The header says the running leaf carries no JetStream bound; keep that true."""
    go = LEAF_GO.read_text()
    assert "max_file_store" not in go
    assert "max_mem_store" not in go
    # ...while the reference template still shows the intended bound.
    assert "max_file_store" in TEMPLATE.read_text()
