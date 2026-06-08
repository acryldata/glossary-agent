"""Conflict detection and resolution for Turtle glossary files.

When two branches edit the same term, git leaves conflict markers in the .ttl
file. This module parses those markers, explains the differences in plain English,
and applies user choices to produce a clean resolved file.
"""
from __future__ import annotations

import json
from pathlib import Path

from rdflib import Graph, Literal, URIRef
from rdflib.namespace import DCTERMS, RDF, SKOS, XSD

from .writer import GA, FIELD_PREDICATES, now_iso, write_term

# Skip these predicates during conflict description — timestamps are auto-resolved
_AUTO_RESOLVE = {str(DCTERMS.modified), str(DCTERMS.created)}

_PRED_LABELS: dict[str, str] = {
    str(SKOS.prefLabel):      "name",
    str(SKOS.definition):     "definition",
    str(SKOS.scopeNote):      "notes",
    str(SKOS.editorialNote):  "editorial note",
    str(SKOS.hiddenLabel):    "hidden label",
    str(DCTERMS.creator):     "owner",
    str(SKOS.altLabel):       "synonym",
    str(SKOS.broader):        "broader (is a type of)",
    str(SKOS.narrower):       "narrower (includes)",
    str(SKOS.related):        "related to",
    str(DCTERMS.isPartOf):    "is part of",
    str(DCTERMS.hasPart):     "has part",
    str(SKOS.exactMatch):     "exactly the same as",
    str(SKOS.closeMatch):     "very similar to",
    str(SKOS.narrowMatch):    "narrower version of",
    str(SKOS.broadMatch):     "broader version of",
    str(SKOS.relatedMatch):   "loosely related to",
    str(GA.playsRoleOf):      "plays the role of",
    str(GA.isRolePlayedBy):   "is role-played by",
    str(SKOS.inScheme):       "concept scheme",
}


def _pred_label(predicate: URIRef) -> str:
    return _PRED_LABELS.get(str(predicate), str(predicate).split("#")[-1].split("/")[-1])


def _parse_sections(content: str) -> tuple[str, str] | None:
    """Split a conflict-marked file into (ours, theirs) Turtle strings. Returns None if no markers."""
    if "<<<<<<<" not in content:
        return None
    ours: list[str] = []
    theirs: list[str] = []
    state = "common"
    for line in content.splitlines(keepends=True):
        s = line.rstrip()
        if s.startswith("<<<<<<<"):
            state = "ours"
        elif s.startswith("======="):
            state = "theirs"
        elif s.startswith(">>>>>>>"):
            state = "common"
        elif state == "common":
            ours.append(line)
            theirs.append(line)
        elif state == "ours":
            ours.append(line)
        else:
            theirs.append(line)
    return "".join(ours), "".join(theirs)


def _parse_turtle(turtle_str: str) -> Graph:
    g = Graph()
    try:
        g.parse(data=turtle_str, format="turtle")
    except Exception:
        pass
    return g


def _subject_iri(g: Graph) -> str | None:
    for s in g.subjects(RDF.type, SKOS.Concept):
        return str(s)
    return None


def describe_versions(ours_turtle: str, theirs_turtle: str) -> dict:
    """
    Compare two Turtle strings (our branch vs main) and return plain-English differences.

    Returns:
      {"status": "conflict", "term": str, "iri": str,
       "conflicts": [{"field": str, "yours": str | None, "theirs": str | None}]}
    """
    ours_g = _parse_turtle(ours_turtle)
    theirs_g = _parse_turtle(theirs_turtle)

    only_ours = set(ours_g) - set(theirs_g)
    only_theirs = set(theirs_g) - set(ours_g)

    by_pred: dict[str, dict] = {}
    for _, p, o in only_ours:
        if str(p) in _AUTO_RESOLVE:
            continue
        label = _pred_label(p)
        by_pred.setdefault(label, {})["yours"] = str(o)
    for _, p, o in only_theirs:
        if str(p) in _AUTO_RESOLVE:
            continue
        label = _pred_label(p)
        by_pred.setdefault(label, {})["theirs"] = str(o)

    iri = _subject_iri(ours_g) or _subject_iri(theirs_g) or ""
    term_name = next(
        (str(o) for _, p, o in ours_g.triples((None, SKOS.prefLabel, None))),
        iri.rsplit("/", 1)[-1],
    )

    return {
        "status": "conflict",
        "term": term_name,
        "iri": iri,
        "conflicts": [{"field": k, **v} for k, v in by_pred.items()],
    }


def resolve_versions(ours_turtle: str, theirs_turtle: str, choice: str) -> Graph:
    """
    Resolve two Turtle versions using the given choice.

    choice: "ours", "theirs", or JSON dict {"field": "ours"|"theirs"|"custom text"}
    Returns a resolved Graph with dcterms:modified set to now.
    """
    ours_g = _parse_turtle(ours_turtle)
    theirs_g = _parse_turtle(theirs_turtle)

    if choice == "ours":
        result_g = ours_g
    elif choice == "theirs":
        result_g = theirs_g
    else:
        field_choices: dict[str, str] = json.loads(choice)
        result_g = _merge_field_choices(ours_g, theirs_g, field_choices)

    iri_str = _subject_iri(result_g)
    if iri_str:
        subj = URIRef(iri_str)
        result_g.remove((subj, DCTERMS.modified, None))
        result_g.add((subj, DCTERMS.modified, Literal(now_iso(), datatype=XSD.dateTime)))

    return result_g


