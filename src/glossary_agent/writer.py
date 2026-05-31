from __future__ import annotations
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

STANDARD_CONTEXT: dict = {
    "skos": "http://www.w3.org/2004/02/skos/core#",
    "rdfs": "http://www.w3.org/2000/01/rdf-schema#",
    "owl": "http://www.w3.org/2002/07/owl#",
    "dcterms": "http://purl.org/dc/terms/",
    "xsd": "http://www.w3.org/2001/XMLSchema#",
    "sh": "http://www.w3.org/ns/shacl#",
    "glo": "https://vocab.glossary-agent.io/",
    "prefLabel": "skos:prefLabel",
    "definition": "skos:definition",
    "altLabel": "skos:altLabel",
    "hiddenLabel": "skos:hiddenLabel",
    "scopeNote": "skos:scopeNote",
    "editorialNote": "skos:editorialNote",
    "broader": {"@id": "skos:broader", "@type": "@id"},
    "narrower": {"@id": "skos:narrower", "@type": "@id"},
    "related": {"@id": "skos:related", "@type": "@id"},
    "exactMatch": {"@id": "skos:exactMatch", "@type": "@id"},
    "closeMatch": {"@id": "skos:closeMatch", "@type": "@id"},
    "narrowMatch": {"@id": "skos:narrowMatch", "@type": "@id"},
    "broadMatch": {"@id": "skos:broadMatch", "@type": "@id"},
    "relatedMatch": {"@id": "skos:relatedMatch", "@type": "@id"},
    "isPartOf": {"@id": "dcterms:isPartOf", "@type": "@id"},
    "hasPart": {"@id": "dcterms:hasPart", "@type": "@id"},
    "playsRoleOf": {"@id": "glo:playsRoleOf", "@type": "@id"},
    "isRolePlayedBy": {"@id": "glo:isRolePlayedBy", "@type": "@id"},
    "created": {"@id": "dcterms:created", "@type": "xsd:dateTime"},
    "modified": {"@id": "dcterms:modified", "@type": "xsd:dateTime"},
    "creator": "dcterms:creator",
    "inScheme": {"@id": "skos:inScheme", "@type": "@id"},
    "member": {"@id": "skos:member", "@type": "@id"},
}

# Expanded predicate URI → short JSON-LD key used in files
_PRED_TO_KEY: dict[str, str] = {
    "http://www.w3.org/2004/02/skos/core#broader": "skos:broader",
    "http://www.w3.org/2004/02/skos/core#narrower": "skos:narrower",
    "http://www.w3.org/2004/02/skos/core#related": "skos:related",
    "http://www.w3.org/2004/02/skos/core#exactMatch": "skos:exactMatch",
    "http://www.w3.org/2004/02/skos/core#closeMatch": "skos:closeMatch",
    "http://www.w3.org/2004/02/skos/core#narrowMatch": "skos:narrowMatch",
    "http://www.w3.org/2004/02/skos/core#broadMatch": "skos:broadMatch",
    "http://www.w3.org/2004/02/skos/core#relatedMatch": "skos:relatedMatch",
    "http://purl.org/dc/terms/isPartOf": "dcterms:isPartOf",
    "http://purl.org/dc/terms/hasPart": "dcterms:hasPart",
    "https://vocab.glossary-agent.io/playsRoleOf": "glo:playsRoleOf",
    "https://vocab.glossary-agent.io/isRolePlayedBy": "glo:isRolePlayedBy",
}


def predicate_to_key(predicate: str) -> str:
    return _PRED_TO_KEY.get(predicate, predicate)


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
    return repo_path / (rel + ".jsonld")


def build_term_doc(
    iri: str,
    name: str,
    definition: str,
    synonyms: list[str] | None = None,
    notes: str | None = None,
    owner: str | None = None,
    in_scheme: str | None = None,
) -> dict:
    ts = now_iso()
    doc: dict = {
        "@context": STANDARD_CONTEXT,
        "@id": iri,
        "@type": "skos:Concept",
        "skos:prefLabel": {"@language": "en", "@value": name},
        "skos:definition": {"@language": "en", "@value": definition},
        "dcterms:created": {"@type": "xsd:dateTime", "@value": ts},
        "dcterms:modified": {"@type": "xsd:dateTime", "@value": ts},
    }
    if synonyms:
        doc["skos:altLabel"] = [{"@language": "en", "@value": s} for s in synonyms]
    if notes:
        doc["skos:scopeNote"] = {"@language": "en", "@value": notes}
    if owner:
        doc["dcterms:creator"] = owner
    if in_scheme:
        doc["skos:inScheme"] = {"@id": in_scheme}
    return doc


def write_jsonld(doc: dict, file_path: Path) -> None:
    file_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = file_path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=2, ensure_ascii=False)
        f.write("\n")
    tmp.rename(file_path)


def read_jsonld(file_path: Path) -> dict:
    with open(file_path, encoding="utf-8") as f:
        return json.load(f)


def add_rel_to_doc(doc: dict, predicate: str, target_iri: str) -> dict:
    key = predicate_to_key(predicate)
    val: dict = {"@id": target_iri}
    if key in doc:
        existing = doc[key]
        if isinstance(existing, list):
            if val not in existing:
                existing.append(val)
        elif existing != val:
            doc[key] = [existing, val]
    else:
        doc[key] = val
    doc["dcterms:modified"] = {"@type": "xsd:dateTime", "@value": now_iso()}
    return doc


def remove_rel_from_doc(doc: dict, predicate: str, target_iri: str) -> dict:
    key = predicate_to_key(predicate)
    val: dict = {"@id": target_iri}
    if key not in doc:
        return doc
    existing = doc[key]
    if isinstance(existing, list):
        filtered = [v for v in existing if v != val]
        if filtered:
            doc[key] = filtered
        else:
            del doc[key]
    elif existing == val:
        del doc[key]
    doc["dcterms:modified"] = {"@type": "xsd:dateTime", "@value": now_iso()}
    return doc


def replace_iri_in_doc(doc: dict, old_iri: str, new_iri: str) -> tuple[dict, bool]:
    """Replace all occurrences of old_iri with new_iri in a doc. Returns (doc, changed)."""
    old_ref = {"@id": old_iri}
    new_ref = {"@id": new_iri}
    changed = False
    for key in list(doc.keys()):
        if key == "@context":
            continue
        if key == "@id":
            if doc[key] == old_iri:
                doc[key] = new_iri
                changed = True
        elif isinstance(doc[key], list):
            new_list = [new_ref if v == old_ref else v for v in doc[key]]
            if new_list != doc[key]:
                doc[key] = new_list
                changed = True
        elif doc[key] == old_ref:
            doc[key] = new_ref
            changed = True
    if changed:
        doc["dcterms:modified"] = {"@type": "xsd:dateTime", "@value": now_iso()}
    return doc, changed


def remove_ref_from_doc(doc: dict, target_iri: str) -> tuple[dict, bool]:
    """Remove all references to target_iri from a doc. Returns (doc, changed)."""
    val: dict = {"@id": target_iri}
    changed = False
    for key in list(doc.keys()):
        if key.startswith("@"):
            continue
        if doc[key] == val:
            del doc[key]
            changed = True
        elif isinstance(doc[key], list):
            filtered = [v for v in doc[key] if v != val]
            if len(filtered) != len(doc[key]):
                if filtered:
                    doc[key] = filtered
                else:
                    del doc[key]
                changed = True
    if changed:
        doc["dcterms:modified"] = {"@type": "xsd:dateTime", "@value": now_iso()}
    return doc, changed
