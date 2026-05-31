"""
Typed Pydantic models for every glossary-agent write operation.

Each event captures full replay fidelity — enough data to reconstruct the
operation on a target system without additional context. This is intentionally
richer than the dict each operation returns to the LLM (which omits fields
that are redundant for a conversational response).

The `operation` field is a Literal on each subclass and acts as the
discriminator for deserialization via `AnyEvent`.

IDs are deterministic (SHA-256 of operation + primary IRI + ISO timestamp),
making it safe to replay events against an already-up-to-date target.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Annotated, Literal, Union

from pydantic import BaseModel, Field


class BaseEvent(BaseModel):
    model_config = {"frozen": True}

    id: str = Field(default="")
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    operation: str

    def model_post_init(self, __context: object) -> None:
        if not self.id:
            iri = (
                getattr(self, "iri", None)
                or getattr(self, "old_iri", None)
                or getattr(self, "source_iri", "")
            )
            digest = hashlib.sha256(
                f"{self.operation}:{iri}:{self.timestamp.isoformat()}".encode()
            ).hexdigest()[:16]
            object.__setattr__(self, "id", digest)


class TermCreatedEvent(BaseEvent):
    operation: Literal["create_term"] = "create_term"
    iri: str
    name: str
    definition: str
    namespace: str
    domain: str
    file: str
    synonyms: list[str] = Field(default_factory=list)
    notes: str | None = None
    owner: str | None = None


class TermUpdatedEvent(BaseEvent):
    operation: Literal["update_term"] = "update_term"
    iri: str
    field: str
    old_value: str | None
    new_value: str


class TermDeletedEvent(BaseEvent):
    operation: Literal["delete_term"] = "delete_term"
    iri: str
    name: str
    files_updated: list[str]


class TermRenamedEvent(BaseEvent):
    operation: Literal["rename_term"] = "rename_term"
    old_iri: str
    new_iri: str
    old_name: str
    new_name: str
    files_updated: list[str]


class RelationshipAddedEvent(BaseEvent):
    operation: Literal["relate_terms"] = "relate_terms"
    source_iri: str
    source_name: str
    target_iri: str
    target_name: str
    relationship: str
    predicate: str
    inverse_predicate: str | None = None


class RelationshipRemovedEvent(BaseEvent):
    operation: Literal["remove_relationship"] = "remove_relationship"
    source_iri: str
    target_iri: str
    relationship: str
    files_updated: list[str]


AnyEvent = Annotated[
    Union[
        TermCreatedEvent,
        TermUpdatedEvent,
        TermDeletedEvent,
        TermRenamedEvent,
        RelationshipAddedEvent,
        RelationshipRemovedEvent,
    ],
    Field(discriminator="operation"),
]
