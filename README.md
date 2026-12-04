# CodeMind

**Codebase intelligence and evidence-backed engineering investigation.**

CodeMind is a planned developer infrastructure platform for understanding software repositories: their symbols, dependencies, execution paths, tests, and architecture. Its goal is to help engineers investigate questions and changes with answers grounded in a specific repository commit and verifiable source locations.

> **Project status:** Active vertical slice + Code Intelligence Workbench. Foundation, multi-language Tree-sitter indexing (`Python`, `JavaScript`, `TypeScript`, `TSX`, `Go`, `Java`), snapshot-wide cross-file import/call resolution, hybrid lexical/symbol/dense/graph retrieval, deterministic commit-pinned investigations, and a full-width 5-tab workbench UI (`Ask & Search`, `Graph Explorer`, `Route Traces`, `Time Machine`, `Codebase X-Ray`, plus a Full-File Citation Drawer) are implemented. Model-generated Q&A, sandboxed patch execution, and benchmark suites remain planned.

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

Model-generated repository Q&A, architecture analysis, bug investigation, test recommendations, patch proposals, and isolated test execution remain planned capabilities. The current investigation slice provides deterministic retrieval findings and limited direct-caller impact evidence.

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
| FastAPI health and repository/ingestion/symbol/file endpoints | Implemented |
| Local Git and public GitHub ingestion + repository deletion | Implemented |
| Tree-sitter symbols and syntactic relationships for Python, JavaScript, TypeScript, Go, and Java | Implemented (initial adapters; language-specific coverage varies) |
| Cross-file `IMPORTS` and `CALLS` resolution (`cross_file_import` for Python/JS/TS; `same_package_unique` for Go) | Implemented (snapshot-wide pass with honest confidence labels) |
| Incremental indexing of directly indexed parent commits | Implemented; unchanged file snapshots are reused and changed/deleted counts are reported |
| Citation-ready file and symbol source spans + full-file viewer by ID or path/commit | Implemented |
| PostgreSQL integration | Implemented for canonical repository and index records |
| OpenSearch BM25 indexing and retrieval | Implemented as an optional, commit-filtered channel |
| Qdrant dense retrieval with Ollama embeddings | Implemented as an optional channel; requires a reachable embedding model |
| Neo4j graph storage and traversal | Implemented for bounded, commit-scoped resolved/unresolved relationship traversal, with PostgreSQL/SQLite fallback |
| Lexical source and symbol retrieval with reciprocal-rank fusion | Implemented as a database-backed retrieval slice with optional OpenSearch and Qdrant fusion |
| Citation provenance in retrieval results | Implemented using indexed file, symbol, commit, and line records |
| Full-width Code Intelligence Workbench UI (`Ask & Search`, `Graph Explorer`, `Route Traces`, `Time Machine`, `Codebase X-Ray`, Full-File Drawer) | Implemented at `/` |
| Interactive SVG Graph & Blast-Radius Explorer (pan/zoom/drag, hop layout, unresolved ghost nodes, evidence inspector) | Implemented |
| Route-to-Test tracing (`Route → Handler → Downstream Callees → Matched Tests`) | Implemented |
| Commit Time Machine (commit-to-commit file, symbol, caller-footprint, and call-edge diff) | Implemented |
| Codebase X-Ray (Language DNA, fan-in hubs, fan-out hotspots, orphan radar, unresolved call density) | Implemented |
| Bounded deterministic definition, caller, impact, and source investigations | Implemented |
| Model-generated repository Q&A and broader investigation agent | Not implemented |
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

### Local development

Requirements: Python 3.12 or newer and Git. The initial vertical slice uses SQLite by default; Docker Compose provides PostgreSQL for integration and deployment development.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
$env:CODEMIND_DATABASE_URL = "sqlite:///./.codemind-data/codemind.db"
python -m alembic upgrade head
uvicorn codemind.main:app --reload
```

The app is available at `http://127.0.0.1:8000`; the CodeMind UI is at `/` and interactive API documentation is at `/docs`. Check readiness with `GET /api/v1/health/ready`.

### Ingest a repository

Register a public GitHub repository:

```powershell
$repository = Invoke-RestMethod -Method Post `
  -Uri http://127.0.0.1:8000/api/v1/repositories `
  -ContentType 'application/json' `
  -Body '{"name":"sample","source_type":"github","source":"https://github.com/OWNER/REPOSITORY"}'

$job = Invoke-RestMethod -Method Post `
  -Uri "http://127.0.0.1:8000/api/v1/repositories/$($repository.id)/ingestions" `
  -ContentType 'application/json' `
  -Body '{"ref":"main"}'
