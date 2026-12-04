# CodeMind — Architecture and Delivery Plan

**Status:** Approved. Phase 0 and the initial Phase 1 vertical slice are implemented in the workspace; later phases remain proposed.

## 1. Technical feasibility

The requested system is feasible as a production-inspired, single-deployment platform, but not as one initial delivery. The difficult parts are accurate cross-language relationships, keeping several search stores consistent, trustworthy citations, and safe execution of proposed changes. These need explicit limits, provenance, recovery, and evaluation from the first vertical slice.

The specified stack is coherent. PostgreSQL is the system of record; Qdrant, OpenSearch, and Neo4j are derived indexes that can be rebuilt. Redis backs bounded background work and short-lived coordination. FastAPI hosts the API and workers run the same application package in a separate process. This keeps deployment understandable without introducing service-to-service networking. LangGraph coordinates investigation steps but does not own repository facts or bypass retrieval tools.

Tree-sitter can provide resilient syntax trees for the initial languages. It does not by itself solve name resolution, dynamic dispatch, generated code, or language-specific build semantics. CodeMind will label relationships by how they were obtained (for example, parser-confirmed, resolver-confirmed, or heuristic) and retain provenance. It will not report a heuristic edge as a confirmed call. Initial support should define a useful, testable subset per language and grow based on benchmark results.

OpenSearch, Qdrant, and Neo4j each add operating cost and indexing consistency work. They are retained because they are explicit project requirements. PostgreSQL remains authoritative, and each index has a versioned outbox/reconciliation path so partial writes can be retried or rebuilt. Search results are never treated as authorization decisions.

The “Qwen3.5” model identifier and local model capabilities should be verified against the actual Ollama environment during implementation. A provider interface isolates that choice; no feature depends on unsupported tool calling. Structured output is validated in application code, and tool results are generated only by trusted repository services.

## 2. High-level architecture

```mermaid
flowchart LR
  UI[React / TypeScript UI] --> API[FastAPI modular application]
  API --> AUTH[AuthN / AuthZ and repository policy]
  API --> PG[(PostgreSQL: canonical metadata, jobs, audit, outbox)]
  API --> REDIS[(Redis: job queue and cache)]
  REDIS --> WORKER[Ingestion and indexing worker]
  WORKER --> GIT[Isolated repository workspace]
  WORKER --> PARSE[Tree-sitter parsing and symbol resolution]
  PARSE --> PG
  PARSE --> QDRANT[(Qdrant: dense vectors)]
  PARSE --> OS[(OpenSearch: BM25 and identifiers)]
  PARSE --> NEO[(Neo4j: versioned knowledge graph)]
  API --> RET[Hybrid retrieval and evidence service]
  RET --> PG
  RET --> QDRANT
  RET --> OS
  RET --> NEO
  RET --> LLM[Ollama / hosted provider adapter]
  RET --> OTEL[OpenTelemetry]
  OTEL --> PROM[Prometheus / Grafana]
  API --> RUNNER[Isolated patch/test runner]
```

The deployable unit is a modular Python application with API and worker process roles. The browser is a separate frontend build. Data services remain separate containers because they are stateful products, not because application capabilities are split into microservices. A local Compose profile is the first deployment target; production deployment details can be added without changing module boundaries.

### Runtime boundaries

- **API:** authentication, authorization, request validation, query orchestration, streaming/status endpoints, and audit events.
- **Worker:** clone/fetch, diff planning, parsing, symbol extraction, embedding batches, and derived-index updates. Jobs are idempotent and checkpointed.
- **Code intelligence package:** language adapters, parser queries, symbol IDs, relationship extraction, and provenance.
- **Retrieval package:** lexical, dense, symbol, and graph candidates; fusion, reranking, context limits, and citation validation.
- **Investigation package:** bounded LangGraph state machine and typed tool registry. It consumes evidence objects, never arbitrary model-supplied tool output.
- **Execution runner:** separate container/process boundary, per-run workspace and resource limits. No host shell execution of model-generated command strings.

## 3. Component architecture

