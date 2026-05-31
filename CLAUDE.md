# Conversational Glossary Manager — glossary-agent

**Version:** 0.3  
**Conformance Target:** DataHub RDF Specification v2.0 (December 2024)

---

## Project Purpose

Allows subject matter experts (SMEs) — business analysts with zero RDF literacy — to create and manage a business glossary through natural conversation. The glossary is stored as JSON-LD files on the filesystem, conformant to the DataHub RDF Specification v2.0, ready for direct ingestion into DataHub as GlossaryTerms and GlossaryNodes.

---

## Architecture

### Delivery: MCP Server

The system is an **MCP (Model Context Protocol) server**. It exposes graph operations as tools. The host system's LLM (Claude Code, a Slack bot, DataHub Ask DataHub) handles all conversation, intent classification, and response generation. The server is purely graph operations + file I/O + validation.

**Why MCP, not REST:**  
Every target embedding (Claude Code, Slack, DataHub) already has an LLM. A REST endpoint that calls Claude internally duplicates the LLM layer. With MCP, the host LLM calls tools naturally — no intent classifier, no context token, no duplicate inference cost.

**How each target embeds it:**
- **Claude Code** — native MCP support; point at a local glossary directory, zero adapter needed
- **Slack / Teams** — a Slack bot (Claude + this MCP server); the bot is ~50 lines
- **DataHub Ask DataHub** — connects directly if MCP-compatible; otherwise a thin agent wraps it

### Layers

```
Host LLM (Claude Code / Slack bot / DataHub)
    │  calls tools via MCP protocol
    ▼
MCP Server  (src/glossary_agent/server.py)
    │  calls
    ▼
Core Library  (src/glossary_agent/graph.py, writer.py, validator.py)
    │  reads/writes
    ▼
Filesystem  (JSON-LD files, one per term/category)
```

The core library is independently importable (no MCP dependency). The MCP server is a thin wrapper.

---

## Design Principles

- **Zero RDF vocabulary in the UX.** No "triple," "predicate," "IRI," "SPARQL," or "ontology" surfaces to users. The system translates silently between plain English and RDF.
- **Narrated inference.** When the system infers meaning or makes a structural decision, it says so explicitly. Example: *"I'm treating 'Counterparty Risk' as a subcategory of 'Credit Risk' — it will appear nested under Credit Risk. Is that right?"*
- **File system as the record.** Every confirmed change writes to disk immediately. One file per subject IRI enables clean git diffs and no merge conflicts on unrelated terms.
- **No authentication in Phase 1.** Roles are asserted by the calling platform. CLI trusts the local filesystem.

---

## MCP Tools

The server exposes these tools. The host LLM decides which to call based on user intent.

### Term Operations

| Tool | Parameters | Notes |
|---|---|---|
| `create_term` | `name`, `definition`, `domain?`, `synonyms?`, `notes?`, `owner?` | Creates term, infers IRI, writes JSON-LD |
| `update_term` | `iri`, `field`, `value` | Updates a single field; rewrites file |
| `delete_term` | `iri`, `confirmed` | `confirmed=false` returns a summary for the LLM to present; `confirmed=true` deletes |
| `get_term` | `iri` | Returns term data |
| `relate_terms` | `source_iri`, `target_iri`, `relationship` | `relationship` is a plain-English key (see Relationship Vocabulary); writes both files |
| `remove_relationship` | `source_iri`, `target_iri`, `relationship` | Removes relationship; updates both files |

### Browse & Search

| Tool | Parameters | Notes |
|---|---|---|
| `list_terms` | `domain?` | Lists all terms, optionally filtered by domain |
| `get_term_relationships` | `iri` | Returns all relationships for a term |
| `find_terms` | `query` | Simple label/definition text search |

### Graph & Validation

| Tool | Parameters | Notes |
|---|---|---|
| `validate_graph` | — | Runs Skosify + pyshacl; returns plain-English issues |
| `reload_graph` | — | Force reload from disk |
| `graph_summary` | — | Term count, domain breakdown, validation status |

### Configuration

| Tool | Parameters | Notes |
|---|---|---|
| `list_namespaces` | — | Returns configured namespaces |
| `add_namespace` | `domain`, `iri_prefix` | Adds a namespace entry to glossary-config.yaml |
| `list_external_ontologies` | — | Returns registered external ontologies |
| `add_external_ontology` | `id`, `label`, `base_iri`, `source` | Registers and loads an external ontology |

---

## User Roles & Permissions

Roles are asserted by the calling platform in the tool invocation context. The server checks role before any write.

