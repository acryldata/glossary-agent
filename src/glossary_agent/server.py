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
        "You are helping users manage a business glossary through natural conversation. "
        "Users do not know RDF or ontology terminology — translate their intent into tool calls. "
        "When you infer a structural decision (e.g. namespace, relationship type), "
        "narrate it to the user before or after the tool call. "
        "For delete operations, always call with confirmed=false first, present the summary, "
        "and only call again with confirmed=true after the user explicitly confirms. "
        "When a write tool returns status 'needs_branch', present the available branches to the user "
        "and ask which one to work on (or whether to create a new branch). "
        "Then call set_branch(name) with their answer before retrying the original operation. "
        "When the user wants to submit or share their work, call push_branch then open_pr. "
        "Generate the PR title and body from the conversation — summarize what terms were added or changed and why. "
        "When merge_main returns conflicts, walk through each conflicted term one at a time: "
        "call get_conflict to see both versions, present them clearly to the user without showing raw IRIs or Turtle syntax, "
        "ask which version to keep (or if they want to write something new), then call resolve_conflict with their answer. "
        "After all conflicts are resolved call finish_merge, then reload_graph."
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
def merge_main(base: str = "main") -> str:
    """
    Merge the latest changes from main (or another base branch) into the working branch.

    If conflicts exist, returns the list of affected term names.
    Walk through them with get_conflict and resolve_conflict, then call finish_merge.

    base: Branch to merge from (default: main).
    """
    repo_path, _, config = _state()
    if config.event_backend != "git":
        return json.dumps({"status": "skipped", "message": "event_backend is not 'git'."})
    from .gitops import merge_from, conflicted_files
    from .conflicts import describe_conflict
    result = merge_from(repo_path, base)
    if result.get("status") != "conflicts":
        return json.dumps(result)
    # Enrich with term names for the LLM to present
    terms = []
    for rel_path in result["conflicted_files"]:
        info = describe_conflict(repo_path / rel_path)
        terms.append(info.get("term", rel_path))
    result["conflicted_terms"] = terms
    result["message"] = (
        f"Merge from '{base}' has {result['count']} conflict(s): "
        + ", ".join(f"'{t}'" for t in terms)
        + ". Use get_conflict for each term, then resolve_conflict, then finish_merge."
    )
    return json.dumps(result)


@mcp.tool()
def list_conflicts() -> str:
    """
    List all terms with unresolved merge conflicts, with a summary of what's conflicting.

    Use this after merge_main returns conflicts. For full detail on one term, call get_conflict.
    """
    repo_path, _, config = _state()
    if config.event_backend != "git":
        return json.dumps({"status": "skipped", "message": "event_backend is not 'git'."})
    from .gitops import conflicted_files, merge_in_progress
    from .conflicts import describe_conflict
    if not merge_in_progress(repo_path):
        return json.dumps({
            "status": "no_merge",
            "message": "No merge is in progress. Call merge_main first to bring the branch up to date, then list_conflicts if needed.",
        })
    files = conflicted_files(repo_path)
    if not files:
        return json.dumps({"status": "none", "message": "No conflicts — all clear."})
    summaries = []
    for rel in files:
        info = describe_conflict(repo_path / rel)
        fields = [c["field"] for c in info.get("conflicts", [])]
        summaries.append({
            "term": info.get("term", rel),
            "iri": info.get("iri"),
            "conflicting_fields": fields,
        })
    return json.dumps({"status": "conflicts", "count": len(summaries), "terms": summaries})


@mcp.tool()
def get_conflict(iri: str) -> str:
    """
    Show both versions of a conflicted term side by side in plain English.

    Present each conflicting field to the user and ask which version to keep,
    or whether they'd like to write a new value. Then call resolve_conflict.

    iri: Full IRI or term name.
    """
    repo_path, _, config = _state()
    if config.event_backend != "git":
        return json.dumps({"status": "skipped", "message": "event_backend is not 'git'."})
    from .writer import iri_to_path
    from .conflicts import describe_conflict, is_conflicted
    from .gitops import conflicted_files
    # Resolve term name to file path
    rel_files = conflicted_files(repo_path)
    file_path: Path | None = None
    for rel in rel_files:
        info = describe_conflict(repo_path / rel)
        if (info.get("term", "").lower() == iri.lower()
                or info.get("iri", "") == iri
                or rel.lower().endswith(iri.lower() + ".ttl")):
            file_path = repo_path / rel
            break
    if file_path is None:
        return json.dumps({"status": "not_found", "message": f"No conflict found for '{iri}'."})
    return json.dumps(describe_conflict(file_path))


@mcp.tool()
def resolve_conflict(iri: str, choice: str) -> str:
    """
    Resolve the merge conflict for a term.

    iri: Full IRI or term name.
    choice:
      "ours"   — keep your branch's version of the whole term
      "theirs" — take the incoming version (from the merged branch)
      A JSON object for field-by-field resolution, e.g.:
        {"definition": "ours", "notes": "theirs", "owner": "jane@firm.com"}
      Valid field names: definition, name, notes, editorial_note, hidden_label, owner,
        and relationship labels like "broader (is a type of)", "related to", etc.
      Custom text values replace that field entirely — use for a new definition
      that combines or improves on both versions.

    After resolving all conflicts, call finish_merge.
    """
    repo_path, _, config = _state()
    if config.event_backend != "git":
        return json.dumps({"status": "skipped", "message": "event_backend is not 'git'."})
    from .gitops import conflicted_files, stage_file
    from .conflicts import describe_conflict, resolve
    rel_files = conflicted_files(repo_path)
    file_path: Path | None = None
    rel_path: str | None = None
    for rel in rel_files:
        info = describe_conflict(repo_path / rel)
        if (info.get("term", "").lower() == iri.lower()
                or info.get("iri", "") == iri
                or rel.lower().endswith(iri.lower() + ".ttl")):
            file_path = repo_path / rel
            rel_path = rel
            break
    if file_path is None:
        return json.dumps({"status": "not_found", "message": f"No conflict found for '{iri}'."})
    resolved_iri = resolve(file_path, choice, repo_path)
    stage_file(repo_path, rel_path)
    remaining = conflicted_files(repo_path)
    return json.dumps({
        "status": "resolved",
        "term": iri,
        "iri": resolved_iri,
        "remaining_conflicts": len(remaining),
        "message": (
            f"Resolved. {len(remaining)} conflict(s) remaining."
            if remaining else
            "All conflicts resolved — call finish_merge to complete."
        ),
    })


@mcp.tool()
def finish_merge() -> str:
    """
    Complete the merge commit after all conflicts have been resolved.

    Then call reload_graph so the in-memory glossary reflects the merged state.
    """
    repo_path, _, config = _state()
    if config.event_backend != "git":
        return json.dumps({"status": "skipped", "message": "event_backend is not 'git'."})
    from .gitops import finish_merge as _finish
    return json.dumps(_finish(repo_path))


@mcp.tool()
def abort_merge() -> str:
    """Abort the current merge and return the branch to its pre-merge state."""
    repo_path, _, config = _state()
    if config.event_backend != "git":
        return json.dumps({"status": "skipped", "message": "event_backend is not 'git'."})
    from .gitops import abort_merge as _abort
    return json.dumps(_abort(repo_path))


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