```

Ingest a local repository by allowing its parent directory before starting the API:

```powershell
$env:CODEMIND_ALLOWED_LOCAL_ROOTS = '["C:\\Users\\you\\src"]'
```

Then register it with `source_type` set to `local` and `source` set to the absolute repository root. Only Git repository roots within configured allowed roots are accepted. Ingestion supports Python, JavaScript, TypeScript, Go, and Java source files and enforces file-count and byte-size limits. If the directly indexed parent commit is available, unchanged supported files and their extracted records are reused; the other files are parsed again.

Poll `GET /api/v1/ingestions/{ingestion_id}` until the job is `succeeded` or `failed`. Its result includes total indexed files/symbols and the reused, changed, and deleted file counts. Search symbols at `GET /api/v1/repositories/{repository_id}/symbols?q=PaymentService`. Each result includes its commit, path, exact line range, and source excerpt. The ingestion job endpoint currently uses FastAPI in-process background work; queued work is not durable across API process restarts. Use this initial profile for development, not as a production deployment.

### Code Intelligence Workbench UI

The web workbench at `/` provides a full-width, single-page workspace organized around a sticky top command bar and five explorer tabs:

- **Top Command Bar & Repository Management**: Switch between indexed repositories (with duplicate-name disambiguation), view a live pulse pill (`commit · files · symbols · resolved calls · languages`), register and index a GitHub or allowed local repository via **+ Add repository**, run **Rebuild indexes** (which re-runs cross-file relationship resolution and backfills OpenSearch, Qdrant, and Neo4j for saved commits), or remove a repository via the two-step **Remove** control (`DELETE /api/v1/repositories/{id}`).
- **Ask & Search** (`#tabExplore`):
  - Selecting an indexed repository immediately loads a two-column **Bento Overview** of **Top Architectural Hubs** (with one-click `Callers` and `Graph` actions) and **API Entrypoint Routes** (or **Complexity Hotspots** when no routes exist, with one-click `File` and `Graph` actions).
  - **Ask CodeMind** (`POST /api/v1/repositories/{id}/investigations`) runs a bounded, deterministic investigation (`definition`, `callers`, `impact`, or `search`) over the latest successful commit, returning cited source spans and explicit scope/limitations without relying on an LLM.
  - **Search code** (`GET /api/v1/repositories/{id}/search?q=...`) fuses database-backed lexical and symbol rankings with optional OpenSearch BM25 and Qdrant dense channels via reciprocal-rank fusion. Symbol cards include **Show callers**, **Explore relationships**, and **View full file**.
- **Graph Explorer** (`#tabGraph`):
  - Launches an interactive SVG node-link canvas backed by `GET /api/v1/repositories/{id}/symbols/{symbol_id}/graph` (capped at 3 hops, 100 nodes, and 2,000 edges; Neo4j when configured with SQL database fallback).
  - Supports **Blast Radius** mode (coloring upstream callers by hop distance `+1`, `+2+` and downstream callees around the selected focus node) vs. **By Kind** mode, depth selection (`1–3` hops), edge filtering (`All`, `CALLS`, `IMPORTS`), an **Unresolved** toggle to preview external/unresolved parser references as dashed ghost nodes, pan/zoom/fit/node dragging, double-click re-centering, fullscreen mode, and a side inspector for node source and edge evidence.
- **Route Traces** (`#showTraces`):
  - Calls `GET /api/v1/repositories/{id}/traces` to discover HTTP route decorators (`@app.get`, `@router.post`, Express/Fastify `app.get`, etc.), trace up to two hops of downstream callees across files, and match tests via call-graph reachability or route-string references. Every handler, callee, and test chip jumps straight into the **Graph Explorer**.
- **Time Machine** (`#showDiff`):
  - Lists indexed commits (`GET /api/v1/repositories/{id}/ingestions`), lets you index any additional commit or branch inline, and diffs any two commits (`GET /api/v1/repositories/{id}/diff?base=...&target=...`) to show file changes, added/removed/modified symbols, caller-footprint deltas (`base_callers → target_callers`), and added/removed resolved call edges.
- **Codebase X-Ray** (`#showXray`):
  - Calls `GET /api/v1/repositories/{id}/xray` with an interactive commit selector to display a **Language DNA** breakdown bar, **Architectural Hubs** (highest fan-in), **Complexity & Fan-Out Hotspots**, **Orphan Radar** (functions/methods with zero indexed callers, excluding tests, routes, and dunder methods), and **Unresolved Call Density by File**.
- **Full-File Citation Drawer**:
  - Clicking **View full file** / **File** on any search result, investigation citation, route handler, X-Ray file, or graph node opens a slide-over source viewer backed by `GET /api/v1/repositories/{id}/file?path=...&commit=...` with line numbers, highlighted target spans, and **Jump to highlight**.

