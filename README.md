# CodeMind

**Codebase intelligence and evidence-backed engineering investigation.**

CodeMind is a planned developer infrastructure platform for understanding software repositories: their symbols, dependencies, execution paths, tests, and architecture. Its goal is to help engineers investigate questions and changes with answers grounded in a specific repository commit and verifiable source locations.

> **Project status:** Early implementation. Foundation, multi-language indexing, lexical/symbol retrieval, bounded graph traversal, and a basic UI are in place. A deterministic investigation slice answers definition, caller, impact, and source questions with commit-pinned citations. Dense search, external search indexes, and model-generated repository Q&A remain planned.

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
| FastAPI health and repository/ingestion/symbol endpoints | Implemented (initial slice) |
| Local Git and public GitHub ingestion | Implemented (initial slice) |
| Tree-sitter symbols and syntactic relationships for Python, JavaScript, TypeScript, Go, and Java | Implemented (initial adapters; language-specific coverage varies) |
| Incremental indexing of directly indexed parent commits | Implemented; unchanged file snapshots are reused and changed/deleted counts are reported |
| Citation-ready file and symbol source spans | Implemented (initial slice) |
| PostgreSQL integration | Implemented for canonical repository and index records |
| OpenSearch BM25 indexing and retrieval | Implemented as an optional, commit-filtered channel |
| Qdrant dense retrieval with Ollama embeddings | Implemented as an optional channel; requires a reachable embedding model |
| Neo4j graph storage and traversal | Implemented for bounded, commit-scoped resolved/unresolved relationship traversal, with PostgreSQL fallback |
| Lexical source and symbol retrieval with reciprocal-rank fusion | Implemented as an initial database-backed retrieval slice |
| Citation provenance in retrieval results | Implemented using indexed file, symbol, commit, and line records |
| Basic repository browser and source search UI | Implemented at `/` |
| Commit-scoped bounded symbol relationship traversal | Implemented as a PostgreSQL-backed initial graph slice |
| Bounded deterministic definition, caller, impact, and source investigations | Implemented as an initial evidence-backed slice |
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

Use the UI to select an indexed repository and search source or symbols. The matching `GET /api/v1/repositories/{repository_id}/search?q=prepare_url` endpoint combines database-backed lexical and symbol rankings with optional OpenSearch BM25 and Qdrant dense rankings using reciprocal-rank fusion. Results are pinned to one commit and include path, line range, and source excerpt; symbol results can also show indexed callers. OpenSearch indexing runs after ingestion. Dense indexing uses Ollama's `/api/embed` endpoint with the configured model; if Ollama is unavailable, lexical search stays available and the dense channel reports unavailable. Use **Rebuild search indexes** to backfill configured indexes for commits already in CodeMind.

Symbol results also offer **Explore relationships**. The `GET /api/v1/repositories/{repository_id}/symbols/{symbol_id}/graph` endpoint walks incoming and outgoing indexed relationships within that symbol's exact commit snapshot. Traversal is capped at three hops, 100 nodes, and 2,000 edges. Relationship evidence includes its source path, line, confidence, and parser evidence. Neo4j backs the bounded traversal with PostgreSQL fallback; an interactive graph canvas remains future work.

Use **Ask CodeMind** to run a bounded investigation over the latest successful indexed commit (or use `POST /api/v1/repositories/{repository_id}/investigations` with a question, optional intent, commit prefix, and evidence limit). The workflow returns a concise deterministic result plus cited source spans. Caller and impact questions use indexed direct-call edges. It abstains when no evidence matches and labels limitations. It does not use an LLM, so broad architecture or bug questions return relevant evidence rather than a generated explanation.

### Docker Compose

```powershell
$env:POSTGRES_PORT = "15432" # Optional: use another free host port.
$env:CODEMIND_PORT = "18000" # Optional: use another free host port.
docker compose up --build
```

Compose starts the API, PostgreSQL, OpenSearch, Qdrant, and Neo4j, binds host ports to localhost, and mounts `./repositories` read-only into the API container. The default database passwords are for local development only. Set `POSTGRES_PASSWORD` and `NEO4J_PASSWORD` before using a shared environment. GitHub URL ingestion works without a repository mount; local ingestion is restricted to the mounted directory.