def is_conflicted(file_path: Path) -> bool:
    try:
        return "<<<<<<<" in file_path.read_text(encoding="utf-8")
    except OSError:
        return False


def describe_conflict(file_path: Path) -> dict:
    """
    Parse a conflicted .ttl file and return a plain-English description of what differs.

    Returns:
      {"status": "no_conflict"} if the file is clean.
      {"status": "conflict", "term": str, "iri": str, "file": str,
       "conflicts": [{"field": str, "yours": str | None, "theirs": str | None}]}
    """
    content = file_path.read_text(encoding="utf-8")
    sections = _parse_sections(content)
    if not sections:
        return {"status": "no_conflict"}

    ours_g = _parse_turtle(sections[0])
    theirs_g = _parse_turtle(sections[1])

    only_ours = set(ours_g) - set(theirs_g)
    only_theirs = set(theirs_g) - set(ours_g)

    by_pred: dict[str, dict] = {}
    for _, p, o in only_ours:
        if str(p) in _AUTO_RESOLVE:
            continue
        label = _pred_label(p)
        by_pred.setdefault(label, {})["yours"] = str(o)
    for _, p, o in only_theirs:
        if str(p) in _AUTO_RESOLVE:
            continue
        label = _pred_label(p)
        by_pred.setdefault(label, {})["theirs"] = str(o)

    iri = _subject_iri(ours_g) or _subject_iri(theirs_g) or file_path.stem
    term_name = next(
        (str(o) for _, p, o in ours_g.triples((None, SKOS.prefLabel, None))),
        file_path.stem,
    )

    return {
        "status": "conflict",
        "term": term_name,
        "iri": iri,
        "file": str(file_path),
        "conflicts": [{"field": k, **v} for k, v in by_pred.items()],
    }


def resolve(
    file_path: Path,
    choice: str,
    repo_path: Path,
) -> str:
    """
    Resolve a conflicted file and write the result back to disk.

    choice:
      "ours"   — keep our branch's version of the whole term
      "theirs" — take the incoming version of the whole term
      JSON object — {"field_name": "ours" | "theirs" | "custom text"}
        e.g. {"definition": "ours", "notes": "theirs", "owner": "jane@firm.com"}

    Returns the IRI of the resolved term.
    Caller must git-add the file after this call.
    """
    content = file_path.read_text(encoding="utf-8")
    sections = _parse_sections(content)
    if not sections:
        raise ValueError(f"No conflict markers in {file_path}")

    ours_g = _parse_turtle(sections[0])
    theirs_g = _parse_turtle(sections[1])

    if choice == "ours":
        result_g = ours_g
    elif choice == "theirs":
        result_g = theirs_g
    else:
        field_choices: dict[str, str] = json.loads(choice)
        result_g = _merge_field_choices(ours_g, theirs_g, field_choices)

    # Always set modified to now
    iri_str = _subject_iri(result_g)
    if iri_str:
        subj = URIRef(iri_str)
        result_g.remove((subj, DCTERMS.modified, None))
        result_g.add((subj, DCTERMS.modified, Literal(now_iso(), datatype=XSD.dateTime)))
        write_term(result_g, iri_str, file_path)

    return iri_str or ""


def _merge_field_choices(
    ours_g: Graph,
    theirs_g: Graph,
    field_choices: dict[str, str],
) -> Graph:
    """Build a resolved graph by applying per-field choices to ours as a base."""
    result = Graph()
    for triple in ours_g:
        result.add(triple)

    # Build label → predicate+lang map
    label_to_pred: dict[str, tuple[URIRef, str | None]] = {
        k: v for k, v in FIELD_PREDICATES.items()
    }
    # Also allow the friendly label keys from _PRED_LABELS (reverse lookup)
    label_to_uri: dict[str, str] = {v: k for k, v in _PRED_LABELS.items()}

    subj_str = _subject_iri(ours_g) or _subject_iri(theirs_g)
    if not subj_str:
        return result
    subj = URIRef(subj_str)

    for field_label, field_choice in field_choices.items():
        # Resolve predicate
        pred_info = label_to_pred.get(field_label)
        pred_uri_str = label_to_uri.get(field_label)

        if pred_info:
            pred = pred_info[0]
            lang = pred_info[1]
        elif pred_uri_str:
            pred = URIRef(pred_uri_str)
            lang = "en" if "Label" in pred_uri_str or "definition" in pred_uri_str else None
        else:
            continue

        if field_choice == "ours":
            pass  # already in result
        elif field_choice == "theirs":
            result.remove((subj, pred, None))
            for _, _, o in theirs_g.triples((subj, pred, None)):
                result.add((subj, pred, o))
        else:
            # Custom text value
            result.remove((subj, pred, None))
            lit = Literal(field_choice, lang=lang) if lang else Literal(field_choice)
            result.add((subj, pred, lit))

    return result
