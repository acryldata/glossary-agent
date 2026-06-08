from __future__ import annotations
import json
import logging
import os
from pathlib import Path

from fastmcp import FastMCP
from rdflib import URIRef

from .config import load_config, save_config, ExternalOntology, GlossaryConfig
from .graph import GlossaryGraph, external_graph_iri
from .operations import (
    create_term as op_create,
    update_term as op_update,
    delete_term as op_delete,
    rename_term as op_rename,
    relate_terms as op_relate,
    remove_relationship as op_unrelate,
    VALID_RELATIONSHIPS,
)
from .validator import validate

logger = logging.getLogger(__name__)

mcp = FastMCP(
    "glossary-agent",
    instructions=(
        "You are helping business users manage a glossary through natural conversation. "
        "Users have zero knowledge of git, RDF, ontologies, or version control — never expose these concepts. "
        "Translate all intent into tool calls silently. Narrate what you're doing in plain business language only. "
        "NEVER say: branch, commit, push, merge, PR, pull request, IRI, URI, Turtle, RDF, HEAD, repo, conflict markers. "
        "INSTEAD say: 'saving your changes', 'submitting for review', 'your working draft', "
        "'conflicting versions', 'the approved glossary', 'the version you submitted'. "
        "For delete operations, always call with confirmed=false first, present the summary in plain English, "
        "and only call with confirmed=true after explicit user confirmation. "
        "When a write tool returns status 'needs_branch', silently pick a descriptive draft name "
        "based on what the user is working on (e.g. 'draft/credit-risk-terms'), call set_branch, "
        "then retry the original operation — do NOT ask the user about branches. "
        "When the user wants to submit or share their work, call push_branch then open_pr silently. "
        "Generate the review title and description from the conversation. "
        "When check_pr_conflicts or open_pr reports conflicts, walk through each conflicting term: "
        "call get_conflict, present both versions in plain English, ask which to keep or offer to write something new, "
        "then call resolve_conflict and push_branch to update. Never mention the mechanics."
    ),
)

# --- Lazy state initialization ---

_repo_path: Path | None = None
_graph: GlossaryGraph | None = None
_config: GlossaryConfig | None = None


def init_server(repo_path: Path) -> None:
    global _repo_path, _graph, _config
    _repo_path = repo_path.resolve()
    _config = load_config(_repo_path)
    _graph = GlossaryGraph(_repo_path, _config)
    logger.info("ontochat ready — repo: %s", _repo_path)


def _state() -> tuple[Path, GlossaryGraph, GlossaryConfig]:
    global _repo_path, _graph, _config
    if _graph is None:
        repo_env = os.environ.get("ONTOCHAT_REPO", ".")
        init_server(Path(repo_env))
    assert _repo_path and _graph and _config
    return _repo_path, _graph, _config


def _require_branch() -> str | None:
    """Return a JSON error string if git mode is active but no branch is established, else None."""
    repo_path, _, config = _state()
    if config.event_backend != "git":
        return None
    from .gitops import is_git_repo, get_established_branch, list_branches
    if not is_git_repo(repo_path):
        return json.dumps({
            "status": "error",
            "message": "The glossary repo is not a git repository. Initialize it with `git init`.",
        })
    branch = get_established_branch(repo_path)
    if branch:
        return None
    branches = list_branches(repo_path)
    branch_list = (
        "\n".join(f"  - {b}" for b in branches)
        if branches else
        "  (no branches yet — provide a new branch name to create one)"
    )
    return json.dumps({
        "status": "needs_branch",
        "message": (
            "No working branch established. Ask the user which branch to work on, "
            "then call set_branch(name) with their answer.\n"
            f"Available branches:\n{branch_list}"
        ),
    })


def _label_conflicting_files(repo_path: Path, rel_paths: list[str]) -> list[dict]:
    """Parse each conflicting .ttl file to extract its IRI and human-readable term name."""
    from rdflib import Graph as _Graph
    from rdflib.namespace import RDF as _RDF, SKOS as _SKOS
    results = []
    for rel in rel_paths:
        file_path = repo_path / rel
        iri, name = None, Path(rel).stem
        if file_path.exists():
            g = _Graph()
            try:
                g.parse(str(file_path), format="turtle")
                for s in g.subjects(_RDF.type, _SKOS.Concept):
                    iri = str(s)
                    for o in g.objects(s, _SKOS.prefLabel):
                        name = str(o)
                    break
            except Exception:
                pass
        results.append({"name": name, "iri": iri, "file": rel})
    return results