### Cross-file resolution and Neo4j projection

During ingestion (and **Rebuild indexes**), `resolve_cross_file_relationships` performs a deterministic snapshot-wide pass after per-file Tree-sitter parsing:

- Links Python `import` / `from ... import ...` and relative JS/TS `import` statements to target modules and symbols in the same commit (`cross_file_import`), and links unresolved `CALLS` edges through each file's imported symbol/module aliases (plus same-directory Go package calls as `same_package_unique`, and `self.` / `this.` class method calls as `same_file_unique`).
- Unresolved calls and imports remain honestly labeled (`unresolved` / `parser_confirmed`) rather than guessed.
- When Neo4j is configured, ingestion writes one `CodeSnapshot` per successful commit, `CodeSymbol` nodes with source locations, resolved `CODE_RELATIONSHIP` edges with confidence/evidence, and `UnresolvedCodeReference` nodes for unresolved edges. The `/graph` endpoint reads bounded neighbors from Neo4j and falls back to PostgreSQL/SQLite if Neo4j is unavailable.

### Docker Compose

```powershell
$env:POSTGRES_PORT = "15432" # Optional: use another free host port.
$env:CODEMIND_PORT = "18000" # Optional: use another free host port.
docker compose up --build
```

Compose starts the API, PostgreSQL, OpenSearch, Qdrant, and Neo4j, binds host ports to localhost, and mounts `./repositories` read-only into the API container. The default database passwords are for local development only. Set `POSTGRES_PASSWORD` and `NEO4J_PASSWORD` before using a shared environment. GitHub URL ingestion works without a repository mount; local ingestion is restricted to the mounted directory.

The lexical OpenSearch channel works without a model. To enable dense vectors, run Ollama on the host, pull the `embeddinggemma` model (`ollama pull embeddinggemma`), and set `CODEMIND_OLLAMA_URL=http://host.docker.internal:11434` in the Compose `.env` file. Then restart the API and use **Rebuild search indexes** for existing repositories. The app reports `waiting_for_ollama` until it can embed source and query text.

Neo4j receives one `CodeSnapshot` per successful ingestion, `CodeSymbol` nodes with source locations, resolved `CODE_RELATIONSHIP` edges with confidence/evidence, and `UnresolvedCodeReference` nodes for unresolved edges. Ingestion writes this projection automatically; **Rebuild indexes** also re-runs cross-file resolution and rebuilds graph snapshots for existing commits. The graph endpoint reads bounded neighbors from Neo4j and looks up exact source excerpts in PostgreSQL; it falls back to PostgreSQL/SQLite traversal if Neo4j is unavailable.

Set `CODEMIND_PORT`, `POSTGRES_PORT`, `OPENSEARCH_PORT`, `QDRANT_PORT`, and `NEO4J_PORT` to change host ports if the defaults are already occupied. The sample Compose stack is a development profile: it has no OIDC configuration, TLS termination, backup policy, or durable ingestion queue.

### Configuration

Settings use the `CODEMIND_` prefix and can be provided through environment variables or a local `.env` file. See [`.env.example`](.env.example) for the supported development settings.

| Setting | Default | Meaning |
|---|---|---|
| `CODEMIND_DATABASE_URL` | `sqlite:///./.codemind-data/codemind.db` | SQLAlchemy database URL; Compose supplies PostgreSQL |
| `CODEMIND_ALLOWED_LOCAL_ROOTS` | `[]` | JSON array of local Git repository parent paths the service may read |
| `CODEMIND_MAX_REPOSITORY_FILES` | `20000` | Upper bound on supported source blobs inspected per ingestion |
| `CODEMIND_MAX_FILE_BYTES` | `1000000` | Maximum source blob size accepted for parsing |
| `CODEMIND_MAX_TOTAL_BYTES` | `50000000` | Maximum cumulative supported-source bytes per ingestion |
| `CODEMIND_OPENSEARCH_URL` | empty | OpenSearch REST endpoint; Compose sets its internal service URL |
| `CODEMIND_QDRANT_URL` | empty | Qdrant REST endpoint; Compose sets its internal service URL |
| `CODEMIND_OLLAMA_URL` | empty | Ollama embedding API; optional, Compose can reach a host service through `host.docker.internal` |
| `CODEMIND_EMBEDDING_MODEL` | `embeddinggemma` | Ollama embedding model name |
| `CODEMIND_RETRIEVAL_TIMEOUT_SECONDS` | `5` | Timeout for derived-index and embedding requests |
| `CODEMIND_NEO4J_URL` | empty | Neo4j HTTP Query API endpoint; Compose sets its internal service URL |
| `CODEMIND_NEO4J_DATABASE` | `neo4j` | Target Neo4j database name |
| `CODEMIND_NEO4J_USERNAME` | `neo4j` | Neo4j authentication username |
| `CODEMIND_NEO4J_PASSWORD` | empty | Neo4j authentication password |