| Component | Responsibility | Durable authority |
|---|---|---|
| Repository service | Repository registration, owner/ACL, remote/local source configuration, refs | PostgreSQL |
| Ingestion coordinator | Job state, commit selection, retries, checkpoints, index generation | PostgreSQL + Redis queue |
| Git workspace manager | Fetch/checkout exact commit, detect changed/deleted paths, clean temporary workspaces | Git object database / disposable workspace |
| Parser and extractor | Language detection, Tree-sitter parse, symbols and typed edges with provenance | PostgreSQL records and source snapshot metadata |
| Embedding service | Chunk construction and provider/model-versioned vectors | Qdrant is derived |
| Lexical index adapter | Code-aware documents and BM25/identifier queries | OpenSearch is derived |
| Graph adapter | Versioned nodes/edges and bounded traversals | Neo4j is derived |
| Retrieval/evidence service | ACL-filtered multi-channel retrieval, RRF, rerank, evidence bundle and validated citations | PostgreSQL source/version metadata |
| Investigation graph | Query planning, tool selection, evidence sufficiency, bounded follow-up, answer schema | No repository fact authority |
| Evaluation service | Dataset runs, metrics, latency/cost traces, reproducible reports | PostgreSQL/artifact files |
| UI | Repository setup, architecture explorer, chat, impact reports, patch review, eval views | API only |

## 4. Data model (PostgreSQL)

Use UUID primary keys, UTC timestamps, foreign keys, explicit tenant/repository ownership, and soft-retention policies where auditability requires them. Source-derived records are keyed by immutable commit and index version. Large source text can be stored in PostgreSQL for an initial implementation; if external object storage is later introduced, content hashes remain the references.

| Table | Important columns and constraints |
|---|---|
| `users` | `id`, unique `issuer_subject`, display metadata, status |
| `organizations` | `id`, unique slug, display name |
| `organization_memberships` | `organization_id`, `user_id`, role; unique pair |
| `repositories` | `id`, `organization_id`, display name, canonical remote or local source descriptor, default branch, created_by; unique canonical source within organization |
| `repository_permissions` | `repository_id`, `principal_type`, `principal_id`, role; indexed for authorization checks |
| `repository_refs` | `repository_id`, ref name, resolved commit hash, observed time |
| `index_versions` | `id`, `repository_id`, commit hash, parser/extractor config hash, embedding model/version, state, started/completed times; unique repository + commit + config hash |
| `ingestion_jobs` | `id`, repository/index version, job kind, state, attempt, checkpoint, error code/detail, timestamps, idempotency key |
| `files` | `id`, repository/index version, normalized path, language, blob hash, size, excluded reason, parse status; unique index version + path |
| `symbols` | `id`, repository/index version, stable symbol key, name, qualified name, type, file id, line range, parent id, language, source span/hash; unique index version + stable key |
| `relationships` | `id`, index version, source/target symbol or file IDs, kind, confidence class, resolver, provenance span, evidence text/hash; unique idempotency key |
| `source_chunks` | `id`, index version, file/symbol, line range, text/hash, chunking version, token estimate |
| `index_outbox` | `id`, index version, target adapter, operation key, payload reference, state, attempts, next retry; unique target + operation key |
| `investigations` | `id`, repository, requested ref/index version, user, question, state, answer JSON, trace id, timestamps |
| `evidence_items` | `id`, investigation, source index version, file/symbol, exact line range, excerpt hash, retrieval channel/rank, validation state |
| `audit_events` | actor, organization/repository, action, resource, request/trace id, timestamp, minimal non-secret metadata |
| `benchmark_datasets`, `benchmark_cases`, `benchmark_runs`, `benchmark_results` | Versioned questions, permitted repository commits, ground-truth references, config, raw per-case metrics and artifact path |

IDs for source entities are stable within a repository when possible (normalized path + qualified name + symbol kind + signature); commit-specific rows still preserve historical snapshots. A rename or ambiguous overload creates a new identity unless the language adapter can establish continuity. Never silently overwrite historical evidence.

### Index lifecycle and consistency

