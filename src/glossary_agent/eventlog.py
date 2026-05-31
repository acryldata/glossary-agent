from __future__ import annotations

import logging
from pathlib import Path

from .events import BaseEvent

logger = logging.getLogger(__name__)

EVENT_LOG_FILE = "events.jsonl"


def append_event(repo_path: Path, event: BaseEvent) -> None:
    """Validate and append one event to events.jsonl."""
    log_path = repo_path / EVENT_LOG_FILE
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(event.model_dump_json() + "\n")
    logger.debug("event logged: %s %s", event.operation, event.id)
