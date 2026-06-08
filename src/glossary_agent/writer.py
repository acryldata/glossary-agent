from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.namespace import DCTERMS, OWL, RDF, RDFS, SKOS, XSD

GA = Namespace("https://vocab.glossary-agent.io/")

_PREFIXES: dict[str, Namespace] = {
    "skos": SKOS,
    "rdfs": RDFS,
    "owl": OWL,
    "dcterms": DCTERMS,
    "xsd": XSD,
    "ga": GA,
}

# Field name → (predicate URIRef, language tag or None for plain literals)
FIELD_PREDICATES: dict[str, tuple[URIRef, str | None]] = {
    "definition":     (SKOS.definition,    "en"),
    "name":           (SKOS.prefLabel,     "en"),
    "notes":          (SKOS.scopeNote,     "en"),
    "editorial_note": (SKOS.editorialNote, "en"),
    "hidden_label":   (SKOS.hiddenLabel,   "en"),
    "owner":          (DCTERMS.creator,    None),
}


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def name_to_iri(name: str, namespace: str, strategy: str) -> str:
    words = re.split(r"[^a-zA-Z0-9]+", name.strip())
    words = [w for w in words if w]
    if strategy == "pascal_case":
        slug = "".join(w.capitalize() for w in words)
    elif strategy == "snake_case":
        slug = "_".join(w.lower() for w in words)
    else:  # kebab_case
        slug = "-".join(w.lower() for w in words)
    return namespace.rstrip("/") + "/" + slug


def iri_to_path(iri: str, repo_path: Path) -> Path:
    parsed = urlparse(iri)
    rel = parsed.netloc + parsed.path
    return repo_path / (rel + ".ttl")


def write_term(graph: Graph, iri: str, file_path: Path) -> None:
    """Serialize all triples for iri from graph to a Turtle file atomically."""
    subgraph = Graph()
    for prefix, ns in _PREFIXES.items():
        subgraph.bind(prefix, ns)
    subject = URIRef(iri)
    for triple in graph.triples((subject, None, None)):
        subgraph.add(triple)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = file_path.with_suffix(".tmp")
    tmp.write_text(subgraph.serialize(format="turtle"), encoding="utf-8")
    tmp.rename(file_path)


def add_term(
    graph: Graph,
    iri: str,
    name: str,
    definition: str,
    namespace: str,
    synonyms: list[str],
    notes: str | None,
    owner: str | None,
) -> None:
    """Add a new SKOS Concept to the graph."""
    s = URIRef(iri)
    ts = Literal(now_iso(), datatype=XSD.dateTime)
    graph.add((s, RDF.type, SKOS.Concept))
    graph.add((s, SKOS.prefLabel, Literal(name, lang="en")))
    graph.add((s, SKOS.definition, Literal(definition, lang="en")))
    graph.add((s, SKOS.inScheme, URIRef(namespace.rstrip("/"))))
    for syn in synonyms:
        graph.add((s, SKOS.altLabel, Literal(syn, lang="en")))
    if notes:
        graph.add((s, SKOS.scopeNote, Literal(notes, lang="en")))
    if owner:
        graph.add((s, DCTERMS.creator, Literal(owner)))
    graph.add((s, DCTERMS.created, ts))
    graph.add((s, DCTERMS.modified, ts))


def set_field(
    graph: Graph,
    iri: str,
    predicate: URIRef,
    value: str,
    lang: str | None = "en",
) -> str | None:
    """Replace a single-valued literal field. Returns the previous value string or None."""
    s = URIRef(iri)
    old = next((str(o) for _, _, o in graph.triples((s, predicate, None))), None)
    graph.remove((s, predicate, None))
    graph.add((s, predicate, Literal(value, lang=lang) if lang else Literal(value)))
    _touch_modified(graph, s)
    return old


def add_relationship(graph: Graph, source_iri: str, predicate_uri: str, target_iri: str) -> None:
    graph.add((URIRef(source_iri), URIRef(predicate_uri), URIRef(target_iri)))


def remove_relationship_triple(graph: Graph, source_iri: str, predicate_uri: str, target_iri: str) -> None:
    graph.remove((URIRef(source_iri), URIRef(predicate_uri), URIRef(target_iri)))


def remove_object_refs(graph: Graph, target_iri: str, from_subject: str) -> None:
    """Remove all triples where from_subject references target_iri as an object."""
    graph.remove((URIRef(from_subject), None, URIRef(target_iri)))


def rename_subject(graph: Graph, old_iri: str, new_iri: str) -> None:
    """Move all triples from old_iri to new_iri and update all object references in-place."""
    old, new = URIRef(old_iri), URIRef(new_iri)
    for s, p, o in list(graph.triples((old, None, None))):
        graph.remove((s, p, o))
        graph.add((new, p, o))
    for s, p, o in list(graph.triples((None, None, old))):
        graph.remove((s, p, o))
        graph.add((s, p, new))


def _touch_modified(graph: Graph, subject: URIRef) -> None:
    graph.remove((subject, DCTERMS.modified, None))
    graph.add((subject, DCTERMS.modified, Literal(now_iso(), datatype=XSD.dateTime)))
