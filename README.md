---
title: CodeMind
emoji: 🧠
colorFrom: gray
colorTo: indigo
sdk: gradio
sdk_version: 6.33.0
app_file: space/app.py
pinned: false
license: mit
short_description: Commit-aware codebase intelligence workbench
python_version: "3.12"
---
# CodeMind

**Commit-aware codebase intelligence and evidence-backed engineering investigation.**

CodeMind indexes Git repositories into a commit-pinned model of files, symbols, relationships, routes, tests, dependencies, ownership, and CI history. It combines syntax-aware parsing, hybrid retrieval, bounded graph traversal, GitHub integration, and deterministic analytics so engineers can investigate code with answers tied to exact source locations rather than unverifiable summaries.

> **Project status:** CodeMind 2.0 Phases 1–7 are implemented. This includes durable jobs, organizations/RBAC/audit, GitHub App and webhook sync, PR impact analysis and Check Runs, bounded AI investigations with citation validation, engineering intelligence, dependency vulnerability reachability, and CI/CD intelligence. Reviewable patch proposals and the isolated sandbox runner remain Phase 8.

## The short version

**Problem.** An answer about a codebase is only useful if you can check it. Grep gives you lines with no structure, an LLM gives you a summary with no provenance, and both drift the moment someone pushes.

**Number.** **6 languages** parsed (Python, JavaScript, TypeScript, TSX, Go, Java) across **10,771 lines in 33 modules** and **11 schema migrations**, covering **7 of the 8 planned phases**. Every search hit, route trace and investigation citation carries the commit, path, symbol and line range it came from, and a citation that does not match the commit is rejected before it is stored. The end-to-end walkthrough in [`examples/walkthrough`](examples/walkthrough/README.md) runs register → ingest two commits → search → trace a route → diff the commits, and records the expected output for each step.

**For.** Engineers and reviewers who need "where is this used, what does this change touch, is this dependency actually reachable" answered with something they can click through to the line.

