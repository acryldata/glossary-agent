from __future__ import annotations
import logging
from pathlib import Path
from urllib.parse import urlparse

from rdflib import URIRef

from .config import GlossaryConfig
from .graph import GlossaryGraph
from .writer import (
    name_to_iri, iri_to_path, build_term_doc,
    write_jsonld, read_jsonld,
    add_rel_to_doc, remove_rel_from_doc, remove_ref_from_doc,
    replace_iri_in_doc, now_iso,
)
from .eventlog import append_event
from .events import (
    TermCreatedEvent, TermUpdatedEvent, TermDeletedEvent,
    TermRenamedEvent, RelationshipAddedEvent, RelationshipRemovedEvent,
)
from .validator import validate

logger = logging.getLogger(__name__)

# Plain-English key / SKOS shorthand → (forward predicate URI, inverse predicate URI or None)
# Symmetric predicates use the same URI for both forward and inverse.
_RELS: dict[str, tuple[str, str | None]] = {
    "broader":              ("http://www.w3.org/2004/02/skos/core#broader",      "http://www.w3.org/2004/02/skos/core#narrower"),
    "narrower":             ("http://www.w3.org/2004/02/skos/core#narrower",     "http://www.w3.org/2004/02/skos/core#broader"),
    "related":              ("http://www.w3.org/2004/02/skos/core#related",      "http://www.w3.org/2004/02/skos/core#related"),
    "ispartof":             ("http://purl.org/dc/terms/isPartOf",                "http://purl.org/dc/terms/hasPart"),
    "haspart":              ("http://purl.org/dc/terms/hasPart",                 "http://purl.org/dc/terms/isPartOf"),
    "exactmatch":           ("http://www.w3.org/2004/02/skos/core#exactMatch",   None),
    "closematch":           ("http://www.w3.org/2004/02/skos/core#closeMatch",   None),
    "narrowmatch":          ("http://www.w3.org/2004/02/skos/core#narrowMatch",  None),
    "broadmatch":           ("http://www.w3.org/2004/02/skos/core#broadMatch",   None),
    "relatedmatch":         ("http://www.w3.org/2004/02/skos/core#relatedMatch", None),
    # Plain-English aliases
    "is a type of":         ("http://www.w3.org/2004/02/skos/core#broader",      "http://www.w3.org/2004/02/skos/core#narrower"),
    "is a kind of":         ("http://www.w3.org/2004/02/skos/core#broader",      "http://www.w3.org/2004/02/skos/core#narrower"),
    "is a subtype of":      ("http://www.w3.org/2004/02/skos/core#broader",      "http://www.w3.org/2004/02/skos/core#narrower"),
    "includes":             ("http://www.w3.org/2004/02/skos/core#narrower",     "http://www.w3.org/2004/02/skos/core#broader"),
    "has subtypes":         ("http://www.w3.org/2004/02/skos/core#narrower",     "http://www.w3.org/2004/02/skos/core#broader"),
    "is related to":        ("http://www.w3.org/2004/02/skos/core#related",      "http://www.w3.org/2004/02/skos/core#related"),
    "is associated with":   ("http://www.w3.org/2004/02/skos/core#related",      "http://www.w3.org/2004/02/skos/core#related"),
    "is part of":           ("http://purl.org/dc/terms/isPartOf",                "http://purl.org/dc/terms/hasPart"),
    "belongs to":           ("http://purl.org/dc/terms/isPartOf",                "http://purl.org/dc/terms/hasPart"),
    "exactly the same as":  ("http://www.w3.org/2004/02/skos/core#exactMatch",   None),
    "means the same as":    ("http://www.w3.org/2004/02/skos/core#exactMatch",   None),
    "is very similar to":   ("http://www.w3.org/2004/02/skos/core#closeMatch",   None),
    "is a narrower version of": ("http://www.w3.org/2004/02/skos/core#narrowMatch", None),
    "is a broader version of":  ("http://www.w3.org/2004/02/skos/core#broadMatch",  None),
    "is loosely related to":    ("http://www.w3.org/2004/02/skos/core#relatedMatch", None),
    # Role relationships (glossary-agent custom vocabulary)
    "playsroleof":              ("https://vocab.glossary-agent.io/playsRoleOf",     "https://vocab.glossary-agent.io/isRolePlayedBy"),
    "isroleplayedby":           ("https://vocab.glossary-agent.io/isRolePlayedBy",  "https://vocab.glossary-agent.io/playsRoleOf"),
    "plays the role of":        ("https://vocab.glossary-agent.io/playsRoleOf",     "https://vocab.glossary-agent.io/isRolePlayedBy"),
    "is role-played by":        ("https://vocab.glossary-agent.io/isRolePlayedBy",  "https://vocab.glossary-agent.io/playsRoleOf"),
    "is a role of":             ("https://vocab.glossary-agent.io/playsRoleOf",     "https://vocab.glossary-agent.io/isRolePlayedBy"),
}