### API surface

The complete OpenAPI schema is served by FastAPI at `/openapi.json` and the interactive reference at `/docs`.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/v1/health/live` | Process liveness |
| `GET` | `/api/v1/health/ready` | Database readiness |
| `POST` | `/api/v1/repositories` | Register a public GitHub URL or configured local repository |
| `GET` | `/api/v1/repositories` | List registered repositories |
| `DELETE` | `/api/v1/repositories/{id}` | Remove a repository and all its indexed snapshots |
| `POST` | `/api/v1/repositories/{id}/ingestions` | Queue indexing for a ref or commit |
| `GET` | `/api/v1/repositories/{id}/ingestions` | List repository ingestion jobs and indexed commits |
| `POST` | `/api/v1/repositories/{id}/reindex` | Re-run cross-file resolution and backfill derived indexes for successful commits |
| `GET` | `/api/v1/ingestions/{id}` | Read ingestion state, commit, and indexed/reused/changed/deleted counts |
| `GET` | `/api/v1/repositories/{id}/symbols` | Search symbols by qualified name, kind, and commit |
| `GET` | `/api/v1/repositories/{id}/search?q=...` | Search indexed source and symbols with commit-pinned evidence |
| `GET` | `/api/v1/repositories/{id}/symbols/{symbol_id}` | Read a symbol and its extracted relationships |
| `GET` | `/api/v1/repositories/{id}/symbols/{symbol_id}/callers` | Find indexed same- and cross-file call sites for a symbol |
| `GET` | `/api/v1/repositories/{id}/symbols/{symbol_id}/graph` | Traverse bounded, commit-scoped relationships around a symbol |
| `GET` | `/api/v1/repositories/{id}/traces` | Trace HTTP routes to handlers, downstream callees, and matched tests |
| `GET` | `/api/v1/repositories/{id}/diff` | Compare file, symbol, caller-footprint, and call-edge drift between two commits |
| `GET` | `/api/v1/repositories/{id}/xray` | Compute language DNA, fan-in hubs, fan-out hotspots, orphan radar, and unresolved call density |
| `POST` | `/api/v1/repositories/{id}/investigations` | Run a bounded, commit-pinned evidence investigation |
| `GET` | `/api/v1/repositories/{id}/file?path=...` | Read full stored file contents by path and optional commit prefix |
| `GET` | `/api/v1/repositories/{id}/files/{file_id}` | Read exact stored source for an indexed file ID |

## Development checks

```powershell
python -m pytest
ruff check .
ruff format --check .
$env:CODEMIND_DATABASE_URL = "sqlite:///./.codemind-data/migration-check.db"
python -m alembic upgrade head
docker compose config --quiet
```

The 21 tests cover five language adapters, syntax-error recovery, same-file and cross-file call/import resolution, route-to-test tracing, commit time-machine diffs, codebase X-ray metrics, file lookup and repository deletion, API health and input validation, real local Git ingestion, repeat ingestion behavior, and equivalence between incremental and clean full indexing.

## Evaluation

The planned benchmark will use versioned repository snapshots and reviewed ground truth for repository architecture, symbol lookup, direct and multi-hop dependencies, bug investigation, change impact, and test recommendations. It will compare dense-only, BM25-only, symbol-only, hybrid, hybrid-plus-graph, and reranked retrieval.

Retrieval reporting will include Recall@K, Precision@K, MRR, and nDCG@K. Answer reporting will include correctness, faithfulness, citation accuracy, evidence coverage, and abstention accuracy. Performance reporting will include ingestion throughput, stage latencies, end-to-end p50/p95/p99, resource use, and token counts. Runs will record commits, dataset and configuration versions, model versions, hardware, and per-case outcomes. No benchmark scores or improvements are claimed until those experiments are run.

## Documentation

The detailed architecture and delivery plan is being reviewed before implementation. This README is the published overview; runnable setup, API reference, operations guidance, and detailed design documents will be added as their corresponding project phases are delivered.

## Contributing

The implementation workflow and contribution checks will be documented when the project foundation is in place. Proposed changes should preserve the project principles above: explicit provenance, commit-scoped evidence, tenant isolation, bounded automation, and measurable claims. Do not add credentials, private repository content, or benchmark data without permission.

## License

No license has been added yet. Until a license is published, all rights are reserved; do not assume the code is available for reuse.