1. Create an immutable `index_version` in `building` state for a repository commit and config fingerprint.
2. Fetch the exact commit into a disposable workspace; validate repository policy before reading files.
3. Compute added/modified/deleted paths from the last successfully indexed commit where ancestry is known; otherwise schedule a full build.
4. Parse changed files and replace that version’s file, symbol, chunk, and outgoing relationship records transactionally in PostgreSQL. Resolve impacted references using a dependency-aware worklist; if the affected set exceeds a configured bound or resolution inputs are unavailable, rebuild the repository version.
5. Write deterministic adapter operations to the outbox. Retry idempotently into OpenSearch, Qdrant, and Neo4j. Deleted files/symbols produce tombstones for the target version.
6. Reconcile counts/checksums and adapter watermarks. Mark the version `ready` only after required adapters match. Keep the prior ready version queryable during indexing.
7. On failure, retain checkpoint/error details and retry from the last idempotent stage. A periodic reconciler detects missing writes; full rebuilds are always possible from the canonical source snapshot and config.

This first lifecycle handles branch movement by indexing immutable commits. A branch name resolves to a commit at request time; answers and citations bind to that commit and index version. Incremental reuse can avoid reparsing unchanged blobs while still building a complete queryable version.

## 5. Knowledge graph schema

Use tenant and repository scoping on every node. Nodes and edges carry `repository_id`, `commit_hash`, `index_version_id`, and source provenance as appropriate. Avoid global cross-repository code identity.

**Node labels:** `Repository`, `Commit`, `File`, `Module`, `Symbol` (with `symbol_type` such as class/function/method/interface/model/test), and `ApiEndpoint`. Endpoint nodes can be introduced only when a language adapter identifies a route declaration. Modules may be explicit or derived from language/package boundaries.

**Relationships:**

| Relationship | Direction and meaning | Evidence |
|---|---|---|
| `CONTAINS` | Repository/module/file/class contains child | Exact file or declaration span |
| `IMPORTS` | Importing file/module → imported file/module/symbol | Import statement span; unresolved targets remain explicit unresolved records outside graph traversal |
| `CALLS` | Caller symbol → callee symbol | Call-site span and resolution method; dynamic/ambiguous call is marked inferred/ambiguous |
| `INHERITS` | Child type → base type | Base declaration span and resolution |
| `IMPLEMENTS` | Concrete type → interface/protocol | Declaration span and language-specific resolution |
| `REFERENCES` | Source symbol/file → referenced symbol/config | Reference span and extraction method |
| `EXPOSES` | API endpoint → handler symbol | Route declaration span and resolver |
| `TESTS` | Test symbol → tested symbol/endpoint | Assertion/import/name evidence and confidence class |
| `DEPENDS_ON` | Module/package → dependency/module | Manifest/import evidence; edge subtype identifies source |
| `VERSION_OF` | Commit → indexed file/symbol snapshot | Commit/blob identity |

Use bounded traversals with allowlisted relationship types, max depth, and result cap. The graph is a retrieval and navigation index, not proof by itself: every returned edge must resolve to stored provenance and pass citation/version validation. Uncertain edges are exposed with their confidence class.

## 6. Ingestion and code intelligence architecture

1. **Source acquisition:** accept allowlisted public GitHub HTTPS URLs and configured local Git repositories. Pin branch/tag inputs to a resolved commit. Reject unsafe protocols, credentials in URLs, path traversal, oversized repositories, and disallowed submodules. Local path access is limited to configured roots.
2. **File policy:** track exclusion reason. Exclude `.git`, generated/build/cache directories, binaries, vendored dependencies, lockfiles from source parsing (but optionally index manifests as configuration), and files above size limits. Make policy configurable and auditable.
3. **Language detection:** use extension plus content/shebang hints and Tree-sitter availability. Report unsupported/ambiguous files rather than guessing.
4. **Parsing:** parse each file with timeout/resource limits. Preserve parse errors and recoverable nodes. Language query packs emit declarations/imports/exports/calls/routes/config candidates.
5. **Resolution:** resolve lexical scope, imports, package/module names, class members, and signatures where the adapter supports it. Mark dynamic dispatch and unresolved references honestly.
6. **Chunking:** favor symbol-sized chunks with file-level fallback; attach exact line ranges, symbol identity, language, path, commit, and chunker version. Avoid splitting declarations without boundary metadata.
7. **Embeddings and indexes:** batch embeddings with model/version recorded; upsert by deterministic IDs. OpenSearch documents support BM25 and identifiers. Neo4j receives versioned nodes and evidence-bearing edges.
8. **Publication:** reconcile adapters and atomically expose a ready index version to readers. Keep old versions until retention policy permits pruning.

