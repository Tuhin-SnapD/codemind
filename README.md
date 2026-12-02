# CodeMind

**Codebase intelligence and evidence-backed engineering investigation.**

CodeMind is a planned developer infrastructure platform for understanding software repositories: their symbols, dependencies, execution paths, tests, and architecture. Its goal is to help engineers investigate questions and changes with answers grounded in a specific repository commit and verifiable source locations.

> **Project status:** Architecture and delivery plan. The initial repository currently contains design documentation; the application, deployment stack, and capabilities described below have not yet been implemented. There is no runnable service or supported quick start yet. This README describes the target product and distinguishes it from the current state.

## Why CodeMind

Large repositories are difficult to reason about using keyword search alone. CodeMind is designed to combine syntax-aware code understanding, symbol lookup, lexical and semantic search, dependency graph traversal, and evidence validation. An investigation should show what the repository supports, which commit was examined, where the evidence comes from, and where the system is uncertain.

The system is intended to support:

- Repository Q&A and architecture exploration.
- Symbol, caller, callee, import, route, and configuration discovery.
- Change impact analysis and related test recommendations.
- Bug investigation that distinguishes verified facts from hypotheses.
- Reviewable code change proposals with supporting evidence.
- Optional, isolated execution of selected tests for a proposed patch.
- Reproducible retrieval evaluations and operational observability.

These are **target capabilities**, not claims about the current repository.

## Design principles

1. **Evidence before conclusions.** Significant source claims should cite a repository, commit, file, symbol, and exact line range. Invalid or missing citations should lead to another retrieval attempt or an explicit limitation.
2. **Make uncertainty visible.** Parser-confirmed, resolver-confirmed, heuristic, and unresolved relationships have different meanings. Inferences and hypotheses are labeled instead of being presented as facts.
3. **Treat indexes as derived data.** PostgreSQL is the canonical metadata and job store. Search and graph indexes are versioned, reconciled, and rebuildable.
4. **Bind answers to immutable revisions.** A branch resolves to a commit; investigations and citations record that commit and its index version.
5. **Keep repository access scoped.** Authorization is checked before retrieval and again before returning evidence. Repository content is untrusted input, not agent instruction.
6. **Keep automation bounded.** Investigation tools have explicit limits. Proposed patches are reviewable artifacts; execution is isolated and opt-in.
7. **Measure before making performance claims.** Retrieval comparisons use fixed datasets and record raw outcomes, configuration, versions, and latency.

## Proposed architecture

The planned deployment is a modular Python application with separate API and worker process roles, a React frontend, and stateful infrastructure services. Application capabilities remain modular without introducing networked microservices for every component.

```mermaid
flowchart LR
  UI[React and TypeScript] --> API[FastAPI application]
  API --> PG[(PostgreSQL)]
  API --> REDIS[(Redis queue and cache)]
  REDIS --> WORKER[Ingestion worker]
  WORKER --> GIT[Isolated Git workspace]
  WORKER --> PARSER[Tree-sitter and symbol extraction]
  PARSER --> PG
  PARSER --> Q[(Qdrant vectors)]
  PARSER --> OS[(OpenSearch lexical index)]
  PARSER --> N[(Neo4j knowledge graph)]
  API --> RET[Hybrid retrieval and evidence validation]
  RET --> Q
  RET --> OS
  RET --> N
  RET --> LLM[Ollama or hosted model adapter]
  API --> RUNNER[Isolated patch and test runner]
  API --> OTEL[OpenTelemetry]
  OTEL --> MON[Prometheus and Grafana]
```

### Planned technology choices

| Area | Proposed technology | Role |
|---|---|---|
| API and domain | Python 3.12+, FastAPI, Pydantic, SQLAlchemy | Typed contracts, HTTP API, persistence |
| Parsing | Tree-sitter and language-specific adapters | Syntax trees, declarations, imports, call sites, and source provenance |
| Git | GitPython | Commit-aware repository access and change detection |
| Canonical store | PostgreSQL | Repository metadata, permissions, jobs, symbols, evidence, audit, and index state |
| Dense retrieval | Qdrant | Embedding-based candidate retrieval |
| Lexical retrieval | OpenSearch | BM25 and identifier-oriented search |
| Knowledge graph | Neo4j | Versioned symbol and dependency relationships |
| Embeddings and models | BGE or E5; Ollama initially; provider abstraction | Vectorization and evidence-grounded response generation |
| Investigation orchestration | LangGraph | Bounded, explicit investigation state machine |
| Queue and cache | Redis | Background job coordination and short-lived caching |
| Frontend | React, TypeScript, Tailwind CSS | Repository, graph, chat, citation, and review experiences |
| Observability | OpenTelemetry, Prometheus, Grafana | Traces, metrics, and dashboards |
| Local deployment | Docker Compose | Reproducible development services |

Model identifiers and supported features will be verified against the selected runtime before implementation. The application will not depend on a model being able to call tools safely; tool execution and result validation belong to the application.

## Code understanding and retrieval

The initial language targets are Python, JavaScript, TypeScript, Go, and Java. Tree-sitter provides syntax-aware parsing and recovery for incomplete files. Language adapters add symbol extraction and resolution appropriate to each language. Static parsing alone cannot reliably resolve all dynamic dispatch, reflection, generated code, or build-specific behavior; such relationships must retain provenance and uncertainty labels.

