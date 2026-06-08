from __future__ import annotations
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, field_validator


class ExternalOntology(BaseModel):
    id: str
    label: str
    base_iri: str
    format: Literal["turtle", "jsonld", "xml", "n3", "nt"] = "turtle"
    source: str
    loaded_at_startup: bool = True


class NamespaceConfig(BaseModel):
    default: str
    domains: dict[str, str] = {}


class GlossaryConfig(BaseModel):
    namespaces: NamespaceConfig
    iri_strategy: Literal["pascal_case", "snake_case", "kebab_case"] = "pascal_case"
    reasoner_compatible: bool = False
    external_ontologies: list[ExternalOntology] = []
    role: Literal["author", "governor", "admin"] = "admin"
    event_backend: Literal["jsonl", "git"] = "jsonl"

    @field_validator("namespaces", mode="before")
    @classmethod
    def coerce_namespace(cls, v: object) -> object:
        if isinstance(v, dict):
            return NamespaceConfig(**v)
        return v


def load_config(repo_path: Path) -> GlossaryConfig:
    config_file = repo_path / "glossary-config.yaml"
    if not config_file.exists():
        return GlossaryConfig(
            namespaces=NamespaceConfig(default="https://ontology.example.com/")
        )
    with open(config_file, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return GlossaryConfig(**data)


def save_config(config: GlossaryConfig, repo_path: Path) -> None:
    config_file = repo_path / "glossary-config.yaml"
    data = config.model_dump(exclude_none=True)
    with open(config_file, "w", encoding="utf-8") as f:
        yaml.dump(data, f, default_flow_style=False, allow_unicode=True, sort_keys=False)