Initial language acceptance is Python, JavaScript, TypeScript, Go, and Java. Each adapter ships extraction fixtures for valid, incomplete, and syntactically broken files plus explicit capability coverage. Cross-file call resolution is a staged capability, not assumed complete from AST parsing alone.

## 7. Retrieval architecture

1. Resolve user identity, repository permissions, requested ref, and ready index version before retrieval. Apply repository and commit scope to every channel.
2. Produce candidate lists from (a) Qdrant dense search, (b) OpenSearch BM25, (c) exact symbol/path lookup from PostgreSQL or OpenSearch, and (d) bounded Neo4j traversal seeded by exact symbols and retrieved symbols.
3. Normalize each list into evidence candidate IDs and metadata. Deduplicate by source span/chunk and preserve channel ranks.
4. Apply Reciprocal Rank Fusion over rank lists, with configurable channel weights and `k`. Do not combine raw incomparable scores directly.
5. Optionally rerank a capped candidate set with a cross-encoder. Record model/version, latency, and failure/fallback. If unavailable, continue with fused ranks.
6. Build context under explicit token and source diversity limits. Prefer symbol definition, relevant call sites, dependent modules, and tests when the question calls for them.
7. Validate every proposed citation against the indexed commit’s stored source span, line range, excerpt hash, and symbol/file record. Invalid references are removed and trigger a retrieval retry or abstention.

Retrieval settings include per-channel top-k, graph depth/cap, fusion weights, reranker model/top-n, context budget, and metadata filters. Defaults are versioned with benchmark runs. ACL filtering happens before candidates are returned to the model, and again before evidence is rendered.

### Experiment plan

Evaluate six configurations on the same frozen dataset and commit snapshots: dense only; BM25 only; symbol only; hybrid (dense + BM25 + symbol); hybrid + graph; hybrid + reranker (also report hybrid + graph + reranker as an additional combined run). Report per-question-type and aggregate Recall@K, Precision@K, MRR, nDCG@K, citation accuracy, evidence coverage, correctness, faithfulness, abstention accuracy, and p50/p95/p99 latency. Store raw case results, configuration fingerprints, model versions, hardware/runtime details, and failures. No score or improvement is claimed until the run executes.

## 8. Agent workflow

Implement an explicit, bounded LangGraph state machine. Suggested typed state: identity and authorized repository/index, query/intent, plan, candidate/evidence IDs, tool-call budget, iteration count, unresolved questions, validated citations, and final structured response. State contains references to evidence, not unrestricted repository dumps.

```mermaid
flowchart TD
  A[Query classifier] --> B[Intent analyzer]
  B --> C[Repository context resolver + ACL]
  C --> D[Query planner]
  D --> E[Hybrid retriever]
  E --> F[Graph traversal when useful]
  F --> G[Evidence evaluator]
  G -->|insufficient and budget remains| D
  G -->|sufficient or bounded out| H[Investigation agent]
  H --> I[Citation validator]
  I -->|invalid evidence and budget remains| E
  I --> J[Response generator / abstain]
```

The classifier and planner may propose query terms and tool choice. Application code enforces allowed tools, repository scope, iteration count, time budget, and result limits. The investigation agent can request another registered tool call but cannot execute code or fabricate tool results. Default budget: at most 3 retrieval/graph rounds and 8 tool calls per investigation, configurable and observable. On exhaustion, return the best supported partial answer and state what could not be established.

**Typed tools:** `search_code`, `get_symbol_definition`, `get_file_content`, `find_callers`, `find_callees`, `trace_dependencies`, `inspect_api_route`, `find_related_tests`, `search_configuration`, `inspect_git_history`, and `retrieve_graph_relationships`. Each tool accepts repository/index context from trusted state (never model-selected tenant IDs), returns typed evidence IDs with provenance, and enforces output caps.

