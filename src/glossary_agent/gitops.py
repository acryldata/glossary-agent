"""Git operations for glossary-agent write tracking.

This module is intentionally domain-agnostic — it knows nothing about glossary
terms, events, or ontology formats. It can be extracted and reused for any
file-based management tool that wants per-operation git commits.
"""
from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)

STATE_FILE = ".glossary-agent-state.json"


def _git(repo_path: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo_path), *args],
        capture_output=True, text=True, check=check,
    )


def is_git_repo(repo_path: Path) -> bool:
    return _git(repo_path, "rev-parse", "--git-dir", check=False).returncode == 0


def dirty_files(repo_path: Path) -> list[str]:
    """Return list of uncommitted/unstaged change lines (porcelain format)."""
    result = _git(repo_path, "status", "--porcelain")
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def head_branch(repo_path: Path) -> str | None:
    """Current branch name, or None if detached HEAD or empty repo."""
    result = _git(repo_path, "rev-parse", "--abbrev-ref", "HEAD", check=False)
    if result.returncode != 0:
        return None
    name = result.stdout.strip()
    return None if name == "HEAD" else name


def list_branches(repo_path: Path) -> list[str]:
    result = _git(repo_path, "branch", "--format=%(refname:short)", check=False)
    return [b.strip() for b in result.stdout.splitlines() if b.strip()]


def get_established_branch(repo_path: Path) -> str | None:
    state_file = repo_path / STATE_FILE
    if not state_file.exists():
        return None
    try:
        return json.loads(state_file.read_text(encoding="utf-8")).get("branch")
    except (json.JSONDecodeError, OSError):
        return None


def _write_state(repo_path: Path, branch: str) -> None:
    (repo_path / STATE_FILE).write_text(json.dumps({"branch": branch}), encoding="utf-8")


def establish_branch(repo_path: Path, name: str) -> dict:
    """Check out or create `name`, write state file. Returns status dict."""
    dirty = dirty_files(repo_path)
    if dirty:
        dirty_list = "\n".join(f"  {f}" for f in dirty)
        return {
            "status": "error",
            "message": (
                "The glossary repo has uncommitted changes. Resolve them before "
                f"establishing a branch.\nDirty files:\n{dirty_list}"
            ),
        }
    branches = list_branches(repo_path)
    if name in branches:
        _git(repo_path, "checkout", name)
        action = "switched"
    else:
        _git(repo_path, "checkout", "-b", name)
        action = "created"
    _write_state(repo_path, name)
    return {"status": action, "branch": name}


def commit_changes(
    repo_path: Path,
    subject: str,
    body: str,
    files_changed: list[Path],
    files_deleted: list[Path],
) -> str:
    """Stage specific files and create a commit. Returns short commit hash.

    Args:
        repo_path: Root of the git repository.
        subject: Single-line commit message subject.
        body: Commit message body (appended after a blank line).
        files_changed: Paths to new or modified files to stage.
        files_deleted: Paths to deleted files to stage (file need not exist on disk).
    """
    branch = get_established_branch(repo_path)
    if not branch:
        raise RuntimeError("No established branch — cannot commit.")

    current = head_branch(repo_path)
    if current != branch:
        raise RuntimeError(
            f"HEAD is on '{current}' but established branch is '{branch}'. "
            "Call set_branch to re-establish."
        )

    # git add handles both new/modified (file exists) and deleted (file absent) paths
    for path in [*files_changed, *files_deleted]:
        rel = str(path.relative_to(repo_path))
        _git(repo_path, "add", rel)

    message = f"{subject}\n\n{body}" if body else subject
    _git(repo_path, "commit", "-m", message)
    return _git(repo_path, "rev-parse", "--short", "HEAD").stdout.strip()


def push_branch(repo_path: Path) -> dict:
    """Push the established branch to origin. Returns branch and remote URL."""
    branch = get_established_branch(repo_path)
    if not branch:
        return {"status": "error", "message": "No established branch to push."}
    result = _git(repo_path, "push", "-u", "origin", branch, check=False)
    if result.returncode != 0:
        return {"status": "error", "message": result.stderr.strip() or result.stdout.strip()}
    remote = _git(repo_path, "remote", "get-url", "origin").stdout.strip()
    base_url = remote.removesuffix(".git")
    return {"status": "pushed", "branch": branch, "url": f"{base_url}/tree/{branch}"}


def merge_in_progress(repo_path: Path) -> bool:
    return (repo_path / ".git" / "MERGE_HEAD").exists()


def merge_from(repo_path: Path, base: str = "main") -> dict:
    """Fetch origin and merge base into the established branch. Returns conflict info if needed."""
    branch = get_established_branch(repo_path)
    if not branch:
        return {"status": "error", "message": "No established branch."}
    _git(repo_path, "fetch", "origin", check=False)
    result = _git(repo_path, "merge", f"origin/{base}", "--no-edit", check=False)
    if result.returncode == 0:
        return {"status": "merged", "branch": branch, "base": base}
    conflicted = conflicted_files(repo_path)
    if conflicted:
        return {
            "status": "conflicts",
            "branch": branch,
            "base": base,
            "conflicted_files": conflicted,
            "count": len(conflicted),
        }
    return {"status": "error", "message": result.stderr.strip()}