**Demo.** [tuhin-snapd-codemind.hf.space](https://tuhin-snapd-codemind.hf.space) is the workbench on a seeded set of popular repositories. Locally, `docker compose up --build` brings up the API, worker, PostgreSQL, OpenSearch, Qdrant and Neo4j.

**Status, plainly.** Phases 1 to 7 are implemented. Phase 8, reviewable patch proposals and the isolated sandbox runner, is not built. Local development uses SQLite and works without the optional search and graph adapters.

### Instead of

| Instead of | Use it when | This is for |
|---|---|---|
| Grep, ripgrep or GitHub code search | You know the string you are looking for | Questions about symbols, callers, routes and tests, where the answer has to survive a commit changing underneath it |
| An LLM pointed at the repository | You want a quick summary and will check it yourself | Answers whose citations are validated against a commit before they are stored, with verified facts, inferences and hypotheses kept apart |
| Sourcegraph or an IDE index | You want navigation for one developer on one repo | A queryable, commit-pinned model you can also run offline, with PR impact and CI history in the same place |

---

## What CodeMind does

- **Repository intelligence** — Index Python, JavaScript, TypeScript, TSX, Go, and Java with Tree-sitter, resolve imports and calls across files, inspect symbols, trace HTTP routes into downstream code and tests, diff commits, and explore bounded graph neighborhoods.
- **Hybrid retrieval** — Fuse database lexical/symbol lookup, OpenSearch BM25, and Qdrant dense vectors with Reciprocal Rank Fusion. Every result keeps its repository, commit, path, symbol, and line-range provenance.
- **GitHub intelligence** — Register GitHub App installations, sync branches, commits, pull requests, issues, and releases, validate signed webhooks with delivery replay protection, and enqueue durable incremental ingestion on push and pull-request events.
- **PR intelligence** — Map unified diff hunks to indexed symbols, compute caller/route blast radius, identify changed routes and symbols without test coverage, evaluate architecture boundary rules, and publish explainable risk scores and GitHub Check Runs with inline annotations.
- **AI investigations** — Run a bounded tool loop over read-only repository services with an Ollama provider or deterministic evidence synthesis. Answers separate verified facts, inferences, and hypotheses; every citation is validated against the canonical commit before it is persisted.
- **Engineering intelligence** — Mine commit churn and bug-fix hotspots, parse CODEOWNERS, rank technical-debt signals, detect architecture drift, and diff API route contracts between commits.
- **Security and dependencies** — Parse multi-ecosystem manifests and lockfiles, query OSV advisories, and trace vulnerable packages through imports and calls to determine whether they are actually reachable from application routes.
- **CI/CD intelligence** — Parse `.github/workflows/*.yml`, sync GitHub Actions runs, correlate failures with recent changes, detect flaky workflows, and recommend targeted tests from PR impact.
- **Platform operations** — Inspect durable jobs, derived-index outbox reconciliation, repository permissions, organizations, and immutable audit events.

Repository content, comments, documentation, and test output are treated as untrusted data, not instructions.

## Design principles

1. **Evidence before conclusions.** Significant source claims cite a repository, commit, file, symbol, and exact line range. Invalid or missing citations produce a limitation or another retrieval attempt.
2. **Make uncertainty visible.** Parser-confirmed, resolver-confirmed, heuristic, and unresolved relationships have different meanings. Inferences and hypotheses are labeled rather than presented as facts.
3. **Treat indexes as derived data.** PostgreSQL is the canonical metadata and job store. OpenSearch, Qdrant, and Neo4j are versioned, reconciled, and rebuildable projections.
4. **Bind answers to immutable revisions.** A ref resolves to a commit; investigations, analyses, and citations record that commit and its indexed snapshot.
5. **Keep repository access scoped.** Authorization is checked before retrieval and before returning evidence. Organization and repository roles are enforced across platform, read, write, index, graph, PR, and investigation routes.
6. **Keep automation bounded.** Investigation tools have explicit step, result, and scope limits. Proposed patches are reviewable artifacts; execution is isolated and opt-in.
7. **Measure before making performance claims.** Retrieval comparisons use fixed datasets and record raw outcomes, configuration, versions, and latency.

## Architecture

CodeMind is a modular FastAPI monolith plus a separate durable worker process. The API and worker share the canonical database; derived search and graph stores are optional and isolated from ingestion correctness.

```mermaid
flowchart LR
 UI[CodeMind workbench UI] --> API[FastAPI API]
 API --> PG[(PostgreSQL or SQLite)]
 API -->|enqueue jobs| PG
 WORKER[CodeMind worker] --> PG
 WORKER --> GIT[Git workspace]
 WORKER --> PARSER[Tree-sitter and resolver]
 WORKER --> IDX[Derived index writers]
 PARSER --> PG
 IDX --> OS[(OpenSearch)]
 IDX --> Q[(Qdrant)]
 IDX --> N[(Neo4j)]
 API --> RET[Hybrid retrieval and citations]
 RET --> PG
 RET --> OS
 RET --> Q
 RET --> N
 API --> GH[GitHub App and REST API]
 API --> LLM[Ollama or deterministic synthesis]
 API --> UI
```

`compose.yaml` also runs Redis. The durable job queue itself is PostgreSQL-backed, so the API, worker, and tests work without an external broker; Redis is included as an optional coordination service for the container profile.

### Technology

| Area | Technology | Role |
|---|---|---|
| API and domain | Python 3.12+, FastAPI, Pydantic, SQLAlchemy 2.0, Alembic | Typed contracts, HTTP API, migrations, persistence |
| Parsing | Tree-sitter and `tree-sitter-language-pack` | Syntax trees, declarations, imports, call sites, and source spans |
| Git | GitPython | Commit-aware repository access, history mining, and change detection |
| Canonical store | PostgreSQL (SQLite for local development and tests) | Repositories, snapshots, symbols, evidence, jobs, auth, audit, and intelligence |
| Dense retrieval | Qdrant | Embedding-based candidate retrieval |
| Lexical retrieval | OpenSearch | BM25 and identifier-oriented search |
| Knowledge graph | Neo4j | Versioned symbol and relationship projections with SQL fallback |
| Embeddings | Ollama (`embeddinggemma` by default) | Vectorization for the dense channel |
| Investigations | Explicit bounded state machine | Read-only tool loop, citation validation, optional Ollama synthesis |
| GitHub integration | GitHub App JWT, installation tokens, HMAC-SHA256 webhooks | Repository sync, event ingestion, and Check Runs |
| Frontend | Server-rendered HTML + ES modules + CSS | Zero-build, dark-first six-workspace workbench |
| Local deployment | Docker Compose | Reproducible API, worker, database, search, graph, and vector services |

## Indexing and retrieval

The ingestion pipeline validates the source, resolves a commit, walks the repository within configured limits, and stores an immutable snapshot:

- GitHub sources must be credential-free public HTTPS `github.com/OWNER/REPO` URLs. Local sources must be Git roots inside `CODEMIND_ALLOWED_LOCAL_ROOTS`.
- `.git`, `__pycache__`, `.venv`, `node_modules`, `vendor`, `dist`, `build`, and `.tox` are skipped. File count, individual file size, and total byte limits are enforced.
- Supported files are parsed into `source_files`, `symbols`, and provenance-bearing `relationships`. Syntax errors preserve recoverable output as `recovered_with_errors`.
- When the directly indexed parent commit is available, unchanged files, symbols, and same-file edges are reused by blob hash. Cross-file edges are recomputed across the complete snapshot.
- Cross-file resolution links Python and relative JS/TS imports, resolves calls through per-file import aliases, links same-package Go calls, and links `self.` / `this.` class method calls. Ambiguous or external targets remain explicitly unresolved.
- Every successful snapshot is projected into OpenSearch, Qdrant, and Neo4j through idempotent outbox operations. Adapter failures do not roll back canonical ingestion.

Retrieval combines:

1. Dense semantic search over symbol-aware source chunks.
2. BM25 lexical search and identifier matching.
3. Exact symbol and path lookup.
4. Bounded graph traversal over imports, calls, inheritance, routes, and tests.
5. Reciprocal Rank Fusion over ranked candidate lists.
6. Citation validation against the indexed commit.

Optional cross-encoder reranking and reproducible retrieval benchmarks are planned; no benchmark scores or performance improvements are claimed until those experiments are run.

## Investigations

The deterministic investigation path answers definition, caller, impact, and search questions directly from indexed evidence. The AI investigation path adds a bounded tool loop over the same trusted services:

- Read-only tools cover code search, symbol definitions, callers, file inspection, bounded graph traversal, route traces, and commit history.
- Step and tool-call budgets are enforced by `CODEMIND_INVESTIGATION_MAX_STEPS`; every tool returns typed, commit-pinned evidence.
- Repository text is wrapped in explicit untrusted-data boundaries before model use.
- Output is classified as **verified fact**, **inference**, or **hypothesis**.
- Every cited path, commit hash, and line range is validated against canonical `SourceFile` records. Invalid citations are rejected and retried or reported as limitations.
- Investigations, reasoning traces, limitations, and citations persist for later review.

When evidence is insufficient, CodeMind reports what remains unknown rather than inventing repository behavior or citations.

## GitHub, PR, and CI/CD intelligence

### GitHub App integration

- GitHub App RS256 JWTs and cached installation access tokens authenticate repository discovery and API sync.
- Installation tokens are passed to Git only through ephemeral process environment or `GIT_ASKPASS`; credentials are never persisted in repository records, URLs, or logs.
- `POST /api/v1/github/webhooks` verifies `X-Hub-Signature-256` with constant-time HMAC-SHA256 comparison and rejects replayed `X-GitHub-Delivery` IDs.
- Webhook and sync handlers cover pull requests, issues, pushes, branch creates/deletes, and releases. Push and pull-request events enqueue durable incremental ingestion jobs.

### PR intelligence and Check Runs

- Unified diff hunks (`@@ -a,b +c,d @@`) are mapped to overlapping indexed symbols.
- Callers, callees, and route traces produce an affected execution-path summary.
- Linked tests are recommended; changed routes and symbols with no linked test coverage are flagged.
- Configurable `forbid_import` and `forbid_call` architecture rules evaluate relationship edges.
- Risk scores are deterministic and factorized. Every point maps to an observable input such as caller blast radius, touched routes, missing coverage, architecture violations, or file churn.
- Check Runs publish with inline path/line annotations and evidence links, and support rerequested runs.

### Engineering, security, and CI/CD

- **Engineering:** bounded Git history mining for file churn, author count, bug-fix heuristics, CODEOWNERS parsing, technical-debt ranking, architecture drift, and route-contract diffs.
- **Security:** `pyproject.toml`, `requirements*.txt`, `package.json`, `package-lock.json`, `go.mod`, and `pom.xml` parsing; OSV batch advisory lookup with timeout isolation and offline fixtures; import/call/route reachability analysis that separates reachable exposure from unused declarations.
- **CI/CD:** workflow YAML parsing, Actions run and failure sync, failure-to-commit correlation, flaky workflow detection, and targeted test recommendations based on PR-impacted symbols.

## Workbench UI

The workbench at `/` is served by FastAPI with static assets under `/static`. It is a dark-first, full-width engineering workbench with a Light/Dark toggle, sticky command bar, repository switcher, live index pulse, repository management, and six workspaces:

- **Repository Intelligence** — Ask & Search, Graph Explorer, Route Traces, Time Machine, Codebase X-Ray, and the full-file citation drawer.
- **GitHub Intelligence** — Installations, synced branches/commits/PRs/issues/releases, PR impact analysis, architecture rules, Check Runs with inline annotations, webhook delivery logs, and the webhook simulator.
- **Engineering Intelligence** — Churn and bug-fix hotspots, CODEOWNERS coverage, technical-debt ranking, architecture drift, API contract diffs, and CI/CD workflow/failure/flaky-test intelligence.
- **AI Investigations** — Structured facts/inferences/hypotheses, reasoning trace timeline, citation drawer, and investigation history.
- **Security & Dependencies** — Dependency inventory, advisory table, reachability status, and graph-jump evidence.
- **Platform Operations** — Organizations, current identity, repository permissions, durable jobs and retry, index outbox status, and immutable audit events.

## Implementation status

| Phase | Scope | Status |
|---|---|---|
| 1 | Durable jobs, organizations, users, repository RBAC, audit events, worker service, six-workspace shell | Implemented |
| 2 | GitHub App authentication, installation sync, HMAC webhooks, replay protection, branches/commits/PRs/issues/releases | Implemented |
| 3 | PR diff-to-symbol impact, route/caller analysis, coverage gaps, architecture rules, explainable risk, GitHub Check Runs | Implemented |
| 4 | Bounded AI investigation agent, Ollama provider, prompt-injection framing, citation validation, persistent history | Implemented |
| 5 | Git churn/bug-fix mining, CODEOWNERS, technical debt, architecture drift, contract diffs | Implemented |
| 6 | Dependency parsing, OSV advisories, graph reachability, security workspace | Implemented |
| 7 | GitHub Actions workflow parsing, run correlation, flaky detection, targeted test recommendations | Implemented |
| 8 | Reviewable patch proposals, isolated no-network sandbox execution, final workbench consolidation | Planned |

Current database history is `0001` through `0009`. The canonical schema, API contracts, and existing endpoints are preserved as the platform evolves.

## Getting started

### Local development

Requirements: Python 3.12 or newer and Git. Local development uses SQLite by default and runs optional search/graph adapters only when their URLs are configured.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
$env:CODEMIND_DATABASE_URL = "sqlite:///./.codemind-data/codemind.db"
python -m alembic upgrade head
uvicorn codemind.main:app --reload
```

The app is available at `http://127.0.0.1:8000`; the workbench is at `/`, the OpenAPI schema at `/openapi.json`, and the interactive API reference at `/docs`. Check readiness with `GET /api/v1/health/ready`.

See a [full end-to-end example](examples/walkthrough/README.md) with expected evidence for each step.

For durable background processing, keep `CODEMIND_WORKER_INLINE_FALLBACK=true` for a single-process development loop, or disable it and run a worker in a second terminal:

```powershell
$env:CODEMIND_WORKER_INLINE_FALLBACK = "false"
python -m codemind.worker
```

The worker claims queued jobs from `background_jobs`, records attempts and locks, retries with backoff, and reconciles derived-index writes in `index_outbox`.

### Ingest a repository

Register a public GitHub repository:

```powershell
$repository = Invoke-RestMethod -Method Post `
 -Uri http://127.0.0.1:8000/api/v1/repositories `
 -ContentType 'application/json' `
 -Body '{"name":"sample","source_type":"github","source":"https://github.com/OWNER/REPOSITORY"}'

Invoke-RestMethod -Method Post `
 -Uri "http://127.0.0.1:8000/api/v1/repositories/$($repository.id)/ingestions" `
 -ContentType 'application/json' `
 -Body '{"ref":"main"}'
```

Ingest a local repository by allowing its parent directory before starting the API:

```powershell
$env:CODEMIND_ALLOWED_LOCAL_ROOTS = '["C:\\Users\\you\\src"]'
```

Register it with `source_type` set to `local` and `source` set to the absolute Git root. Only roots inside the configured allowed directories are accepted.

Poll `GET /api/v1/ingestions/{ingestion_id}` until the ingestion is `succeeded` or `failed`, or inspect durable work with `GET /api/v1/jobs` and `GET /api/v1/outbox`. Search at `GET /api/v1/repositories/{repository_id}/search?q=retrieval`. Each result includes its commit, path, exact line range, and source excerpt.

The response names the commit it was answered from and the exact line range of each hit, so a result can be checked against the tree. A search for `retrieval` on this repository, trimmed to its first result:

```json
{
  "repository_id": "850ea570-3d88-41c1-b3f0-6e93fedbd801",
  "query": "retrieval",
  "commit_hash": "e2b50378b6d3efbc3681fc83c1f2afc4f4bbf7f9",
  "channels": {
    "database_lexical": "available",
    "symbol_name": "available",
    "opensearch_bm25": "disabled",
    "qdrant_dense": "disabled"
  },
  "results": [
    {
      "score": 0.01639344262295082,
      "kind": "file",
      "path": "src/codemind/main.py",
      "commit_hash": "e2b50378b6d3efbc3681fc83c1f2afc4f4bbf7f9",
      "start_line": 59,
      "end_line": 64,
      "source": "from codemind.pr_intel.analyzer import analyze_pull_request_impact\nfrom codemind.pr_intel.checks import publish_pr_check_run\nfrom codemind.retrieval import (\n    graph_edges_for_frontier,\n    search_opensearch,\n    search_qdrant,",
      "channels": [
        "database_lexical"
      ]
    }
  ]
}
```

### Docker Compose

```powershell
$env:POSTGRES_PORT = "15432" # Optional host ports.
$env:CODEMIND_PORT = "18000"
$env:NEO4J_PASSWORD = "use-a-local-secret"
docker compose up --build
```

Compose starts the API, a dedicated worker (`python -m codemind.worker`), PostgreSQL, Redis, OpenSearch, Qdrant, and Neo4j. Host ports bind to localhost, migrations run in the API container, and `./repositories` is mounted read-only into the API and worker. Default passwords are for local development only; set `POSTGRES_PASSWORD`, `NEO4J_PASSWORD`, and `CODEMIND_JWT_HS256_SECRET` before using a shared environment.

The lexical OpenSearch channel works without a model. To enable dense vectors, run Ollama on the host, pull the embedding model (`ollama pull embeddinggemma`), and set `CODEMIND_OLLAMA_URL=http://host.docker.internal:11434` in the Compose `.env`. Restart the API and use **Rebuild indexes** for existing repositories. The app reports `waiting_for_ollama` until embeddings are available.

The sample stack is a development profile: it does not provide TLS termination, OIDC provider configuration, backup policy, or production secret management.

### Configuration

Settings use the `CODEMIND_` prefix and can be supplied through environment variables or a local `.env` file. See [`.env.example`](.env.example) for development defaults.

| Setting | Default | Meaning |
|---|---|---|
| `CODEMIND_DATABASE_URL` | `sqlite:///./.codemind-data/codemind.db` | SQLAlchemy database URL; Compose supplies PostgreSQL |
| `CODEMIND_ALLOWED_LOCAL_ROOTS` | `[]` | JSON array of local Git repository parent paths the service may read |
| `CODEMIND_AUTH_MODE` | `local_dev` | `local_dev` workspace identity or `oidc` enforced authentication |
| `CODEMIND_JWT_HS256_SECRET` | empty | HS256 secret used to verify presented Bearer tokens |
| `CODEMIND_JWT_ISSUER` | empty | Optional expected JWT issuer |
| `CODEMIND_JWT_AUDIENCE` | empty | Optional expected JWT audience |
| `CODEMIND_REDIS_URL` | empty | Optional Redis URL exposed to the Compose profile |
| `CODEMIND_WORKER_INLINE_FALLBACK` | `true` | Process queued jobs inline when no worker daemon is running |
| `CODEMIND_WORKER_POLL_INTERVAL_SECONDS` | `1.0` | Worker idle poll interval |
| `CODEMIND_MAX_REPOSITORY_FILES` | `20000` | Upper bound on supported source blobs per ingestion |
| `CODEMIND_MAX_FILE_BYTES` | `1000000` | Maximum accepted source blob size |
| `CODEMIND_MAX_TOTAL_BYTES` | `50000000` | Maximum cumulative supported-source bytes per ingestion |
| `CODEMIND_GITHUB_APP_ID` | empty | GitHub App ID used to mint RS256 app JWTs |
| `CODEMIND_GITHUB_APP_SLUG` | `codemind-app` | GitHub App slug shown in platform links |
| `CODEMIND_GITHUB_PRIVATE_KEY_PEM` | empty | GitHub App private key PEM (raw or `\n`-escaped) |
| `CODEMIND_GITHUB_WEBHOOK_SECRET` | empty | Secret for `X-Hub-Signature-256` webhook verification |
| `CODEMIND_GITHUB_API_URL` | `https://api.github.com` | GitHub REST API base URL |
| `CODEMIND_GITHUB_ALLOW_SIMULATOR` | `true` | Enable the RBAC-protected local webhook simulator |
| `CODEMIND_GITHUB_TIMEOUT_SECONDS` | `30` | GitHub API request timeout |
| `CODEMIND_OPENSEARCH_URL` | empty | OpenSearch REST endpoint |
| `CODEMIND_QDRANT_URL` | empty | Qdrant REST endpoint |
| `CODEMIND_OLLAMA_URL` | empty | Ollama endpoint for embeddings and optional chat synthesis |
| `CODEMIND_EMBEDDING_MODEL` | `embeddinggemma` | Ollama embedding model |
| `CODEMIND_LLM_PROVIDER` | `deterministic` | Investigation synthesis provider (`deterministic` or `ollama`) |
| `CODEMIND_LLM_MODEL` | `qwen2.5-coder:7b` | Ollama model used when `llm_provider=ollama` |
| `CODEMIND_LLM_TIMEOUT_SECONDS` | `30` | Timeout for LLM provider requests |
| `CODEMIND_INVESTIGATION_MAX_STEPS` | `6` | Maximum bounded tool steps per AI investigation |
| `CODEMIND_RETRIEVAL_TIMEOUT_SECONDS` | `5` | Timeout for derived-index and embedding requests |
| `CODEMIND_NEO4J_URL` | empty | Neo4j HTTP Query API endpoint |
| `CODEMIND_NEO4J_DATABASE` | `neo4j` | Target Neo4j database |
| `CODEMIND_NEO4J_USERNAME` | `neo4j` | Neo4j username |
| `CODEMIND_NEO4J_PASSWORD` | empty | Neo4j password |

## API surface

The complete OpenAPI schema is served at `/openapi.json` and the interactive reference at `/docs`.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/v1/health/live` | Process liveness |
| `GET` | `/api/v1/health/ready` | Database readiness |
| `GET` | `/api/v1/me` | Current identity, organization memberships, and repository roles |
| `GET` / `POST` | `/api/v1/organizations` | List or create organizations |
| `GET` / `POST` | `/api/v1/repositories` | List or register repositories |
| `DELETE` | `/api/v1/repositories/{id}` | Remove a repository and its indexed snapshots |
| `GET` / `PUT` | `/api/v1/repositories/{id}/permissions` | Read or assign repository roles |
| `POST` / `GET` | `/api/v1/repositories/{id}/ingestions` | Queue or list commit-pinned ingestions |
| `GET` | `/api/v1/ingestions/{id}` | Read ingestion state, commit, and indexed/reused/changed/deleted counts |
| `GET` | `/api/v1/jobs` | List durable background jobs |
| `POST` | `/api/v1/jobs/{id}/retry` | Re-queue a failed job |
| `GET` | `/api/v1/outbox` | Inspect derived-index outbox reconciliation |
| `GET` | `/api/v1/audit-events` | Query the immutable audit trail |
| `POST` | `/api/v1/repositories/{id}/reindex` | Re-run resolution and backfill derived indexes |
| `GET` | `/api/v1/repositories/{id}/symbols` | Search symbols by name, kind, and commit |
| `GET` | `/api/v1/repositories/{id}/search?q=...` | Search source and symbols with commit-pinned evidence |
| `GET` | `/api/v1/repositories/{id}/symbols/{symbol_id}` | Read a symbol and extracted relationships |
| `GET` | `/api/v1/repositories/{id}/symbols/{symbol_id}/callers` | Find indexed call sites |
| `GET` | `/api/v1/repositories/{id}/symbols/{symbol_id}/graph` | Traverse bounded, commit-scoped relationships |
| `GET` | `/api/v1/repositories/{id}/traces` | Trace routes to handlers, downstream callees, and tests |
| `GET` | `/api/v1/repositories/{id}/diff` | Diff files, symbols, caller footprint, and call edges |
| `GET` | `/api/v1/repositories/{id}/xray` | Language mix, fan-in/out, orphan, and unresolved-call metrics |
| `POST` | `/api/v1/repositories/{id}/investigations` | Run a deterministic quick evidence investigation |
| `POST` / `GET` | `/api/v1/repositories/{id}/ai-investigations` | Run or list bounded AI investigations |
| `GET` | `/api/v1/repositories/{id}/ai-investigations/{investigation_id}` | Read a persisted investigation and citations |
| `GET` | `/api/v1/repositories/{id}/file?path=...` | Read stored full-file source by path and optional commit |
| `GET` | `/api/v1/repositories/{id}/files/{file_id}` | Read exact stored source for an indexed file |
| `POST` | `/api/v1/github/installations` | Register or update a GitHub App installation |
| `GET` | `/api/v1/github/installations` | List installations |
| `POST` | `/api/v1/github/installations/{installation_row_id}/sync` | Queue installation repository discovery |
| `POST` | `/api/v1/github/webhooks` | Ingest HMAC-verified GitHub webhooks with replay protection |
| `GET` | `/api/v1/github/webhooks` | Inspect webhook delivery logs |
| `POST` | `/api/v1/github/simulator/webhook` | Simulate a webhook locally (RBAC-protected) |
| `POST` | `/api/v1/repositories/{id}/github/sync` | Sync branches, commits, PRs, issues, and releases |
| `GET` | `/api/v1/repositories/{id}/github/overview` | Read synced GitHub repository metadata |
| `POST` / `GET` | `/api/v1/repositories/{id}/architecture-rules` | Define or list architecture boundary rules |
| `DELETE` | `/api/v1/repositories/{id}/architecture-rules/{rule_id}` | Remove a rule |
| `POST` / `GET` | `/api/v1/repositories/{id}/pr-analyses` | Run or list PR impact and risk analyses |
| `GET` | `/api/v1/repositories/{id}/pr-analyses/{analysis_id}` | Read one PR analysis |
| `POST` | `/api/v1/repositories/{id}/pr-analyses/{analysis_id}/publish-check` | Publish or republish a GitHub Check Run |
| `GET` | `/api/v1/repositories/{id}/check-runs` | List Check Runs and inline annotations |
| `POST` | `/api/v1/repositories/{id}/check-runs/{check_run_id}/rerun` | Re-run analysis and emit a fresh Check Run |
| `POST` | `/api/v1/repositories/{id}/engineering/analyze` | Analyze churn, CODEOWNERS, debt, drift, and contract diffs |
| `GET` | `/api/v1/repositories/{id}/engineering/latest` | Read or compute the latest engineering snapshot |
| `GET` / `POST` | `/api/v1/repositories/{id}/engineering/codeowners` | List or sync CODEOWNERS rules |
| `POST` | `/api/v1/repositories/{id}/security/scan` | Parse manifests, query advisories, and trace reachability |
| `GET` | `/api/v1/repositories/{id}/security/overview` | Read dependency inventory and vulnerability exposure |
| `POST` | `/api/v1/repositories/{id}/cicd/sync` | Parse workflows and sync Actions runs |
| `GET` | `/api/v1/repositories/{id}/cicd/intelligence` | Correlate failures, detect flaky workflows, and recommend tests |

Phase 8 routes for patch proposals and sandbox runs will be added without changing the contracts above.

## Development checks

```powershell
python -m pytest -q
python -m ruff check .
$env:CODEMIND_DATABASE_URL = "sqlite:///./.codemind-data/migration-check.db"
python -m alembic upgrade head
docker compose config --quiet
```

The suite currently contains **38 passing tests** across API, parser, ingestion, and phase-specific modules. Coverage includes five language adapters, syntax-error recovery, cross-file resolution, incremental-versus-full equivalence, route tracing, commit diffs, X-Ray metrics, file lookup, deletion, durable jobs, RBAC and audit behavior, webhook signature/replay handling, PR diff impact and risk, investigation citation validation, churn/CODEOWNERS analysis, dependency/OSV reachability, and CI/CD failure/flaky detection.

## Documentation

- [`docs/architecture-plan.md`](docs/architecture-plan.md) — detailed architecture, data model, and delivery plan.
- This README — current capabilities, setup, configuration, API surface, and operating notes.

## Contributing

Proposed changes should preserve the project principles above: explicit provenance, commit-scoped evidence, tenant isolation, bounded automation, and measurable claims. Run the development checks before opening a change. Do not add credentials, private repository content, or benchmark data without permission.

## License

MIT, see LICENSE

## Getting CodeMind

- Source: clone `https://github.com/Tuhin-SnapD/codemind` and run the local stack described above.
- Hosted demo: `https://tuhin-snapd-codemind.hf.space/` (the Hugging Face Space launcher; you bring the model provider).
- Container images are built from the `Dockerfile` in this repository, and CI builds them on every push.

## Feedback and issues

Bugs and feature requests go to the issue tracker: <https://github.com/Tuhin-SnapD/codemind/issues/new/choose>. Please do not report security problems publicly - see [SECURITY.md](SECURITY.md) for private reporting through GitHub Security Advisories.

## Contributing

[CONTRIBUTING.md](CONTRIBUTING.md) describes the process: fork, branch, add tests for new behaviour, run `pytest` and `ruff check .` locally, then open a pull request against `main`. Pull requests run the same CI as `main` (ruff, pytest, Docker build, Trivy filesystem scan) before review.

## Build and test

- Build the images: `docker compose build`
- Run the stack: `docker compose up`
- Tests: `python -m pytest`
- Lint: `python -m ruff check .`

## Supported versions

`main` is the only supported line. Fixes land there and ship in the next build. See [SECURITY.md](SECURITY.md).

## License

MIT - see [LICENSE](LICENSE).