**Response shape:** summary; findings with `verified_fact`, `inference`, or `hypothesis` labels; citations with repository/commit/path/symbol/line range/excerpt; confidence rationale; limitations; suggested tests or next investigation. Citation validation is a hard gate for source-specific claims. When evidence is missing, say so.

## 9. API contracts (initial versioned REST API)

All routes are under `/api/v1`; JSON errors use `{ "error": { "code", "message", "request_id", "details" } }`. Authentication is OIDC/OAuth bearer token in deployed mode; local development can use a documented single-user profile. Pagination uses opaque cursors. Long ingestion and investigation requests return `202 Accepted` with a resource URL.

| Method and path | Purpose / principal response |
|---|---|
| `POST /repositories` | Register GitHub URL or configured local source; returns repository and initial ingestion job IDs |
| `GET /repositories` | List only repositories visible to caller, with role and latest ready commit |
| `GET /repositories/{id}` | Repository metadata and indexing health |
| `PATCH /repositories/{id}` | Update display/config/ref policy subject to repository role |
| `DELETE /repositories/{id}` | Schedule index/data removal and audit it; elevated role required |
| `POST /repositories/{id}/ingestions` | Ingest branch/ref/commit; idempotency key supported |
| `GET /ingestions/{job_id}` | State, progress stage, counts, retryable failure summary |
| `GET /repositories/{id}/symbols` | Filter symbols by query, path, language, type, commit |
| `GET /repositories/{id}/symbols/{symbol_id}` | Definition, callers/callees summary, related tests, citations |
| `GET /repositories/{id}/symbols/{symbol_id}/callers` | Indexed same-repository call sites with source provenance |
| `GET /repositories/{id}/graph` | Bounded graph neighborhood by symbol/path and allowed edge types |
| `POST /repositories/{id}/investigations` | Ask Q&A/architecture/impact/bug/test question; returns investigation ID |
| `GET /investigations/{id}` | Structured answer, evidence/citations, status, trace metadata permitted to caller |
| `POST /repositories/{id}/patch-proposals` | Create reviewable proposal from a question and evidence; never modifies source repo |
| `POST /patch-proposals/{id}/runs` | Run selected tests in isolated runner; explicit selected patch revision required |
| `GET /patch-runs/{id}` | Status, bounded stdout/stderr, test results, resource usage |
| `POST /benchmark-runs` | Start authorized benchmark configuration/dataset run |
| `GET /benchmark-runs/{id}` | Metrics, per-case outcomes, reproducibility metadata, report link |
| `GET /health/live`, `GET /health/ready`, `GET /metrics` | Liveness/readiness and Prometheus metrics; metrics access restricted in deployment |

Investigation requests accept repository ID, optional branch/commit, question, intent hint, and response preferences. Caller identity and permissions never come from request JSON. Responses identify the exact commit and index version. API schemas are generated from Pydantic models and published as OpenAPI.

## 10. Repository structure

```text
codemind/
  apps/
    api/                 # FastAPI routes and dependency wiring
    worker/              # queue consumer entry point
    web/                 # React + TypeScript + Tailwind
  packages/
    domain/              # Pydantic contracts, IDs, errors, policy interfaces
    repositories/        # Git source, repository metadata, access checks
    ingestion/           # orchestration, checkpoints, incremental planner
    codeintel/            # Tree-sitter adapters, symbols, resolution, provenance
    indexing/             # PostgreSQL, Qdrant, OpenSearch, Neo4j adapters/outbox
    retrieval/            # channels, RRF, reranking, context and citations
    investigation/        # LangGraph state, typed tools, answer validation
    execution/             # isolated patch/test runner interface and worker image
    evaluation/            # datasets, metrics, runners, report generation
    observability/         # logging, tracing, metrics conventions
  migrations/              # SQLAlchemy/Alembic migrations
  tests/
    unit/ integration/ contract/ security/ fixtures/
  benchmarks/              # versioned dataset metadata and report artifacts
  deploy/
    compose/               # local services and profiles
    grafana/ prometheus/    # dashboards and scrape config
  docs/                     # architecture, API, operations, threat model
  pyproject.toml
  package.json             # workspace scripts if using a JS monorepo tool
  compose.yaml
  README.md
```

