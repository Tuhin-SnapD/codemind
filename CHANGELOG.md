# Changelog

All notable changes to CodeMind are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html) once tagged releases begin. Until the first tagged release, changes are grouped by date under Unreleased.

## [Unreleased]

### Added
- SECURITY.md describing supported versions and private vulnerability reporting through GitHub Security Advisories (2026-12-22).
- CODE_OF_CONDUCT.md, adapted from the Contributor Covenant 2.1 (2026-12-22).
- Sandbox runner request validation test that does not import Docker (#51, 2026-12-21).
- Documentation for the Hugging Face Space launcher (#37, 2026-12-19).

### Fixed
- Workflow collection failures now raise WorkflowCollectionError and are reported via workflows_error in CI/CD sync and intelligence responses instead of silently returning an empty list (#56, 2026-12-31).
- Every stacked route decorator is now indexed, so a route declared with several decorators appears under each of them (#49, 2026-12-21).
- Sandbox health returns 503 when the runner token is missing (#38, 2026-12-20).
- Database engine creation is deferred until first use (#36, 2026-12-20).
- An empty CODEMIND_ALLOWED_LOCAL_ROOTS is treated as an empty list (#34, 2026-12-19).
- Class expressions assigned to variables are recognised when indexing declaration kinds (#33, 2026-12-19).
- The PostgreSQL driver is included in requirements.txt, with a runtime dependency parity check (#35, 2026-12-20).

### Changed
- The example environment file is aligned with the application and Compose defaults (#48, 2026-12-21).

### Dependencies
- Dependabot bumps for pydantic-settings, PyYAML, ruff, alembic, GitPython, SQLAlchemy, FastAPI, actions/checkout and the Docker Python base image (2026-12-19 to 2026-12-21).
