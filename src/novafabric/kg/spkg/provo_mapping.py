"""Map NovaFabric lineage edges to PROV-O RDF and validate them (ADR-0111 SP-4 / P1).

This is the smallest ingest slice of the SPKG canonical layer: a single lineage edge
(the same dict shape NovaFabric already emits — see ``lineage/_types.py`` and
``schemas/lineage-edge.schema.json``) becomes W3C PROV-O triples, which are then checked
against the SHACL shapes in ``ontology.py``. NovaFabric already emits OpenLineage (v0.4),
which aligns with PROV-O, so this is a lossless re-typing, not a new capture path.

Requires the optional ``spkg`` extra (rdflib + pyshacl), imported lazily.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from novafabric._capsule_fs import CapsuleRequiredFileError, read_required_capsule_member
from novafabric.lineage._types import endpoint_node_id, node_id_for

from . import ontology

if TYPE_CHECKING:
    from rdflib import Graph, Namespace, URIRef


def _node_uri(NFNS: Namespace, node: dict[str, Any]) -> URIRef:
    """Stable SPKG URI for a lineage node (kind:ref -> deterministic id)."""
    return NFNS[f"node/{endpoint_node_id(node)}"]


def _about_node_id(about: Any) -> str:
    """Resolve the ``about_node`` field (dict node or bare node_id string) to a node id."""
    if isinstance(about, dict):
        return str(
            about.get("node_id")
            or node_id_for(str(about.get("kind", "")), str(about.get("ref", "")))
        )
    return str(about)


def lineage_edge_to_provo(edge: dict[str, Any]) -> Graph:
    """Return an rdflib.Graph of PROV-O triples for one lineage edge.

    Raises KeyError/ValueError-free: unknown edge types fall back to ``nf:relatedTo``;
    unknown node kinds default to ``prov:Entity``.
    """
    from rdflib import RDF, XSD, Graph, Literal, Namespace  # lazy import

    PROV = Namespace(ontology.PROV)
    NFNS = Namespace(ontology.NF)

    g = Graph()
    g.bind("prov", PROV)
    g.bind("nf", NFNS)

    source = edge.get("source", {}) or {}
    target = edge.get("target", {}) or {}
    s_uri = _node_uri(NFNS, source)
    t_uri = _node_uri(NFNS, target)

    # Type each endpoint by its lineage kind.
    s_cls = ontology.KIND_TO_PROV_CLASS.get(str(source.get("kind", "")), "Entity")
    t_cls = ontology.KIND_TO_PROV_CLASS.get(str(target.get("kind", "")), "Entity")
    g.add((s_uri, RDF.type, PROV[s_cls]))
    g.add((t_uri, RDF.type, PROV[t_cls]))

    # Relate the endpoints per the edge_type mapping.
    edge_type = str(edge.get("edge_type", ""))
    pred_name, direction = ontology.EDGE_TYPE_TO_PROV.get(
        edge_type, (ontology.DEFAULT_PREDICATE, "source_of_target")
    )
    predicate = (PROV[pred_name] if pred_name in _PROV_PREDICATES else NFNS[pred_name])
    if direction == "target_of_source":
        g.add((t_uri, predicate, s_uri))
        generated = t_uri
    else:
        g.add((s_uri, predicate, t_uri))
        derived = pred_name == "wasDerivedFrom"  # the source is the derived one
        generated = t_uri if t_cls == "Entity" and not derived else s_uri

    # Provenance pointer (SHACL-required on every prov:Entity, so on the entity at
    # the other end of an asset-to-asset edge too) and generation time.
    capsule_run_id = edge.get("capsule_run_id")
    if capsule_run_id:
        run_literal = Literal(str(capsule_run_id), datatype=XSD.string)
        ends = ((s_uri, s_cls), (t_uri, t_cls))
        for entity in {generated, *(uri for uri, cls in ends if cls == "Entity")}:
            g.add((entity, NFNS.capsuleRunId, run_literal))
    created_at = edge.get("created_at")
    if created_at:
        g.add(
            (generated, PROV.generatedAtTime, Literal(str(created_at), datatype=XSD.dateTime))
        )
    if edge_type:
        g.add((generated, NFNS.edgeType, Literal(edge_type, datatype=XSD.string)))
    return g


def finding_to_rdf(finding: dict[str, Any]) -> Graph:
    """Return an rdflib.Graph of triples for one anomaly finding (ADR-0111 R2).

    ``finding`` shape (all keys optional except a subject + at least one label)::

        {"finding_id": str, "about_node": {"kind","ref"} | {"node_id"} | str,
         "techniques": ["T1059", ...], "countermeasures": ["D3-PA", ...],
         "score": float, "detector": str}

    The result is a ``nf:Finding`` node carrying its ATT&CK technique and/or D3FEND
    countermeasure IRIs. R2 (a finding MUST map to a technique and/or countermeasure) is
    enforced by ``nf:FindingShape`` at validation time, not fabricated here — a
    label-less finding is emitted as-is and then rejected by :func:`validate_provo`.
    """
    from rdflib import RDF, XSD, Graph, Literal, Namespace, URIRef  # lazy import

    NFNS = Namespace(ontology.NF)
    g = Graph()
    g.bind("nf", NFNS)

    about_id = _about_node_id(finding.get("about_node", {}))
    techniques = [str(t) for t in (finding.get("techniques") or [])]
    countermeasures = [str(c) for c in (finding.get("countermeasures") or [])]
    detector = str(finding.get("detector", ""))

    finding_id = finding.get("finding_id")
    if not finding_id:
        seed = f"{about_id}|{detector}|{','.join(sorted(techniques))}"
        finding_id = "f-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]
    f_uri = NFNS[f"finding/{finding_id}"]

    g.add((f_uri, RDF.type, NFNS.Finding))
    g.add((f_uri, NFNS.aboutNode, NFNS[f"node/{about_id}"]))
    for technique in techniques:
        g.add((f_uri, NFNS.mapsToTechnique, URIRef(ontology.attack_technique_iri(technique))))
    for countermeasure in countermeasures:
        g.add((f_uri, NFNS.mapsToCountermeasure, URIRef(ontology.d3fend_iri(countermeasure))))
    if finding.get("score") is not None:
        g.add((f_uri, NFNS.anomalyScore, Literal(float(finding["score"]), datatype=XSD.decimal)))
    if detector:
        g.add((f_uri, NFNS.detector, Literal(detector, datatype=XSD.string)))
    return g


# PROV-O predicates we emit into the prov: namespace (others go to nf:).
_PROV_PREDICATES = {
    "wasGeneratedBy",
    "used",
    "wasDerivedFrom",
    "wasAttributedTo",
    "wasAssociatedWith",
    "wasInformedBy",
}


def read_lineage_edges(capsule_dir: str | Path) -> list[dict[str, Any]]:
    """Read a capsule's ``lineage.jsonl`` edge records (the shape the importer consumes).

    Each edge without an explicit ``capsule_run_id`` inherits the ``run_id`` of
    ``capsule.yaml`` (the directory name when the manifest names none) so
    the SHACL provenance-pointer requirement stays satisfiable and both the canonical RDF
    and the operational LPG are rebuilt from an identical edge set. A missing
    ``lineage.jsonl`` yields an empty list (an unlineaged capsule is valid).

    A line that is not JSON, not an object, or whose ``source``/``target`` is
    present but not an object raises
    :class:`~novafabric._capsule_fs.CapsuleRequiredFileError` naming the line:
    the graph is never built from the lines that happened to parse.
    """
    capsule_dir = Path(capsule_dir)
    edges: list[dict[str, Any]] = []
    # Present but unusable (a link, FIFO, directory): CapsuleRequiredFileError.
    lineage_text = read_required_capsule_member(
        capsule_dir / "lineage.jsonl", operation="PROV-O"
    )
    if lineage_text is None:
        return edges
    from novafabric._bounded_yaml import YamlLimitError  # noqa: PLC0415
    from novafabric.kg.capsule_ingest import recorded_run_id  # noqa: PLC0415

    try:
        run_id = recorded_run_id(capsule_dir) or capsule_dir.name
    except YamlLimitError:  # refused as a manifest: it names no run here
        run_id = capsule_dir.name
    # "\n" only: str.splitlines would cut a record at a U+2028 in a string.
    for lineno, line in enumerate(lineage_text.split("\n"), start=1):
        line = line.strip()
        if not line:
            continue
        try:
            edge = json.loads(line)
        except json.JSONDecodeError as exc:
            raise _bad_lineage_line(lineno, f"not JSON ({exc.msg})") from exc
        if not isinstance(edge, dict):
            raise _bad_lineage_line(lineno, f"a JSON {type(edge).__name__}, not an object")
        for end in ("source", "target"):
            if edge.get(end) is not None and not isinstance(edge[end], dict):
                raise _bad_lineage_line(lineno, f"its {end!r} is not an object")
            artifact_ref = (edge.get(end) or {}).get("artifact_ref")
            if artifact_ref is not None and not isinstance(artifact_ref, dict):
                raise _bad_lineage_line(lineno, f"its {end!r} artifact_ref is not an object")
        edge.setdefault("capsule_run_id", run_id)
        edges.append(edge)
    return edges


def _bad_lineage_line(lineno: int, why: str) -> CapsuleRequiredFileError:
    """The refusal for one unusable ``lineage.jsonl`` line (no server path in it)."""
    return CapsuleRequiredFileError(
        f"lineage.jsonl line {lineno} is {why}; refused",
        rel="lineage.jsonl",
        reason=f"line {lineno}: {why}",
    )


def _xsd_datetime(value: Any) -> str | None:
    """Return ``value`` as an xsd:dateTime lexical form, or ``None`` if it is not one.

    The SHACL shapes constrain ``prov:generatedAtTime`` to ``xsd:dateTime``, so a
    manifest timestamp that does not parse is dropped rather than emitted — a seeded
    triple must never be the reason a capsule fails validation.
    """
    if not value:
        return None
    text = str(value).strip()
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return text


_INT_TEXT = re.compile(r"[+-]?\d{1,30}")


def _xsd_integer(value: Any) -> int | None:
    """Return ``value`` as an ``xsd:integer``, or ``None`` if it is not a whole number.

    A manifest field such as ``exit_code: "killed"``, ``1.5``, ``.nan`` or ``true``
    is dropped, like an unparseable timestamp, rather than crashing the mapping
    (``int("killed")`` raised ``ValueError``) or being truncated (``int(1.5) == 1``).
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) and value.is_integer() else None
    if isinstance(value, str) and _INT_TEXT.fullmatch(value.strip()):
        return int(value.strip())
    return None