The structure separates interfaces from adapters so local services can be substituted in tests, while integration tests exercise the real Compose services. It does not imply independent microservice deployment.

## 11. Security model

- **Identity and tenant isolation:** OIDC subject maps to user and organization memberships. Repository roles are at least `viewer`, `contributor`, and `admin`; policies are checked on every API read, job start, graph traversal, benchmark, and patch run. Workers carry a scoped job authorization context. No client-provided repository identifier is trusted without checking it.
- **Index isolation:** every query includes authorized repository and immutable index version. Derived indexes partition/filter by repository and version. PostgreSQL row-level constraints/policies can add defense in depth; application checks remain mandatory. Cache keys include tenant, repository, commit, model/config, and permission context; sensitive cross-user response caching is disabled by default.
- **Untrusted repository content:** source, docs, comments, manifests, and test output are data, never system instructions. Delimit evidence in prompts; do not follow embedded instructions. Tools are allowlisted and return typed bounded values. Secrets detected in source are redacted from model context where possible and never copied into logs/evaluation artifacts.
- **Git/network boundary:** allow HTTPS GitHub and configured local paths only; block arbitrary protocols, URL credentials, local path escape, unbounded submodules, and redirects to private/link-local addresses. Enforce repository size/file/timeout limits. Never mount host credentials into clone or execution containers.
- **Patch execution:** patch proposals are inert artifacts until a user initiates a run. Run in a disposable container with read-only base source plus isolated writable overlay, non-root user, dropped capabilities, seccomp, CPU/memory/PID/disk/time limits, no production secrets, and network disabled by default. Mount only required files. Capture capped stdout/stderr and test exit status. Destroy workspace/container on completion or timeout. Never execute arbitrary model-generated host commands.
- **Patch application:** generated diffs are reviewed, versioned, and shown with evidence and expected side effects. Applying to a repository is a separate explicit user action and uses a clean worktree with commit/ref checks; no automatic push or merge.
- **Audit and operations:** log actor, action, repository, commit, and outcome without source excerpts, tokens, credentials, or full prompts by default. Encrypt secrets at rest/in transit; rotate credentials. Admin/debug endpoints and metrics are protected.

## 12. Observability

Emit structured logs with request/trace/job/repository/index IDs and safe error classes. OpenTelemetry spans cover API request → authorization → retrieval channel → graph traversal → rerank → model call → citation validation, and ingestion acquisition → parse → resolve → embed → adapter writes → publish. Prometheus metrics include ingestion duration and stage failures, files/symbols/edges by language, parse error rate, embedding/retrieval/graph/reranker/model latency, candidate counts, tool calls/iterations, citation validation failures, index lag/reconciliation, cache hit rate, failed investigations, runner resource use, and benchmark latency histograms. Avoid high-cardinality labels such as file path, user ID, or raw repository URL.

Grafana dashboards: service health/latency; ingestion/index freshness; retrieval and investigation quality/latency; execution runner health; benchmark comparison. Traces and metrics must not include raw source or secrets.

## 13. Evaluation methodology

Create a versioned benchmark set from repositories and exact commits with answerable and deliberately unanswerable cases. Include repository-level architecture, symbol lookup, direct dependency, multi-hop dependency, bug investigation, change impact, and test selection questions. Each case stores acceptable fact assertions, required/optional evidence spans, query type, and expected abstention policy. Have a second reviewer validate ground truth before using it for claims.

Retrieval metrics: Recall@K, Precision@K, MRR, nDCG@K, per query type. Answer metrics: correctness against assertions, faithfulness to retrieved evidence, citation precision/recall and exact-line accuracy, evidence coverage, and abstention precision/recall. Performance: files/symbols per second; parse and embedding throughput; channel, graph, reranker, and end-to-end p50/p95/p99; resource use and token counts. Record commit, dataset, parser/index config, prompt, model/provider version, hardware, concurrency, and raw case outcomes. Separate deterministic retrieval measures from judge-assisted answer measures and manually audit a sample. Reports display failures and sample size; they do not invent baselines or improvements.