| Role | Can Do |
|---|---|
| `author` | create, edit, delete terms; relate terms within their domain |
| `governor` | all author actions; cross-ontology alignments; import external taxonomies |
| `admin` | all governor actions; manage namespaces; manage external ontology registry |

When a user attempts an action outside their role, return a plain-English explanation — never expose role names directly.

---

## Ontology Model

### Entity Types

| Plain English | RDF Type | DataHub Entity |
|---|---|---|
| Term | `skos:Concept` | `GlossaryTerm` |
| Category / Domain | `skos:Collection` | `GlossaryNode` |

Users see "term" and "category" only.

### Term Properties

| Plain English | RDF Property | Required |
|---|---|---|
| Name | `skos:prefLabel` | Yes (≥3 chars, unique within namespace) |
| Definition | `skos:definition` | Yes |
| Also known as | `skos:altLabel` | No |
| Abbreviation | `skos:altLabel` + type annotation | No |
| Notes / Examples | `skos:scopeNote` | No |
| Editorial note | `skos:editorialNote` | No (not shown in DataHub) |
| Owner | `dcterms:creator` | No |
| Created | `dcterms:created` | Auto |
| Modified | `dcterms:modified` | Auto (every write) |

### Relationship Vocabulary

#### Within-Glossary (Author scope)

| Plain English | RDF Predicate | Inverse Auto-Created |
|---|---|---|
| "is a type of" / "is a kind of" | `skos:broader` | Yes — `skos:narrower` on target |
| "includes" / "has subtypes" | `skos:narrower` | Yes — `skos:broader` on target |
| "is related to" | `skos:related` | Yes — symmetric |
| "is part of" | `dcterms:isPartOf` | Yes — `dcterms:hasPart` on target |

#### Cross-Ontology Alignment (Governor scope)

| Plain English | RDF Predicate |
|---|---|
| "means exactly the same as" (external) | `skos:exactMatch` |
| "is very similar to" (external) | `skos:closeMatch` |
| "is a narrower version of" (external) | `skos:narrowMatch` |
| "is a broader version of" (external) | `skos:broadMatch` |
| "is loosely related to" (external) | `skos:relatedMatch` |

#### OWL Substitution (Admin config, off by default)

When `reasoner_compatible: true` in config:
- `skos:exactMatch` → `owl:equivalentClass`
- `skos:broader` / `skos:narrower` → `rdfs:subClassOf`

---

## IRI & Namespace Design

### IRI Structure

```
{scheme}://{authority}/{domain-path}/{TermName}
```

Example: `https://ontology.firm.com/credit/risk/CounterpartyRisk`

### Filesystem Mapping

IRI maps directly to a file path rooted at the repo root:

```
IRI:  https://ontology.firm.com/credit/risk/CounterpartyRisk
File: ontology.firm.com/credit/risk/CounterpartyRisk.jsonld
```

The full authority (hostname) is the first directory level.

### DataHub URN Derivation

```
IRI: https://ontology.firm.com/credit/risk/CounterpartyRisk
URN: urn:li:glossaryTerm:ontology.firm.com/credit/risk/CounterpartyRisk

Category URN: urn:li:glossaryNode:ontology.firm.com/credit/risk
```

### IRI Generation

Default strategy: `pascal_case` (e.g., `CounterpartyRisk`). Configurable per namespace: `pascal_case | snake_case | kebab_case`.

When a term is created without a specified namespace, infer from the active domain and narrate the inference to the LLM for it to surface to the user.

---

## File Format

### Term File (JSON-LD)

```jsonld
{
  "@context": {
    "skos": "http://www.w3.org/2004/02/skos/core#",
    "rdfs": "http://www.w3.org/2000/01/rdf-schema#",
    "dcterms": "http://purl.org/dc/terms/",
    "owl": "http://www.w3.org/2002/07/owl#",
    "xsd": "http://www.w3.org/2001/XMLSchema#"
  },
  "@id": "https://ontology.firm.com/credit/risk/CounterpartyRisk",
  "@type": "skos:Concept",
  "skos:prefLabel": { "@language": "en", "@value": "Counterparty Risk" },
  "skos:definition": {
    "@language": "en",
    "@value": "The risk that a counterparty defaults before fulfilling its contractual obligations."
  },
  "skos:altLabel": [
    { "@language": "en", "@value": "Counterparty Default Risk" }
  ],
  "skos:broader": { "@id": "https://ontology.firm.com/credit/CreditRisk" },
  "skos:inScheme": { "@id": "https://ontology.firm.com/credit/" },
  "dcterms:created": { "@type": "xsd:dateTime", "@value": "2025-06-01T10:00:00Z" },
  "dcterms:modified": { "@type": "xsd:dateTime", "@value": "2025-06-01T10:00:00Z" },
  "dcterms:creator": "jane.smith@firm.com"
}
```

