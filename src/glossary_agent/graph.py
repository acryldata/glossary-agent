from __future__ import annotations
import hashlib
import logging
from pathlib import Path

from rdflib import ConjunctiveGraph, Graph, URIRef, Literal as RDFLiteral
from rdflib.namespace import SKOS, DCTERMS, RDF

from .config import GlossaryConfig

logger = logging.getLogger(__name__)

LOCAL_GRAPH = URIRef("urn:graph:local")
LARGE_GRAPH_THRESHOLD = 10_000


def external_graph_iri(ext_id: str) -> URIRef:
    return URIRef(f"urn:graph:external:{ext_id}")


class GlossaryGraph:
    def __init__(self, repo_path: Path, config: GlossaryConfig) -> None:
        self.repo_path = repo_path
        self.config = config
        self.cg = ConjunctiveGraph()
        self._load_local()
        self._load_external()

    # --- Loading ---

    def _load_local(self) -> None:
        local = self.cg.get_context(LOCAL_GRAPH)
        files = list(self.repo_path.rglob("*.jsonld"))
        for f in files:
            try:
                local.parse(str(f), format="json-ld")
            except Exception as e:
                logger.warning("Could not parse %s: %s", f, e)
        triple_count = len(local)
        logger.info("Loaded %d file(s), %d triple(s)", len(files), triple_count)
        if triple_count > LARGE_GRAPH_THRESHOLD:
            logger.warning("Large graph: %d triples — queries may be slow.", triple_count)

    def _load_external(self) -> None:
        for ext in self.config.external_ontologies:
            if not ext.loaded_at_startup:
                continue
            ext_ctx = self.cg.get_context(external_graph_iri(ext.id))
            source = ext.source
            if source.startswith("file://"):
                source = str(self.repo_path / source[len("file://"):])
            try:
                ext_ctx.parse(source, format=ext.format)
                logger.info("Loaded external ontology '%s': %d triple(s)", ext.id, len(ext_ctx))
            except Exception as e:
                logger.warning("Could not load external ontology '%s': %s", ext.id, e)

    def reload(self) -> None:
        self.cg = ConjunctiveGraph()
        self._load_local()
        self._load_external()

    # --- Properties ---

    @property
    def local(self) -> Graph:
        return self.cg.get_context(LOCAL_GRAPH)

    def version_hash(self) -> str:
        lines = sorted(f"{s} {p} {o}" for s, p, o in self.local)
        return hashlib.sha256("\n".join(lines).encode()).hexdigest()[:16]

    # --- Existence & lookup ---

    def term_exists(self, iri: str) -> bool:
        return (URIRef(iri), RDF.type, SKOS.Concept) in self.local

    def get_term_data(self, iri: str) -> dict | None:
        subject = URIRef(iri)
        if not self.term_exists(iri):
            return None
        data: dict = {"@id": iri}
        for pred, obj in self.local.predicate_objects(subject):
            key = str(pred)
            if isinstance(obj, RDFLiteral):
                val: object = {"@value": str(obj)}
                if obj.language:
                    val = {**val, "@language": obj.language}  # type: ignore[arg-type]
                if obj.datatype:
                    val = {**val, "@type": str(obj.datatype)}  # type: ignore[arg-type]
            elif isinstance(obj, URIRef):
                val = {"@id": str(obj)}
            else:
                continue
            if key in data:
                existing = data[key]
                if not isinstance(existing, list):
                    data[key] = [existing]
                data[key].append(val)  # type: ignore[union-attr]
            else:
                data[key] = val
        return data

    def list_terms(self, domain_prefix: str | None = None) -> list[dict]:
        results = []
        for subject in self.local.subjects(RDF.type, SKOS.Concept):
            iri = str(subject)
            if domain_prefix and not iri.startswith(domain_prefix):
                continue
            results.append({
                "iri": iri,
                "name": self._get_label(subject),
                "definition": self._get_definition(subject),
            })
        return sorted(results, key=lambda x: x["name"].lower())

    def find_terms(self, query: str) -> list[dict]:
        q = query.lower()
        results = []
        for subject in self.local.subjects(RDF.type, SKOS.Concept):
            label = self._get_label(subject)
            defn = self._get_definition(subject)
            if q in label.lower() or q in defn.lower():
                results.append({"iri": str(subject), "name": label, "definition": defn})
        return results

    def get_relationships(self, iri: str) -> list[dict]:
        subject = URIRef(iri)
        rel_predicates = [
            (SKOS.broader, "broader"),
            (SKOS.narrower, "narrower"),
            (SKOS.related, "related"),
            (DCTERMS.isPartOf, "isPartOf"),
            (DCTERMS.hasPart, "hasPart"),
            (SKOS.exactMatch, "exactMatch"),
            (SKOS.closeMatch, "closeMatch"),
            (SKOS.narrowMatch, "narrowMatch"),
            (SKOS.broadMatch, "broadMatch"),
            (SKOS.relatedMatch, "relatedMatch"),
        ]
        results = []
        for pred, name in rel_predicates:
            for obj in self.local.objects(subject, pred):
                results.append({
                    "relationship": name,
                    "target_iri": str(obj),
                    "target_name": self._get_label(obj),
                })
        return results

    def get_referencing_iris(self, iri: str) -> list[str]:
        """IRIs of terms that reference this IRI in any predicate."""
        obj = URIRef(iri)
        return [
            str(s) for s in self.local.subjects(None, obj)
            if isinstance(s, URIRef) and str(s) != iri
        ]

    # --- Mutations ---

    def remove_subject_triples(self, iri: str) -> None:
        """Remove all triples where iri is the subject (leaves object references intact)."""
        self.local.remove((URIRef(iri), None, None))

    def remove_subject_all(self, iri: str) -> None:
        """Remove all triples where iri appears as subject or object."""
        ref = URIRef(iri)
        self.local.remove((ref, None, None))
        self.local.remove((None, None, ref))

    def remove_triple(self, subject: str, predicate: str, obj: str) -> None:
        self.local.remove((URIRef(subject), URIRef(predicate), URIRef(obj)))

    # --- Helpers ---

    def _get_label(self, subject: URIRef) -> str:
        for obj in self.local.objects(subject, SKOS.prefLabel):
            return str(obj)
        return str(subject).split("/")[-1]

    def _get_definition(self, subject: URIRef) -> str:
        for obj in self.local.objects(subject, SKOS.definition):
            return str(obj)
        return ""