## 14. Phased implementation roadmap

Each phase ends with a reviewable demonstration and its own acceptance gate. Tests, documentation, and executable checks are added and run as part of each approved implementation phase; no phase is considered complete on code generation alone.

| Phase | Scope | Exit evidence |
|---|---|---|
| 0. Foundation and contracts | Confirm deployment assumptions; Python/TS project skeleton; Pydantic contracts; config, migrations, Compose health checks; threat model and operational conventions | Clean local startup; API health; migration/restart check; documented decisions |
| 1. One-language vertical slice | GitHub/local source registration; pinned commit ingestion; Python Tree-sitter symbols/imports/calls; PostgreSQL canonical records; citation viewer; exact symbol lookup | Ingest a real permitted repo; inspect symbols/lines; retry is idempotent; invalid file is reported, not fatal |
| 2. Multi-language and incremental indexing | Implemented for Python, JavaScript, TypeScript, Go, and Java; direct-parent file reuse and changed/deleted counters | Language fixtures pass; incremental snapshot matches a clean full build on the same commit |
| 3. Hybrid retrieval | Qdrant, OpenSearch, embeddings, symbol search, RRF; filters and citation validation; optional cross-encoder | Reproducible retrieval benchmark for required channels; no fabricated metrics |
| 4. Knowledge graph | Neo4j versioned nodes/edges, provenance, bounded traversals, graph UI | Multi-hop queries resolve to exact source evidence; uncertain edges displayed as such |
| 5. Investigation workflows | LangGraph classifier/planner/retrieval/evaluator/investigation/citation/response nodes; typed tools; Q&A, architecture, impact, bug, test workflows | Bounded tool use, ACL checks, validated citations, useful abstention; benchmark cases pass declared thresholds |
| 6. Patch proposals and isolated execution | Evidence-linked diff proposal; review UI; constrained runner and test result capture | Demonstrate proposed patch and tests in isolated no-network run; resource limits and cleanup verified |
| 7. Multi-tenant hardening and observability | OIDC, organization roles, audit, prompt-injection defenses; full traces, metrics, dashboards; security tests | Cross-tenant negative tests; dashboards/traces cover lifecycle; threat model review |
| 8. Product hardening and release | Full evaluation report, README/API/operations docs, sample repository fixture, demo recording, performance profile and known limitations | Reproducible local deployment and demo; acceptance matrix with evidence for every claimed capability |

Phases 1–4 produce a real retrieval/code intelligence core before agent automation is added. This reduces the chance that fluent answers hide weak parsing, indexing, or citations.

## 15. Acceptance criteria

The final release is accepted only when the following evidence exists:

- A real Git repository at a recorded commit ingests successfully from the supported source path; a failure can be resumed; repeated requests are idempotent.
- Python, JavaScript, TypeScript, Go, and Java fixture suites demonstrate documented symbol and relationship coverage, parse-error recovery, and exact line provenance.
- Incremental indexing of a changed/deleted subset matches a full build for the same commit and configuration, or escalates to a full build when safe reuse cannot be established.
- PostgreSQL, Qdrant, OpenSearch, and Neo4j are populated and reconciled; adapter failures recover without exposing a partial index as ready.
- Dense, BM25, symbol, hybrid, graph, and reranked retrieval configurations run on a frozen dataset and produce a report with raw results and latency percentiles.
- Answers and recommendations bind to the correct repository/commit, cite verified source spans, label inferences, and abstain when evidence is insufficient.
- Change impact, bug investigation, and test recommendation demos use actual graph/retrieval results and show limitations.
- Patch generation is review-only by default; sandboxed execution is isolated, bounded, network-disabled by default, captures outcomes, and cleans up.
- Authorization tests demonstrate that users cannot search, traverse, inspect, execute, or infer data from unauthorized repositories.
- OpenTelemetry traces, Prometheus metrics, Grafana dashboards, API docs, detailed README, architecture diagrams, benchmark report, sample repository, and a demonstration video are delivered.