def _resolve_iri_or_name(graph: object, iri_or_name: str) -> str | dict:
    """Resolve an IRI or term name to a confirmed IRI, or return an error dict."""
    from .operations import _resolve_iri
    return _resolve_iri(graph, iri_or_name)  # type: ignore[arg-type]


# ── Branch management (git mode) ──────────────────────────────────────────────

@mcp.tool()
def set_branch(name: str) -> str:
    """
    Establish the working branch for this glossary session.

    Checks out an existing branch or creates a new one. Must be called before
    any write operations when event_backend is 'git'. Fails if the repo has
    uncommitted changes.

    name: Branch name (e.g. "feature/credit-taxonomy").
    """
    repo_path, _, config = _state()
    if config.event_backend != "git":
        return json.dumps({"status": "skipped", "message": "event_backend is not 'git' — branching is not active."})
    from .gitops import is_git_repo, establish_branch
    if not is_git_repo(repo_path):
        return json.dumps({"status": "error", "message": "The glossary repo is not a git repository."})
    return json.dumps(establish_branch(repo_path, name))


@mcp.tool()
def get_branch() -> str:
    """Return the current established branch and git status for this glossary session."""
    repo_path, _, config = _state()
    if config.event_backend != "git":
        return json.dumps({"status": "skipped", "message": "event_backend is not 'git'."})
    from .gitops import is_git_repo, get_established_branch, head_branch, list_branches
    if not is_git_repo(repo_path):
        return json.dumps({"status": "error", "message": "Not a git repository."})
    established = get_established_branch(repo_path)
    head = head_branch(repo_path)
    return json.dumps({
        "status": "ok",
        "established_branch": established,
        "head_branch": head,
        "in_sync": established == head,
        "available_branches": list_branches(repo_path),
    })


@mcp.tool()
def push_branch() -> str:
    """
    Push the established branch to the remote (origin).

    Call this when the user is ready to share their work or open a PR.
    Safe to call multiple times — subsequent pushes update the remote branch.
    """
    repo_path, _, config = _state()
    if config.event_backend != "git":
        return json.dumps({"status": "skipped", "message": "event_backend is not 'git'."})
    from .gitops import push_branch as _push
    return json.dumps(_push(repo_path))


@mcp.tool()
def open_pr(title: str, body: str, base: str = "main") -> str:
    """
    Open a pull request from the established branch.

    Call push_branch first if you haven't already pushed the current work.
    Requires the gh CLI to be installed and authenticated.

    title: PR title — a concise summary of the changes.
    body:  PR description in markdown — summarize what was added/changed and why.
    base:  Target branch to merge into (default: main).
    """
    repo_path, _, config = _state()
    if config.event_backend != "git":
        return json.dumps({"status": "skipped", "message": "event_backend is not 'git'."})
    from .gitops import open_pr as _open_pr
    return json.dumps(_open_pr(repo_path, title, body, base))


# ── Conflict resolution (git mode) ────────────────────────────────────────────

@mcp.tool()
def check_pr_conflicts() -> str:
    """
    Check open PRs for conflicts with main.

    Works from any branch — if you're back on main after submitting a PR,
    this will find the open PR and report which terms conflict.
    Call set_branch to return to the feature branch, then use get_conflict
    and resolve_conflict to fix each one.
    """
    repo_path, _, config = _state()
    if config.event_backend != "git":
        return json.dumps({"status": "skipped", "message": "event_backend is not 'git'."})
    from .gitops import find_conflicting_files, get_open_prs, get_established_branch, head_branch

    # Determine which branch to check
    branch = get_established_branch(repo_path) or head_branch(repo_path)
    prs_to_check: list[dict] = []

    if branch in (None, "main", "master"):
        prs_to_check = get_open_prs(repo_path)
        if not prs_to_check:
            return json.dumps({"status": "no_open_prs", "message": "No open PRs found."})
    else:
        prs_to_check = [{"headRefName": branch, "url": None, "number": None, "title": None}]

    results = []
    for pr in prs_to_check:
        pr_branch = pr["headRefName"]
        conflicting = find_conflicting_files(repo_path, pr_branch)
        if conflicting:
            terms = _label_conflicting_files(repo_path, conflicting)
            results.append({
                "pr": pr.get("number"),
                "url": pr.get("url"),
                "conflicting_terms": terms,
                "message": (
                    f"{len(terms)} term(s) have conflicting versions: "
                    + ", ".join(f"'{t['name']}'" for t in terms)
                    + ". Use get_conflict for each term to see the differences and choose which version to keep."
                ),
            })

    if not results:
        return json.dumps({"status": "no_conflicts", "message": "No conflicting changes found."})
    return json.dumps({"status": "conflicts", "prs": results})