### Category File (GlossaryNode)

```jsonld
{
  "@context": { "...": "..." },
  "@id": "https://ontology.firm.com/credit/risk",
  "@type": "skos:Collection",
  "skos:prefLabel": { "@language": "en", "@value": "Credit Risk Terms" },
  "skos:member": [
    { "@id": "https://ontology.firm.com/credit/risk/CounterpartyRisk" },
    { "@id": "https://ontology.firm.com/credit/risk/SettlementRisk" }
  ]
}
```

### Directory Structure

```
repo-root/
├── glossary-config.yaml
├── ontology.firm.com/
│   ├── credit/
│   │   ├── credit.jsonld          # "Credit" GlossaryNode
│   │   ├── CreditRisk.jsonld
│   │   └── risk/
│   │       ├── risk.jsonld        # "Credit Risk" GlossaryNode
│   │       ├── CounterpartyRisk.jsonld
│   │       └── SettlementRisk.jsonld
│   └── market/
│       ├── market.jsonld
│       └── MarketRisk.jsonld
└── ontologies/                    # External ontologies (not committed unless local)
    ├── fibo.ttl
    └── firmwide/
```

### Write Protocol

1. Mutate in-memory graph.
2. Identify all affected IRIs.
3. For each affected IRI, serialize its subgraph to JSON-LD.
4. Write atomically: write to `.tmp`, then rename.
5. When a relationship is created, write **both** files (to maintain inverse predicates).

---

## In-Memory Graph

- **Runtime:** Single `RDFLib ConjunctiveGraph` loaded eagerly at startup from all `.jsonld` files in the configured repo.
- **Named graphs:**
  - `urn:graph:local` — all local glossary terms and categories
  - `urn:graph:external:{id}` — each registered external ontology
- **External ontologies** registered with `loaded_at_startup: true` load into named graphs at startup.
- **Large graph warning:** Log startup time; warn if graph exceeds 10,000 triples (configurable).
- **External edits:** If files change on disk between tool calls, reload before processing and surface a message to the LLM: *"The glossary was updated since the last operation — reloaded the latest version."*

---

## Validation Pipeline

Every confirmed write triggers two-stage validation before the tool returns:

**Stage 1 — Skosify (SKOS integrity)**
- `skos:broader`/`skos:narrower` symmetry
- Circular hierarchy detection
- Missing `skos:prefLabel`
- Concepts not attached to any scheme (`skos:inScheme`)
- Auto-corrects minor issues (e.g., missing inverse); reports others

**Stage 2 — pyshacl (SHACL constraints)**
- Validates against DataHub RDF Specification v2.0 SHACL shapes
- Phase 1: warn-only, not blocking

Validation results are returned as plain English in the tool response — never as raw Skosify/pyshacl output. The LLM surfaces them naturally in conversation.

---

## Project Configuration

`glossary-config.yaml` at the repo root:

```yaml
namespaces:
  default: "https://ontology.firm.com/"
  domains:
    credit: "https://ontology.firm.com/credit/"
    market: "https://ontology.firm.com/market/"
    operations: "https://ontology.firm.com/operations/"

iri_strategy: pascal_case   # pascal_case | snake_case | kebab_case
reasoner_compatible: false  # skos:exactMatch (false) or owl:equivalentClass (true)

external_ontologies:
  - id: fibo
    label: "FIBO Financial Industry Business Ontology"
    base_iri: "https://spec.edmcouncil.org/fibo/"
    format: turtle
    source: "file://ontologies/fibo.ttl"
    loaded_at_startup: true
```

---

## Technology Stack

| Component | Technology |
|---|---|
| Language | Python 3.11+ |
| MCP framework | `fastmcp` (Python) |
| RDF library | RDFLib 7.x |
| SKOS validation | Skosify |
| SHACL validation | pyshacl |
| OWL reasoning | owlrl (optional, off by default) |
| Config | Pydantic + YAML |
| CLI (standalone) | Click or Typer |

The MCP server does **not** call the Claude API. The host LLM handles all conversation. The server only exposes tools.

---

## Build Phases

### Phase 1 — Core + MCP Server (current)

1. **Core library** (`src/glossary_agent/`)
   - `config.py` — load/validate `glossary-config.yaml`
   - `graph.py` — RDFLib graph management (load, query, mutate)
   - `writer.py` — JSON-LD serialization, atomic file writes, IRI-to-path mapping
   - `validator.py` — Skosify + pyshacl pipeline, plain-English output
   - `operations.py` — term CRUD, relationship management, browse/search