The project will publish a capability matrix distinguishing verified, heuristic, unsupported, and not-yet-implemented behavior. Thresholds for benchmark quality and latency should be agreed after the first baseline is measured rather than invented in advance.

## 16. Decisions to confirm before implementation

The approved defaults are: modular monolith; OIDC planned for deployed mode; local single-user development profile; public GitHub HTTPS plus explicitly configured local paths; immutable commit-scoped indexes; local Ollama first with provider abstraction; and patch execution disabled unless the sandbox profile is enabled.

## 17. Phase 0 through Phase 2 implementation snapshot

The workspace contains a FastAPI application, SQLAlchemy data model, Alembic migrations, a Docker Compose profile with PostgreSQL, readiness/liveness routes, and a commit-pinned repository ingestion workflow. It indexes Python, JavaScript, TypeScript, Go, and Java files from local Git repositories inside configured allowed roots or credential-free public GitHub HTTPS repositories. Language adapters extract declarations and parser-proven imports, same-file uniquely resolved calls, and selected type relationships with source spans and evidence. The API supports repository registration, ingestion status, symbol search/detail, caller lookup, and file retrieval.

For a new commit whose direct parent has a successful index for the same repository, unchanged source files, symbols, and same-file relationships are copied into the new snapshot. Changed files are reparsed, deleted files are omitted, and ingestion status records reused/changed/deleted counts. If the direct parent is not indexed, ingestion performs a full parse. Tests compare the resulting incremental file and symbol snapshots with a clean full build of that commit.

The current profile is intentionally single-user and is not a production deployment. Ingestion runs as FastAPI in-process background work, so queued jobs are not durable across API restarts. Language-specific coverage is an initial subset; same-file name matching does not resolve dynamic dispatch or cross-file call targets. Initial OpenSearch BM25, Qdrant/Ollama indexing, and Neo4j snapshot projection are implemented. Neo4j-backed traversal, retrieval evaluation, generated investigation workflows, patching, multi-tenant security, and release operations remain outstanding. See the README for local startup and API usage.

### Initial retrieval and UI slice

Phase 3 now has an initial set of usable retrieval channels: database-backed lexical source and symbol-name rankings, optional OpenSearch BM25, and optional Qdrant dense retrieval through the Ollama embeddings API. Search pins results to one commit and fuses channel ranks. Ingestion writes OpenSearch documents and, when Ollama is reachable with the configured embedding model, Qdrant points. A reindex endpoint and UI action backfill existing commits. Service errors are isolated from canonical ingestion and the database-backed lexical channel remains available. Cross-encoder reranking, durable outbox/reconciliation, retrieval benchmarks, and the full Phase 3 acceptance gate remain outstanding.

Phase 4 now projects each successful ingestion into Neo4j as an immutable `CodeSnapshot` connected to versioned symbols and provenance-bearing resolved or unresolved relationships. Bounded graph reads use Neo4j, then fetch exact symbol source from PostgreSQL; they fall back to the canonical PostgreSQL relationship tables if the graph index is unavailable. Index writes can be retried through the repository reindex endpoint and UI action. An interactive graph view, relationship-type filters, and graph reconciliation metrics remain outstanding.

An initial Phase 4 graph slice is implemented over the relationship records already stored in PostgreSQL. A bounded endpoint traverses incoming and outgoing edges within the root symbol's indexed commit, returns exact source spans and edge evidence, and caps work at three hops, 100 nodes, and 2,000 edges. The UI exposes relationship exploration from symbol search results. Neo4j storage, richer cross-commit graph views, and a visual graph canvas remain outstanding.

An initial Phase 5 investigation workflow is implemented as a deterministic planner/retriever/response path. It pins each request to one successful commit, supports source search, definition, direct callers, and first-hop impact intent, limits evidence to 20 citations, validates citation fields before returning them, and states its limitations. The UI exposes an **Ask CodeMind** action. This slice does not use LangGraph or an LLM and does not yet provide generated architecture or bug explanations, related-test recommendations, persistent investigation records, or benchmark-calibrated abstention.