The planned retrieval pipeline combines:

1. Dense semantic search over symbol-aware source chunks.
2. BM25 lexical search and identifier matching.
3. Exact symbol and path lookup.
4. Bounded graph traversal over imports, calls, inheritance, routes, and tests.
5. Reciprocal Rank Fusion over ranked candidate lists.
6. Optional cross-encoder reranking of a capped candidate set.
7. Context construction and citation validation against the indexed commit.

The ingestion design records an immutable index version per commit and configuration. Changed files are identified from Git history; affected symbols and relationships are refreshed through idempotent, retryable index operations. When safe incremental reuse cannot be established, the system falls back to a full build. A new version is visible to readers only after the required indexes are reconciled.

## Investigation workflow

The intended LangGraph workflow classifies the question, resolves an authorized repository and commit, plans retrieval, searches relevant indexes, traverses the graph when useful, evaluates evidence, and validates citations before producing a response. The model can request registered tools, but trusted application services execute them and return typed evidence.

Planned tool operations include code search, symbol definition lookup, file inspection, caller/callee discovery, dependency tracing, route inspection, related test discovery, configuration search, Git history inspection, and graph retrieval. Tool calls, iteration count, time, result size, and repository scope are bounded.

Responses are intended to separate:

- **Verified facts:** directly supported by validated source evidence.
- **Inferences:** reasoned conclusions supported by evidence but not stated directly in code.
- **Hypotheses:** plausible explanations that require additional verification.

When evidence is insufficient, CodeMind should say what remains unknown rather than inventing repository behavior or citations.

## Security and safe execution

Repository files, documentation, comments, manifests, and test output are untrusted data. They must not override system policy or authorize tools. Retrieval must enforce organization and repository permissions across every index and cache. Git access is limited to supported sources and configured local roots.

Patch proposals do not modify the original repository. If patch execution is enabled, it is designed to run in a disposable, non-root sandbox with resource limits, no production credentials, network disabled by default, bounded output capture, and cleanup after completion. Generated commands are never executed directly on the host. Applying a change to a repository is a separate reviewable action.

## Repository status and roadmap

| Capability | Status |
|---|---|
| Architecture and phased delivery plan | Documented |
| Application source and API | Not implemented |
| Repository ingestion and symbol extraction | Not implemented |
| PostgreSQL, Qdrant, OpenSearch, and Neo4j integration | Not implemented |
| Hybrid retrieval and evidence validation | Not implemented |
| Investigation agent and frontend | Not implemented |
| Sandboxed patch execution | Not implemented |
| Benchmarks, dashboards, and deployment | Not implemented |

Delivery is planned in reviewable phases:

1. **Foundation:** project contracts, configuration, migrations, local service health, and security conventions.
2. **Vertical slice:** repository registration, pinned-commit ingestion, Python parsing, symbol lookup, and exact citations.
3. **Language coverage and incremental indexing:** JavaScript, TypeScript, Go, Java, dependency resolution, and reconciliation.
4. **Hybrid retrieval:** dense, lexical, symbol retrieval, fusion, citation validation, and reproducible baselines.
5. **Knowledge graph:** provenance-bearing relationships, bounded traversal, and graph exploration.
6. **Engineering investigations:** bounded agent workflows for Q&A, architecture, impact, bugs, and tests.
7. **Patch workflow:** evidence-linked proposals and isolated test execution.
8. **Hardening and release:** multi-tenant security, observability, evaluation reports, operational docs, and demonstration.

Each phase should include implementation, tests, documentation, and a working demonstration. Performance and quality thresholds should be set from measured baselines rather than invented before evaluation.

## Getting started

There is no application quick start yet because the runtime and deployment stack have not been implemented. The current initial commit is intended to establish the project repository and its product direction. Do not treat the planned architecture or roadmap as evidence that a feature is available.

When a runnable development profile is delivered, this section will document the supported Python and Node versions, required services, environment configuration, startup commands, migrations, sample repository, and verification steps.

## Evaluation

The planned benchmark will use versioned repository snapshots and reviewed ground truth for repository architecture, symbol lookup, direct and multi-hop dependencies, bug investigation, change impact, and test recommendations. It will compare dense-only, BM25-only, symbol-only, hybrid, hybrid-plus-graph, and reranked retrieval.

Retrieval reporting will include Recall@K, Precision@K, MRR, and nDCG@K. Answer reporting will include correctness, faithfulness, citation accuracy, evidence coverage, and abstention accuracy. Performance reporting will include ingestion throughput, stage latencies, end-to-end p50/p95/p99, resource use, and token counts. Runs will record commits, dataset and configuration versions, model versions, hardware, and per-case outcomes. No benchmark scores or improvements are claimed until those experiments are run.

## Documentation

The detailed architecture and delivery plan is being reviewed before implementation. This README is the published overview; runnable setup, API reference, operations guidance, and detailed design documents will be added as their corresponding project phases are delivered.

## Contributing

The implementation workflow and contribution checks will be documented when the project foundation is in place. Proposed changes should preserve the project principles above: explicit provenance, commit-scoped evidence, tenant isolation, bounded automation, and measurable claims. Do not add credentials, private repository content, or benchmark data without permission.

## License

No license has been added yet. Until a license is published, all rights are reserved; do not assume the code is available for reuse.
