from __future__ import annotations

import logging
from pathlib import Path

from .events import (
    BaseEvent,
    TermCreatedEvent,
    TermUpdatedEvent,
    TermDeletedEvent,
    TermRenamedEvent,
    RelationshipAddedEvent,
    RelationshipRemovedEvent,
)

logger = logging.getLogger(__name__)

EVENT_LOG_FILE = "events.jsonl"


def _commit_subject(event: BaseEvent) -> str:
    """Translate a glossary event into a human-readable git commit subject line."""
    match event:
        case TermCreatedEvent():
            return f"Create term: {event.name}"
        case TermUpdatedEvent():
            local = event.iri.rsplit("/", 1)[-1]
            return f"Update {event.field}: {local}"
        case TermDeletedEvent():
            return f"Delete term: {event.name}"
        case TermRenamedEvent():
            return f"Rename term: {event.old_name} → {event.new_name}"
        case RelationshipAddedEvent():
            return f"Relate: {event.source_name} {event.relationship} {event.target_name}"
        case RelationshipRemovedEvent():
            src = event.source_iri.rsplit("/", 1)[-1]
            tgt = event.target_iri.rsplit("/", 1)[-1]
            return f"Remove relationship: {src} {event.relationship} {tgt}"
        case _:
            return f"Glossary update: {event.operation}"


def append_event(
    repo_path: Path,
    event: BaseEvent,
    *,
    files_changed: list[Path] | None = None,
    files_deleted: list[Path] | None = None,
    event_backend: str = "jsonl",
) -> None:
    if event_backend == "git":
        from .gitops import commit_changes
        commit_changes(
            repo_path,
            subject=_commit_subject(event),
            body=event.model_dump_json(indent=2),
            files_changed=files_changed or [],
            files_deleted=files_deleted or [],
        )
    else:
        log_path = repo_path / EVENT_LOG_FILE
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(event.model_dump_json() + "\n")
        logger.debug("event logged: %s %s", event.operation, event.id)