VALID_RELATIONSHIPS = sorted({
    "broader", "narrower", "related", "isPartOf", "hasPart",
    "exactMatch", "closeMatch", "narrowMatch", "broadMatch", "relatedMatch",
    "playsRoleOf", "isRolePlayedBy",
    "is a type of", "includes", "is related to", "is part of",
    "exactly the same as", "is very similar to",
    "is a narrower version of", "is a broader version of", "is loosely related to",
    "plays the role of", "is role-played by",
})

FIELD_MAP = {
    "definition":     "skos:definition",
    "name":           "skos:prefLabel",
    "notes":          "skos:scopeNote",
    "editorial_note": "skos:editorialNote",
    "hidden_label":   "skos:hiddenLabel",
    "owner":          "dcterms:creator",
}


def resolve_relationship(rel: str) -> tuple[str, str | None] | None:
    return _RELS.get(rel.lower().strip())


def _infer_namespace(config: GlossaryConfig, domain: str | None) -> str:
    if domain:
        ns = config.namespaces.domains.get(domain)
        if ns:
            return ns
    return config.namespaces.default


def _reload_iri(graph: GlossaryGraph, iri: str, file_path: Path) -> None:
    graph.remove_subject_triples(iri)
    graph.local.parse(str(file_path), format="json-ld")


# --- Public operations ---

def create_term(
    graph: GlossaryGraph,
    repo_path: Path,
    name: str,
    definition: str,
    domain: str | None = None,
    synonyms: list[str] | None = None,
    notes: str | None = None,
    owner: str | None = None,
) -> dict:
    namespace = _infer_namespace(graph.config, domain)
    iri = name_to_iri(name, namespace, graph.config.iri_strategy)

    if graph.term_exists(iri):
        return {"status": "error", "message": f"A term called '{name}' already exists at {iri}."}

    doc = build_term_doc(
        iri=iri, name=name, definition=definition,
        synonyms=synonyms, notes=notes, owner=owner,
        in_scheme=namespace.rstrip("/"),
    )
    file_path = iri_to_path(iri, repo_path)
    write_jsonld(doc, file_path)
    graph.local.parse(str(file_path), format="json-ld")

    warnings = validate(graph.local)
    result = {
        "status": "created",
        "iri": iri,
        "file": str(file_path.relative_to(repo_path)),
        "name": name,
        "namespace": namespace,
        "domain": domain or "(default)",
        "warnings": warnings,
    }
    append_event(repo_path, TermCreatedEvent(
        iri=iri, name=name, definition=definition,
        namespace=namespace, domain=domain or "(default)",
        file=str(file_path.relative_to(repo_path)),
        synonyms=synonyms or [], notes=notes, owner=owner,
    ))
    return result


def update_term(
    graph: GlossaryGraph,
    repo_path: Path,
    iri: str,
    field: str,
    value: str,
) -> dict:
    iri = _resolve_iri(graph, iri)
    if isinstance(iri, dict):
        return iri  # error or ambiguous

    file_path = iri_to_path(iri, repo_path)
    if not file_path.exists():
        return {"status": "error", "message": f"File not found for {iri}"}

    doc = read_jsonld(file_path)
    rdf_field = FIELD_MAP.get(field.lower(), field)

    existing = doc.get(rdf_field)
    old_value = existing.get("@value") if isinstance(existing, dict) else existing

    if rdf_field in ("skos:definition", "skos:prefLabel", "skos:scopeNote", "skos:editorialNote", "skos:hiddenLabel"):
        doc[rdf_field] = {"@language": "en", "@value": value}
    else:
        doc[rdf_field] = value
    doc["dcterms:modified"] = {"@type": "xsd:dateTime", "@value": now_iso()}

    write_jsonld(doc, file_path)
    _reload_iri(graph, iri, file_path)

    warnings = validate(graph.local)
    result = {"status": "updated", "iri": iri, "field": field, "old_value": old_value, "new_value": value, "warnings": warnings}
    append_event(repo_path, TermUpdatedEvent(iri=iri, field=field, old_value=old_value, new_value=value))
    return result