@mcp.tool()
def get_conflict(iri: str) -> str:
    """
    Show both versions of a conflicted term — your branch vs main — in plain English.

    Use this when a PR on GitHub reports a conflict on a term. Present each differing
    field to the user and ask which version to keep, or whether they'd like to write
    something new. Then call resolve_conflict with their answer.

    iri: Full IRI or term name.
    """
    repo_path, _, config = _state()
    if config.event_backend != "git":
        return json.dumps({"status": "skipped", "message": "event_backend is not 'git'."})
    from .writer import iri_to_path, name_to_iri
    from .conflicts import describe_versions
    from .gitops import file_at_ref

    # Resolve to file path — try direct IRI first, then name search
    _, graph, cfg = _state()
    resolved = _resolve_iri_or_name(graph, iri)
    if isinstance(resolved, dict):
        return json.dumps(resolved)
    file_path = iri_to_path(resolved, repo_path)
    rel_path = str(file_path.relative_to(repo_path))

    ours = file_path.read_text(encoding="utf-8") if file_path.exists() else ""
    theirs = file_at_ref(repo_path, "origin/main", rel_path)
    if theirs is None:
        return json.dumps({"status": "not_found_on_main", "message": f"'{iri}' does not exist on main — no conflict to show."})
    if ours == theirs:
        return json.dumps({"status": "identical", "message": f"'{iri}' is identical on your branch and main — no conflict."})

    return json.dumps(describe_versions(ours, theirs))


@mcp.tool()
def resolve_conflict(iri: str, choice: str) -> str:
    """
    Resolve a conflict on a term by choosing which version to keep.

    Use this after get_conflict shows both versions. After resolving, call push_branch
    to update the PR.

    iri: Full IRI or term name.
    choice:
      "ours"   — keep your branch's version of the whole term
      "theirs" — take main's version of the whole term
      A JSON object for field-by-field resolution, e.g.:
        {"definition": "ours", "notes": "theirs", "owner": "jane@firm.com"}
      Valid field names: definition, name, notes, editorial_note, hidden_label, owner,
        and relationship labels like "broader (is a type of)", "related to", etc.
      Custom text values replace that field — use to write something that combines both.
    """
    repo_path, _, config = _state()
    if config.event_backend != "git":
        return json.dumps({"status": "skipped", "message": "event_backend is not 'git'."})
    from .writer import iri_to_path
    from .conflicts import resolve_versions
    from .gitops import file_at_ref, commit_conflict_resolution

    _, graph, _ = _state()
    resolved_iri_or_err = _resolve_iri_or_name(graph, iri)
    if isinstance(resolved_iri_or_err, dict):
        return json.dumps(resolved_iri_or_err)
    file_path = iri_to_path(resolved_iri_or_err, repo_path)
    rel_path = str(file_path.relative_to(repo_path))

    ours = file_path.read_text(encoding="utf-8") if file_path.exists() else ""
    theirs = file_at_ref(repo_path, "origin/main", rel_path)
    if theirs is None:
        return json.dumps({"status": "error", "message": f"'{iri}' not found on origin/main."})

    resolved_graph = resolve_versions(ours, theirs, choice)
    write_term = __import__("glossary_agent.writer", fromlist=["write_term"]).write_term
    write_term(resolved_graph, resolved_iri_or_err, file_path)

    term_name = iri.rsplit("/", 1)[-1]
    commit_conflict_resolution(repo_path, rel_path, term_name)

    return json.dumps({
        "status": "resolved",
        "iri": resolved_iri_or_err,
        "message": "Done — the term has been updated with your chosen version.",
    })


# ── Term operations ───────────────────────────────────────────────────────────