2. **MCP server** (`src/glossary_agent/server.py`)
   - Thin wrapper: maps MCP tool calls to `operations.py`
   - Handles role assertions from tool call context

3. **CLI** (`src/glossary_agent/cli.py`)
   - `glossary-agent --repo ./my-glossary` — starts MCP server pointing at a local directory
   - Used for development and standalone deployments

### Phase 2 (future)

- Git branching, PRs, review workflows
- Multi-user concurrency control
- Approval workflows
- Slack adapter (Claude bot + MCP server)
- DataHub Ask DataHub adapter
- Git pre-commit hook for Skosify validation
- Canonical JSON-LD serialization (deterministic key ordering for clean diffs)

---

## Phase 2 Design Hooks (built into Phase 1)

These Phase 1 decisions avoid Phase 2 refactoring:

- **One file per subject IRI** — clean git diffs; no merge conflicts on unrelated terms
- **Atomic writes** — each write is a single file operation
- **`dcterms:modified` on every write** — file-level timestamps as fallback to git history
- **No in-process locking** — concurrency will be handled by git branch workflows
- **Operations log in tool responses** — designed to feed a Phase 2 commit message generator
- **Canonical serialization mindset** — sort keys consistently in JSON-LD output

---

## Open Decisions

| # | Decision | Options | Notes |
|---|---|---|---|
| 1 | Graph loading for large repos | Eager (current) vs. lazy/RAG-style | Relevant when graph exceeds ~500 terms |
| 2 | Context token encryption | N/A (host LLM owns context) | Not needed in MCP architecture |
| 3 | External ontology update policy | Manual reload vs. scheduled refresh | For FIBO and versioned external ontologies |
| 4 | `skos:altLabel` typed synonyms | Custom annotation vs. `dcterms:type` qualifier | Neither is standard SKOS; define extension pattern |
| 5 | GlossaryNode auto-creation | Auto-create category nodes when new namespace path used, or require explicit creation | Auto-create is friendlier; explicit is more controlled |
| 6 | SHACL strictness | Warn-only (Phase 1) vs. block-on-error | Recommend warn-only for Phase 1 |
| 7 | Role assertion mechanism | Tool call metadata vs. config file vs. env var | Phase 1: config file or env var for CLI |

---

## Standard JSON-LD Context

```jsonld
{
  "@context": {
    "skos": "http://www.w3.org/2004/02/skos/core#",
    "rdfs": "http://www.w3.org/2000/01/rdf-schema#",
    "owl": "http://www.w3.org/2002/07/owl#",
    "dcterms": "http://purl.org/dc/terms/",
    "xsd": "http://www.w3.org/2001/XMLSchema#",
    "sh": "http://www.w3.org/ns/shacl#",
    "prefLabel": "skos:prefLabel",
    "definition": "skos:definition",
    "altLabel": "skos:altLabel",
    "scopeNote": "skos:scopeNote",
    "broader": { "@id": "skos:broader", "@type": "@id" },
    "narrower": { "@id": "skos:narrower", "@type": "@id" },
    "related": { "@id": "skos:related", "@type": "@id" },
    "exactMatch": { "@id": "skos:exactMatch", "@type": "@id" },
    "closeMatch": { "@id": "skos:closeMatch", "@type": "@id" },
    "narrowMatch": { "@id": "skos:narrowMatch", "@type": "@id" },
    "broadMatch": { "@id": "skos:broadMatch", "@type": "@id" },
    "relatedMatch": { "@id": "skos:relatedMatch", "@type": "@id" },
    "isPartOf": { "@id": "dcterms:isPartOf", "@type": "@id" },
    "hasPart": { "@id": "dcterms:hasPart", "@type": "@id" },
    "created": { "@id": "dcterms:created", "@type": "xsd:dateTime" },
    "modified": { "@id": "dcterms:modified", "@type": "xsd:dateTime" },
    "creator": "dcterms:creator",
    "inScheme": { "@id": "skos:inScheme", "@type": "@id" },
    "member": { "@id": "skos:member", "@type": "@id" }
  }
}
```

---

## Plain-English to RDF Reference

| User phrase | RDF output |
|---|---|
| "a type of" | `skos:broader` |
| "includes" | `skos:narrower` |
| "related to" | `skos:related` |
| "part of" | `dcterms:isPartOf` |
| "also called" | `skos:altLabel` |
| "abbreviated as" | `skos:altLabel` + type annotation |
| "notes" | `skos:scopeNote` |
| "exactly the same as [external]" | `skos:exactMatch` |
| "similar to [external]" | `skos:closeMatch` |
| "narrower than [external]" | `skos:narrowMatch` |
| "broader than [external]" | `skos:broadMatch` |
