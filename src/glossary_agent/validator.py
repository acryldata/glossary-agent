from __future__ import annotations
import logging
from io import StringIO
from rdflib import Graph

logger = logging.getLogger(__name__)


def run_skosify(graph: Graph) -> list[str]:
    """Run Skosify checks on a copy of the graph; return plain-English warnings."""
    issues: list[str] = []
    try:
        import skosify
        import logging as _logging

        copy = Graph()
        for triple in graph:
            copy.add(triple)

        log_capture = StringIO()
        handler = _logging.StreamHandler(log_capture)
        handler.setLevel(_logging.WARNING)
        skosify_logger = _logging.getLogger("skosify")
        skosify_logger.addHandler(handler)
        try:
            skosify.skosify(copy)
        finally:
            skosify_logger.removeHandler(handler)

        for line in log_capture.getvalue().splitlines():
            line = line.strip()
            if line:
                issues.append(_translate_skosify(line))
    except ImportError:
        logger.debug("skosify not installed — skipping SKOS integrity checks")
    except (Exception, SystemExit) as e:
        logger.warning("Skosify error: %s", e)
    return issues


def run_shacl(graph: Graph, shapes_path: str | None = None) -> list[str]:
    """Run SHACL validation; return plain-English warnings. No-op if shapes_path is None."""
    if shapes_path is None:
        return []
    issues: list[str] = []
    try:
        from pyshacl import validate
        from rdflib import Graph as RDFGraph

        shapes = RDFGraph()
        shapes.parse(shapes_path)
        conforms, _, results_text = validate(graph, shacl_graph=shapes, abort_on_first=False)
        if not conforms:
            for line in results_text.splitlines():
                if "Constraint Violation" in line or "Message:" in line:
                    issues.append(_translate_shacl(line))
    except ImportError:
        logger.debug("pyshacl not installed — skipping SHACL validation")
    except Exception as e:
        logger.warning("SHACL error: %s", e)
    return issues


def validate(graph: Graph, shapes_path: str | None = None) -> list[str]:
    issues = run_skosify(graph)
    issues.extend(run_shacl(graph, shapes_path))
    return issues


def _translate_skosify(msg: str) -> str:
    m = msg.lower()
    if "broader" in m and "narrower" in m:
        return "A broader/narrower relationship was missing its inverse — auto-corrected."
    if "cycle" in m or "loop" in m:
        return "Circular hierarchy detected: a term cannot be its own ancestor."
    if "preflabel" in m or "pref_label" in m:
        return "A term is missing a preferred label."
    if "inscheme" in m or "in_scheme" in m:
        return "A term is not assigned to any concept scheme. Consider assigning it to a domain."
    return msg


def _translate_shacl(msg: str) -> str:
    if "minCount" in msg:
        return "A required field is missing on one or more terms."
    if "maxLength" in msg or "minLength" in msg:
        return "A field value is outside the allowed length."
    if "pattern" in msg.lower():
        return "A field value does not match the required format."
    return f"Validation issue: {msg}"