The lexical OpenSearch channel works without a model. To enable dense vectors, run Ollama on the host, pull the `embeddinggemma` model (`ollama pull embeddinggemma`), and set `CODEMIND_OLLAMA_URL=http://host.docker.internal:11434` in the Compose `.env` file. Then restart the API and use **Rebuild search indexes** for existing repositories. The app reports `waiting_for_ollama` until it can embed source and query text.

Neo4j receives one `CodeSnapshot` per successful ingestion, `CodeSymbol` nodes with source locations, resolved `CODE_RELATIONSHIP` edges with confidence/evidence, and `UnresolvedCodeReference` nodes for unresolved edges. Ingestion writes this projection automatically; **Rebuild search indexes** also rebuilds graph snapshots for existing commits. The graph endpoint reads bounded neighbors from Neo4j and looks up exact source excerpts in PostgreSQL; it falls back to PostgreSQL traversal if Neo4j is unavailable. A visual graph canvas remains outstanding.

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

### Initial API surface

The complete OpenAPI schema is served by FastAPI at `/openapi.json` and the interactive reference at `/docs`.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/v1/health/live` | Process liveness |
| `GET` | `/api/v1/health/ready` | Database readiness |
| `POST` | `/api/v1/repositories` | Register a public GitHub URL or configured local repository |
| `GET` | `/api/v1/repositories` | List registered repositories |
| `POST` | `/api/v1/repositories/{id}/ingestions` | Queue indexing for a ref or commit |
| `POST` | `/api/v1/repositories/{id}/reindex` | Backfill configured derived indexes for successful commits |
| `GET` | `/api/v1/ingestions/{id}` | Read ingestion state, commit, and indexed/reused/changed/deleted counts |
| `GET` | `/api/v1/repositories/{id}/symbols` | Search symbols by qualified name, kind, and commit |
| `GET` | `/api/v1/repositories/{id}/search?q=...` | Search indexed source and symbols with commit-pinned evidence |
| `GET` | `/api/v1/repositories/{id}/symbols/{symbol_id}` | Read a symbol and its extracted relationships |
| `GET` | `/api/v1/repositories/{id}/symbols/{symbol_id}/callers` | Find indexed same-repository call sites for a symbol |
| `GET` | `/api/v1/repositories/{id}/symbols/{symbol_id}/graph` | Traverse bounded, commit-scoped relationships around a symbol |
| `POST` | `/api/v1/repositories/{id}/investigations` | Run a bounded, commit-pinned evidence investigation |
| `GET` | `/api/v1/repositories/{id}/files/{file_id}` | Read exact stored source for the indexed commit |

## Development checks

```powershell
python -m pytest
ruff check .
ruff format --check .
$env:CODEMIND_DATABASE_URL = "sqlite:///./.codemind-data/migration-check.db"
python -m alembic upgrade head
docker compose config --quiet
```

The tests cover five language adapters, syntax-error recovery, same-file call evidence, API health and input validation, real local Git ingestion, repeat ingestion behavior, and equivalence between incremental and clean full indexing.

## Evaluation

The planned benchmark will use versioned repository snapshots and reviewed ground truth for repository architecture, symbol lookup, direct and multi-hop dependencies, bug investigation, change impact, and test recommendations. It will compare dense-only, BM25-only, symbol-only, hybrid, hybrid-plus-graph, and reranked retrieval.

Retrieval reporting will include Recall@K, Precision@K, MRR, and nDCG@K. Answer reporting will include correctness, faithfulness, citation accuracy, evidence coverage, and abstention accuracy. Performance reporting will include ingestion throughput, stage latencies, end-to-end p50/p95/p99, resource use, and token counts. Runs will record commits, dataset and configuration versions, model versions, hardware, and per-case outcomes. No benchmark scores or improvements are claimed until those experiments are run.

## Documentation

The detailed architecture and delivery plan is being reviewed before implementation. This README is the published overview; runnable setup, API reference, operations guidance, and detailed design documents will be added as their corresponding project phases are delivered.

## Contributing

The implementation workflow and contribution checks will be documented when the project foundation is in place. Proposed changes should preserve the project principles above: explicit provenance, commit-scoped evidence, tenant isolation, bounded automation, and measurable claims. Do not add credentials, private repository content, or benchmark data without permission.

## License

No license has been added yet. Until a license is published, all rights are reserved; do not assume the code is available for reuse.