def delete_term(
    graph: GlossaryGraph,
    repo_path: Path,
    iri: str,
    confirmed: bool = False,
) -> dict:
    if not graph.term_exists(iri):
        return {"status": "error", "message": f"Term not found: {iri}"}

    name = graph._get_label(URIRef(iri))
    relationships = graph.get_relationships(iri)
    referencing = graph.get_referencing_iris(iri)

    if not confirmed:
        return {
            "status": "pending_confirmation",
            "iri": iri,
            "name": name,
            "outgoing_relationships": len(relationships),
            "referenced_by_count": len(referencing),
            "referenced_by": referencing,
            "message": (
                f"This will permanently delete '{name}' ({iri}). "
                f"It has {len(relationships)} outgoing relationship(s) and is referenced by "
                f"{len(referencing)} other term(s). Call delete_term again with confirmed=true to proceed."
            ),
        }

    updated_files: list[str] = []

    # Remove references from other files
    for ref_iri in referencing:
        ref_path = iri_to_path(ref_iri, repo_path)
        if ref_path.exists():
            doc, changed = remove_ref_from_doc(read_jsonld(ref_path), iri)
            if changed:
                write_jsonld(doc, ref_path)
                _reload_iri(graph, ref_iri, ref_path)
                updated_files.append(str(ref_path.relative_to(repo_path)))

    # Delete the term's own file
    file_path = iri_to_path(iri, repo_path)
    if file_path.exists():
        file_path.unlink()

    graph.remove_subject_all(iri)

    result = {
        "status": "deleted",
        "iri": iri,
        "name": name,
        "files_updated": updated_files,
    }
    append_event(repo_path, TermDeletedEvent(iri=iri, name=name, files_updated=updated_files))
    return result


def relate_terms(
    graph: GlossaryGraph,
    repo_path: Path,
    source_iri: str,
    target_iri: str,
    relationship: str,
) -> dict:
    rel_info = resolve_relationship(relationship)
    if rel_info is None:
        return {
            "status": "error",
            "message": f"Unknown relationship: '{relationship}'. Valid values: {VALID_RELATIONSHIPS}",
        }

    fwd, inv = rel_info
    symmetric = inv == fwd

    if not graph.term_exists(source_iri):
        return {"status": "error", "message": f"Source term not found: {source_iri}"}
    if not graph.term_exists(target_iri):
        return {"status": "error", "message": f"Target term not found: {target_iri}"}

    source_name = graph._get_label(URIRef(source_iri))
    target_name = graph._get_label(URIRef(target_iri))

    src_path = iri_to_path(source_iri, repo_path)
    tgt_path = iri_to_path(target_iri, repo_path)

    updated_files: list[str] = []

    # Write forward relationship to source file
    if src_path.exists():
        doc = add_rel_to_doc(read_jsonld(src_path), fwd, target_iri)
        write_jsonld(doc, src_path)
        _reload_iri(graph, source_iri, src_path)
        updated_files.append(str(src_path.relative_to(repo_path)))

    # Write inverse to target file
    if inv and tgt_path.exists():
        doc = add_rel_to_doc(read_jsonld(tgt_path), inv, source_iri)
        write_jsonld(doc, tgt_path)
        _reload_iri(graph, target_iri, tgt_path)
        if str(tgt_path.relative_to(repo_path)) not in updated_files:
            updated_files.append(str(tgt_path.relative_to(repo_path)))

    warnings = validate(graph.local)
    result = {
        "status": "related",
        "source": {"iri": source_iri, "name": source_name},
        "target": {"iri": target_iri, "name": target_name},
        "relationship": relationship,
        "predicate": fwd,
        "inverse_predicate": inv,
        "symmetric": symmetric,
        "files_updated": updated_files,
        "warnings": warnings,
    }
    append_event(repo_path, RelationshipAddedEvent(
        source_iri=source_iri, source_name=source_name,
        target_iri=target_iri, target_name=target_name,
        relationship=relationship, predicate=fwd, inverse_predicate=inv,
    ))
    return result


def remove_relationship(
    graph: GlossaryGraph,
    repo_path: Path,
    source_iri: str,
    target_iri: str,
    relationship: str,
) -> dict:
    rel_info = resolve_relationship(relationship)
    if rel_info is None:
        return {"status": "error", "message": f"Unknown relationship: '{relationship}'"}

    fwd, inv = rel_info
    updated_files: list[str] = []

    src_path = iri_to_path(source_iri, repo_path)
    if src_path.exists():
        doc = remove_rel_from_doc(read_jsonld(src_path), fwd, target_iri)
        write_jsonld(doc, src_path)
        _reload_iri(graph, source_iri, src_path)
        updated_files.append(str(src_path.relative_to(repo_path)))

    if inv:
        tgt_path = iri_to_path(target_iri, repo_path)
        if tgt_path.exists():
            doc = remove_rel_from_doc(read_jsonld(tgt_path), inv, source_iri)
            write_jsonld(doc, tgt_path)
            _reload_iri(graph, target_iri, tgt_path)
            if str(tgt_path.relative_to(repo_path)) not in updated_files:
                updated_files.append(str(tgt_path.relative_to(repo_path)))

    result = {
        "status": "relationship_removed",
        "source_iri": source_iri,
        "target_iri": target_iri,
        "relationship": relationship,
        "files_updated": updated_files,
    }
    append_event(repo_path, RelationshipRemovedEvent(
        source_iri=source_iri, target_iri=target_iri,
        relationship=relationship, files_updated=updated_files,
    ))
    return result