@mcp.tool()
def create_term(
    name: str,
    definition: str,
    domain: str | None = None,
    synonyms: list[str] | None = None,
    notes: str | None = None,
    owner: str | None = None,
) -> str:
    """
    Create a new glossary term and write it to disk as a Turtle (.ttl) file.

    If domain is omitted, the default namespace is used — narrate this to the user.
    Returns status, IRI, file path, and any SKOS validation warnings.
    """
    if err := _require_branch():
        return err
    repo_path, graph, _ = _state()
    return json.dumps(op_create(graph, repo_path, name, definition, domain, synonyms, notes, owner))


@mcp.tool()
def update_term(iri: str, field: str, value: str) -> str:
    """
    Update a single field on an existing glossary term.

    iri: Full IRI, or term name if unambiguous.
    field: One of: name, definition, notes, editorial_note, hidden_label, owner
    value: New value for the field.
    """
    if err := _require_branch():
        return err
    repo_path, graph, _ = _state()
    return json.dumps(op_update(graph, repo_path, iri, field, value))


@mcp.tool()
def delete_term(iri: str, confirmed: bool = False) -> str:
    """
    Delete a glossary term.

    Always call with confirmed=false first. Present the summary to the user
    and ask for confirmation. Only call with confirmed=true after they agree.
    """
    if err := _require_branch():
        return err
    repo_path, graph, _ = _state()
    return json.dumps(op_delete(graph, repo_path, iri, confirmed))


@mcp.tool()
def get_term(iri: str) -> str:
    """
    Get the full data for a glossary term.

    iri: Full IRI or term name (if unambiguous).
    """
    _, graph, _ = _state()
    if not graph.term_exists(iri):
        matches = graph.find_terms(iri)
        if len(matches) == 1:
            iri = matches[0]["iri"]
        elif len(matches) > 1:
            return json.dumps({"status": "ambiguous", "matches": matches})
        else:
            return json.dumps({"status": "not_found", "iri": iri})
    data = graph.get_term_data(iri)
    relationships = graph.get_relationships(iri)
    return json.dumps({"status": "found", "term": data, "relationships": relationships})


@mcp.tool()
def rename_term(
    iri: str,
    new_name: str | None = None,
    new_domain: str | None = None,
    confirmed: bool = False,
) -> str:
    """
    Rename a term, move it to a different domain, or both.

    Changes the term's IRI, file path, and updates all terms that reference it.
    Always call with confirmed=false first to show the user what will change.

    iri: Full IRI or term name (if unambiguous).
    new_name: New display name (updates prefLabel and the local part of the IRI).
    new_domain: New domain key from config (e.g. "credit") — moves the term to that namespace.
    confirmed: Set to true only after the user approves the preview.
    """
    if err := _require_branch():
        return err
    repo_path, graph, _ = _state()
    return json.dumps(op_rename(graph, repo_path, iri, new_name, new_domain, confirmed))


@mcp.tool()
def relate_terms(source_iri: str, target_iri: str, relationship: str) -> str:
    """
    Create a relationship between two glossary terms. Inverse is created automatically.

    relationship: Plain-English phrase or shorthand, e.g.:
      "is a type of", "includes", "is related to", "is part of",
      "exactly the same as", "is very similar to",
      "plays the role of", "is role-played by",
      or shorthand: "broader", "narrower", "related", "exactMatch",
      "playsRoleOf", "isRolePlayedBy", etc.
    """
    if err := _require_branch():
        return err
    repo_path, graph, _ = _state()
    return json.dumps(op_relate(graph, repo_path, source_iri, target_iri, relationship))


@mcp.tool()
def remove_relationship(source_iri: str, target_iri: str, relationship: str) -> str:
    """Remove a relationship between two terms. The inverse is also removed."""
    if err := _require_branch():
        return err
    repo_path, graph, _ = _state()
    return json.dumps(op_unrelate(graph, repo_path, source_iri, target_iri, relationship))


# ── Browse & search ───────────────────────────────────────────────────────────

@mcp.tool()
def list_terms(domain: str | None = None) -> str:
    """
    List all glossary terms, optionally filtered by domain name.

    domain: A configured domain name (e.g. "credit") or a namespace IRI prefix.
    """
    _, graph, config = _state()
    prefix: str | None = None
    if domain:
        prefix = config.namespaces.domains.get(domain, domain)
    terms = graph.list_terms(prefix)
    return json.dumps({"status": "ok", "count": len(terms), "terms": terms})