def capsule_manifest_to_provo(capsule_dir: str | Path) -> Graph:
    """Return the PROV-O triples a capsule knows about *itself*, from ``capsule.yaml``.

    Every capsule records that run ``R`` produced evidence files ``E1..En`` between two
    timestamps. That is provenance, and it exists even when ``lineage.jsonl`` is empty —
    which is the normal state of a first-in-chain capsule. Deriving the graph from
    lineage alone therefore asserted "no provenance" for exactly the capsules that have
    nothing upstream to point at.

    The run becomes a ``prov:Activity`` and each evidence file a ``prov:Entity`` linked by
    ``prov:wasGeneratedBy``. Entities carry ``nf:capsuleRunId`` so the result satisfies
    ``nf:GeneratedEntityShape``; timestamps are emitted only when they parse as
    ``xsd:dateTime``. URIs use the same ``node_id_for`` scheme as :func:`lineage_edge_to_provo`,
    so seeded and lineage-derived triples merge on the same subjects instead of duplicating them.

    A missing, unreadable, or ``run_id``-less manifest yields an empty graph, not an error.
    """
    from rdflib import RDF, XSD, Graph, Literal, Namespace  # lazy import

    NFNS = Namespace(ontology.NF)
    PROV = Namespace(ontology.PROV)
    g = Graph()
    g.bind("prov", PROV)
    g.bind("nf", NFNS)

    # Present but unusable (a link, FIFO, directory): CapsuleRequiredFileError,
    # never an empty PROV-O graph.
    capsule_text = read_required_capsule_member(
        Path(capsule_dir) / "capsule.yaml", operation="PROV-O"
    )
    if capsule_text is None:
        return g
    try:

        from novafabric import _bounded_yaml  # noqa: PLC0415

        manifest = _bounded_yaml.safe_load(capsule_text) or {}
    except _bounded_yaml.YamlLimitError:
        raise
    except Exception:
        return g
    if not isinstance(manifest, dict):
        return g

    run_id = manifest.get("run_id")
    if not run_id:
        return g
    from novafabric.registry.runs_cache import run_id_of  # noqa: PLC0415

    run_id = run_id_of(manifest, Path(capsule_dir).name)

    run_uri = _node_uri(NFNS, {"kind": "run", "ref": run_id})
    g.add((run_uri, RDF.type, PROV.Activity))
    g.add((run_uri, NFNS.capsuleRunId, Literal(run_id, datatype=XSD.string)))
    started = _xsd_datetime(manifest.get("created_at"))
    if started:
        g.add((run_uri, PROV.startTime, Literal(started, datatype=XSD.dateTime)))
    ended = _xsd_datetime(manifest.get("finished_at"))
    if ended:
        g.add((run_uri, PROV.endTime, Literal(ended, datatype=XSD.dateTime)))
    command = manifest.get("command")
    if isinstance(command, list):
        command = " ".join(str(c) for c in command)
    if command:
        g.add((run_uri, NFNS.command, Literal(str(command), datatype=XSD.string)))
    for key, attr in (
        ("status", "status"),
        ("capture_mode", "captureMode"),
        ("novafabric_version", "novafabricVersion"),
    ):
        if manifest.get(key) is not None:
            g.add((run_uri, NFNS[attr], Literal(str(manifest[key]), datatype=XSD.string)))
    exit_code = _xsd_integer(manifest.get("exit_code"))
    if exit_code is not None:
        g.add((run_uri, NFNS.exitCode, Literal(exit_code, datatype=XSD.integer)))

    digests = manifest.get("evidence_digests")
    if not isinstance(digests, dict):
        return g

    for filename, meta in sorted(digests.items()):
        ent = _node_uri(NFNS, {"kind": "artifact", "ref": f"{run_id}/{filename}"})
        g.add((ent, RDF.type, PROV.Entity))
        g.add((ent, PROV.wasGeneratedBy, run_uri))
        # Required by nf:GeneratedEntityShape — without it the seed would fail SHACL.
        g.add((ent, NFNS.capsuleRunId, Literal(run_id, datatype=XSD.string)))
        g.add((ent, NFNS.filename, Literal(str(filename), datatype=XSD.string)))
        if ended:
            g.add((ent, PROV.generatedAtTime, Literal(ended, datatype=XSD.dateTime)))
        if isinstance(meta, dict):
            if meta.get("sha256"):
                g.add((ent, NFNS.sha256, Literal(str(meta["sha256"]), datatype=XSD.string)))
            size_bytes = _xsd_integer(meta.get("size_bytes"))
            if size_bytes is not None:
                g.add((ent, NFNS.sizeBytes, Literal(size_bytes, datatype=XSD.integer)))
    return g