def rename_term(
    graph: GlossaryGraph,
    repo_path: Path,
    iri: str,
    new_name: str | None = None,
    new_domain: str | None = None,
    confirmed: bool = False,
) -> dict:
    iri = _resolve_iri(graph, iri)
    if isinstance(iri, dict):
        return iri

    if new_name is None and new_domain is None:
        return {"status": "error", "message": "Provide at least one of: new_name, new_domain"}

    old_name = graph._get_label(URIRef(iri))
    effective_name = new_name or old_name

    if new_domain:
        new_namespace = _infer_namespace(graph.config, new_domain)
    else:
        # Preserve current namespace: scheme://authority/path-up-to-last-segment/
        parsed = urlparse(iri)
        parent = parsed.path.rsplit("/", 1)[0]
        new_namespace = f"{parsed.scheme}://{parsed.netloc}{parent}/"

    new_iri = name_to_iri(effective_name, new_namespace, graph.config.iri_strategy)

    if new_iri == iri:
        return {"status": "no_change", "message": "The new name and domain produce the same IRI — nothing to do."}
    if graph.term_exists(new_iri):
        return {"status": "error", "message": f"A term already exists at {new_iri}"}

    referencing = graph.get_referencing_iris(iri)
    old_path = iri_to_path(iri, repo_path)
    new_path = iri_to_path(new_iri, repo_path)

    if not confirmed:
        affected = [str(old_path.relative_to(repo_path))] + [
            str(iri_to_path(r, repo_path).relative_to(repo_path)) for r in referencing
        ]
        return {
            "status": "pending_confirmation",
            "old_iri": iri,
            "new_iri": new_iri,
            "old_name": old_name,
            "new_name": effective_name,
            "old_file": str(old_path.relative_to(repo_path)),
            "new_file": str(new_path.relative_to(repo_path)),
            "referencing_terms": len(referencing),
            "files_to_update": affected,
            "message": (
                f"This will rename '{old_name}' to '{effective_name}', changing its IRI from "
                f"{iri} to {new_iri}. {len(referencing)} other term(s) reference this IRI and "
                f"will be updated. Call rename_term again with confirmed=true to proceed."
            ),
        }

    if not old_path.exists():
        return {"status": "error", "message": f"File not found: {old_path}"}

    doc = read_jsonld(old_path)
    doc, _ = replace_iri_in_doc(doc, iri, new_iri)
    if new_name:
        doc["skos:prefLabel"] = {"@language": "en", "@value": new_name}
    if new_domain:
        doc["skos:inScheme"] = {"@id": new_namespace.rstrip("/")}
    doc["dcterms:modified"] = {"@type": "xsd:dateTime", "@value": now_iso()}

    write_jsonld(doc, new_path)
    old_path.unlink()

    graph.remove_subject_all(iri)
    graph.local.parse(str(new_path), format="json-ld")

    updated_files = [str(new_path.relative_to(repo_path))]
    for ref_iri in referencing:
        ref_path = iri_to_path(ref_iri, repo_path)
        if ref_path.exists():
            ref_doc, changed = replace_iri_in_doc(read_jsonld(ref_path), iri, new_iri)
            if changed:
                write_jsonld(ref_doc, ref_path)
                _reload_iri(graph, ref_iri, ref_path)
                updated_files.append(str(ref_path.relative_to(repo_path)))

    warnings = validate(graph.local)
    result = {
        "status": "renamed",
        "old_iri": iri,
        "new_iri": new_iri,
        "old_name": old_name,
        "new_name": effective_name,
        "files_updated": updated_files,
        "warnings": warnings,
    }
    append_event(repo_path, TermRenamedEvent(
        old_iri=iri, new_iri=new_iri,
        old_name=old_name, new_name=effective_name,
        files_updated=updated_files,
    ))
    return result


# --- Internal helpers ---

def _resolve_iri(graph: GlossaryGraph, iri_or_name: str) -> str | dict:
    """Return a confirmed IRI or an error/ambiguous dict."""
    if graph.term_exists(iri_or_name):
        return iri_or_name
    matches = graph.find_terms(iri_or_name)
    if len(matches) == 1:
        return matches[0]["iri"]
    if len(matches) > 1:
        return {"status": "ambiguous", "message": f"Multiple terms match '{iri_or_name}'. Use the full IRI.", "matches": matches}
    return {"status": "error", "message": f"Term not found: '{iri_or_name}'"}