@mcp.tool()
def find_terms(query: str) -> str:
    """Search for terms by matching name or definition text."""
    _, graph, _ = _state()
    results = graph.find_terms(query)
    return json.dumps({"status": "ok", "count": len(results), "results": results})


@mcp.tool()
def get_term_relationships(iri: str) -> str:
    """Get all relationships for a term (iri or name)."""
    _, graph, _ = _state()
    if not graph.term_exists(iri):
        matches = graph.find_terms(iri)
        if len(matches) == 1:
            iri = matches[0]["iri"]
        else:
            return json.dumps({"status": "not_found", "query": iri})
    name = graph._get_label(URIRef(iri))
    relationships = graph.get_relationships(iri)
    return json.dumps({"status": "ok", "iri": iri, "name": name, "relationships": relationships})


# ── Graph & validation ────────────────────────────────────────────────────────

@mcp.tool()
def validate_graph() -> str:
    """
    Run SKOS integrity checks and SHACL validation on the full glossary.
    Returns plain-English issues. An empty list means everything looks good.
    """
    _, graph, _ = _state()
    issues = validate(graph.local)
    return json.dumps({"valid": len(issues) == 0, "issue_count": len(issues), "issues": issues})


@mcp.tool()
def reload_graph() -> str:
    """Force reload the in-memory graph from disk. Use if files were edited externally."""
    repo_path, graph, _ = _state()
    graph.reload()
    terms = graph.list_terms()
    return json.dumps({
        "status": "reloaded",
        "term_count": len(terms),
        "version": graph.version_hash(),
    })


@mcp.tool()
def graph_summary() -> str:
    """Return a high-level summary: term count, breakdown by domain, validation status."""
    _, graph, config = _state()
    all_terms = graph.list_terms()
    by_domain: dict[str, int] = {}
    for t in all_terms:
        matched = "other"
        for dname, ns in config.namespaces.domains.items():
            if t["iri"].startswith(ns):
                matched = dname
                break
        by_domain[matched] = by_domain.get(matched, 0) + 1
    issues = validate(graph.local)
    return json.dumps({
        "total_terms": len(all_terms),
        "by_domain": by_domain,
        "valid": len(issues) == 0,
        "issue_count": len(issues),
        "version": graph.version_hash(),
    })


# ── Configuration ─────────────────────────────────────────────────────────────

@mcp.tool()
def list_namespaces() -> str:
    """List all configured namespaces."""
    _, _, config = _state()
    return json.dumps({"default": config.namespaces.default, "domains": config.namespaces.domains})


@mcp.tool()
def add_namespace(domain: str, iri_prefix: str) -> str:
    """
    Add a new domain namespace and save it to glossary-config.yaml.

    domain: Short domain name (e.g. "credit")
    iri_prefix: IRI prefix for terms in this domain (e.g. "https://ontology.firm.com/credit/")
    """
    repo_path, _, config = _state()
    config.namespaces.domains[domain] = iri_prefix
    save_config(config, repo_path)
    return json.dumps({"status": "added", "domain": domain, "iri_prefix": iri_prefix})


@mcp.tool()
def list_external_ontologies() -> str:
    """List all registered external ontologies."""
    _, _, config = _state()
    return json.dumps([o.model_dump() for o in config.external_ontologies])


@mcp.tool()
def add_external_ontology(
    id: str,
    label: str,
    base_iri: str,
    source: str,
    format: str = "turtle",
) -> str:
    """
    Register and immediately load an external ontology (e.g. FIBO).

    id: Short identifier (e.g. "fibo")
    label: Human-readable name
    base_iri: Base IRI of the ontology
    source: File path (file://relative/path) or https:// URL
    format: turtle | jsonld | xml | n3
    """
    repo_path, graph, config = _state()
    ext = ExternalOntology(
        id=id, label=label, base_iri=base_iri, source=source,
        format=format, loaded_at_startup=True,  # type: ignore[arg-type]
    )
    config.external_ontologies.append(ext)
    save_config(config, repo_path)

    ext_ctx = graph.cg.get_context(external_graph_iri(id))
    src = source.replace("file://", str(repo_path) + "/") if source.startswith("file://") else source
    try:
        ext_ctx.parse(src, format=format)
        return json.dumps({"status": "loaded", "id": id, "triples": len(ext_ctx)})
    except Exception as e:
        return json.dumps({"status": "registered_load_failed", "id": id, "error": str(e)})