def capsule_lineage_to_provo(capsule_dir: str | Path) -> Graph:
    """Map an entire capsule to one PROV-O RDF graph (P1 batch ingest).

    The graph is the capsule's own manifest provenance (:func:`capsule_manifest_to_provo`)
    merged with the triples of every edge in ``lineage.jsonl`` (via
    :func:`read_lineage_edges`). A capsule with no lineage still yields the run and its
    evidence; only a capsule with neither a manifest nor lineage yields an empty graph.
    Validate with :func:`validate_provo`.
    """
    g = capsule_manifest_to_provo(capsule_dir)
    for edge in read_lineage_edges(capsule_dir):
        g += lineage_edge_to_provo(edge)
    _keep_one_generation_time(g)
    return g


def _instant(literal: Any) -> tuple[datetime, str]:
    """A dateTime literal as a point in time; one with no offset is read as UTC."""
    value: datetime = literal.value
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value, str(literal)


def _keep_one_generation_time(g: Graph) -> None:
    """Leave each entity one ``prov:generatedAtTime``, the earliest (SHACL allows one).

    Each edge states its own time, so an asset with two ``derived_from`` edges had two.
    Values that are not timestamps are all kept, for validation to report.
    """
    from rdflib import URIRef  # lazy import

    predicate = URIRef(ontology.PROV + "generatedAtTime")
    for subject in set(g.subjects(predicate)):
        times = list(g.objects(subject, predicate))
        if len(times) > 1 and all(isinstance(getattr(t, "value", None), datetime) for t in times):
            for extra in sorted(times, key=_instant)[1:]:
                g.remove((subject, predicate, extra))


def validate_provo(data_graph: Graph) -> tuple[bool, str]:
    """Validate a PROV-O data graph against the SPKG SHACL shapes.

    Returns ``(conforms, human_readable_report)``.
    """
    from pyshacl import validate  # lazy import

    conforms, _results_graph, results_text = validate(
        data_graph,
        shacl_graph=ontology.shapes_graph(),
        inference="none",
        abort_on_first=False,
        meta_shacl=False,
        advanced=False,
    )
    return bool(conforms), str(results_text)