def conflicted_files(repo_path: Path) -> list[str]:
    """Return repo-relative paths of files with unresolved conflict markers.
    Only meaningful during an active merge (MERGE_HEAD exists)."""
    result = _git(repo_path, "diff", "--name-only", "--diff-filter=U", check=False)
    return [f.strip() for f in result.stdout.splitlines() if f.strip()]


def abort_merge(repo_path: Path) -> dict:
    _git(repo_path, "merge", "--abort", check=False)
    return {"status": "aborted", "message": "Merge aborted — branch is back to its pre-merge state."}


def stage_file(repo_path: Path, rel_path: str) -> None:
    _git(repo_path, "add", rel_path)


def finish_merge(repo_path: Path) -> dict:
    """Complete the merge commit once all conflicts are resolved."""
    remaining = conflicted_files(repo_path)
    if remaining:
        return {
            "status": "error",
            "message": f"{len(remaining)} conflict(s) still unresolved: {remaining}",
        }
    result = _git(repo_path, "commit", "--no-edit", check=False)
    if result.returncode != 0 and "nothing to commit" in result.stdout + result.stderr:
        return {"status": "merged", "message": "Merge complete (fast-forward — no commit needed). Call reload_graph to sync."}
    if result.returncode != 0:
        return {"status": "error", "message": result.stderr.strip()}
    return {"status": "merged", "message": "Merge complete. Call reload_graph to sync the in-memory graph."}


def find_conflicting_files(repo_path: Path, branch: str, base: str = "origin/main") -> list[str]:
    """Files changed on both branch and base since their common ancestor — these will conflict on merge."""
    _git(repo_path, "fetch", "origin", check=False)
    merge_base = _git(repo_path, "merge-base", branch, base, check=False).stdout.strip()
    if not merge_base:
        return []
    ours = set(_git(repo_path, "diff", "--name-only", merge_base, branch, check=False).stdout.splitlines())
    theirs = set(_git(repo_path, "diff", "--name-only", merge_base, base, check=False).stdout.splitlines())
    return sorted(f for f in ours & theirs if f.endswith(".ttl"))


def get_open_prs(repo_path: Path) -> list[dict]:
    """Return open PRs with number, url, title, and headRefName."""
    import json as _json
    result = subprocess.run(
        ["gh", "pr", "list", "--state", "open", "--json", "number,url,title,headRefName"],
        capture_output=True, text=True, cwd=str(repo_path),
    )
    if result.returncode != 0 or not result.stdout.strip():
        return []
    return _json.loads(result.stdout)


def file_at_ref(repo_path: Path, ref: str, rel_path: str) -> str | None:
    """Return file contents at a git ref, or None if the file doesn't exist there."""
    result = _git(repo_path, "show", f"{ref}:{rel_path}", check=False)
    return result.stdout if result.returncode == 0 else None


def commit_conflict_resolution(repo_path: Path, rel_path: str, term_name: str) -> None:
    """Stage and commit a resolved conflict file as a regular commit."""
    _git(repo_path, "add", rel_path)
    _git(repo_path, "commit", "-m", f"Resolve conflict: {term_name}")


def open_pr(repo_path: Path, title: str, body: str, base: str = "main") -> dict:
    """Create a PR via the gh CLI. Returns PR URL and number."""
    branch = get_established_branch(repo_path)
    if not branch:
        return {"status": "error", "message": "No established branch — cannot open PR."}
    result = subprocess.run(
        ["gh", "pr", "create", "--base", base, "--head", branch, "--title", title, "--body", body],
        capture_output=True, text=True, cwd=str(repo_path),
    )
    if result.returncode != 0:
        return {"status": "error", "message": result.stderr.strip()}
    pr_url = result.stdout.strip()

    # Check for conflicts before leaving the branch
    conflicting = find_conflicting_files(repo_path, branch, f"origin/{base}")

    # Return to base branch and clear the working branch state
    _git(repo_path, "checkout", base, check=False)
    state_file = repo_path / STATE_FILE
    state_file.unlink(missing_ok=True)

    out: dict = {"status": "opened", "url": pr_url, "returned_to": base}
    if conflicting:
        terms = [Path(f).stem for f in conflicting]
        out["conflicts"] = conflicting
        out["conflicting_terms"] = terms
        out["conflict_message"] = (
            f"PR has {len(terms)} conflict(s) with {base}: "
            + ", ".join(f"'{t}'" for t in terms)
            + f". Call set_branch('{branch}') to return to your branch, "
            "then get_conflict for each term to resolve."
        )
    return out
