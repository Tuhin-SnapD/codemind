from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class OrganizationCreate(BaseModel):
    slug: str = Field(min_length=2, max_length=128, pattern=r"^[a-z0-9][a-z0-9-]*$")
    name: str = Field(min_length=1, max_length=255)


class OrganizationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    slug: str
    name: str
    created_at: datetime


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    issuer_subject: str
    email: str | None
    display_name: str
    status: str


class RepositoryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    source_type: Literal["github", "local"]
    source: str = Field(min_length=1, max_length=2048)
    organization_id: str | None = None
    default_branch: str | None = Field(default=None, max_length=255)
    visibility: Literal["public", "private", "local"] | None = None


class RepositoryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    organization_id: str | None = None
    name: str
    source_type: str
    default_branch: str | None = None
    visibility: str = "local"
    is_active: bool = True
    github_full_name: str | None = None
    created_at: datetime


class RepositoryPermissionSet(BaseModel):
    principal_type: Literal["user", "organization"]
    principal_id: str = Field(min_length=1, max_length=64)
    role: Literal["viewer", "contributor", "admin"]


class RepositoryPermissionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    repository_id: str
    principal_type: str
    principal_id: str
    role: str
    created_at: datetime


class IngestionCreate(BaseModel):
    ref: str | None = Field(default=None, max_length=255)


class InvestigationCreate(BaseModel):
    question: str = Field(min_length=3, max_length=2000)
    intent: Literal["auto", "search", "definition", "callers", "impact"] = "auto"
    commit: str | None = Field(default=None, min_length=7, max_length=64)
    max_evidence: int = Field(default=8, ge=1, le=20)


class IngestionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    repository_id: str
    requested_ref: str | None
    commit_hash: str | None
    state: str
    files_indexed: int
    symbols_indexed: int
    files_reused: int
    files_changed: int
    files_deleted: int
    files_skipped: int = 0
    error: str | None
    created_at: datetime
    completed_at: datetime | None


class BackgroundJobRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    job_type: str
    idempotency_key: str | None
    repository_id: str | None
    ingestion_id: str | None
    state: str
    attempts: int
    max_attempts: int
    locked_by: str | None
    error: str | None
    result_json: str | None
    created_at: datetime
    completed_at: datetime | None


class IndexOutboxRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    ingestion_id: str
    adapter: str
    operation_key: str
    state: str
    attempts: int
    last_error: str | None
    created_at: datetime
    completed_at: datetime | None


class AuditEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    organization_id: str | None
    repository_id: str | None
    actor_id: str | None
    action: str
    resource_type: str
    resource_id: str | None
    commit_hash: str | None
    request_id: str | None
    outcome: str
    metadata_json: str
    created_at: datetime


class SymbolRead(BaseModel):
    repository_id: str | None = None
    id: str
    name: str
    qualified_name: str
    kind: str
    language: str
    path: str
    commit_hash: str
    start_line: int
    end_line: int
    source: str


class RelationshipRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    kind: str
    confidence: str
    start_line: int
    end_line: int
    evidence: str
    target_symbol_id: str | None


class CallerRead(BaseModel):
    caller_symbol_id: str
    name: str
    qualified_name: str
    kind: str
    path: str
    commit_hash: str
    symbol_start_line: int
    symbol_end_line: int
    call_start_line: int
    call_end_line: int
    confidence: str
    evidence: str


class GitHubInstallationCreate(BaseModel):
    installation_id: int = Field(ge=1)
    account_login: str = Field(min_length=1, max_length=255)
    account_type: Literal["Organization", "User"] = "Organization"
    organization_id: str | None = None
    repository_selection: Literal["all", "selected"] = "all"
    permissions: dict[str, str] = Field(default_factory=dict)


class GitHubInstallationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    organization_id: str | None
    installation_id: int
    account_login: str
    account_type: str
    target_type: str
    repository_selection: str
    permissions_json: str
    status: str
    last_synced_at: datetime | None
    created_at: datetime
    updated_at: datetime


class WebhookDeliveryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    delivery_id: str
    event_name: str
    action: str | None
    installation_id: int | None
    repository_full_name: str | None
    signature_valid: bool
    payload_sha256: str
    status: str
    error: str | None
    job_id: str | None
    received_at: datetime
    processed_at: datetime | None


class WebhookSimulatorRequest(BaseModel):
    event_name: Literal[
        "ping",
        "installation",
        "installation_repositories",
        "push",
        "pull_request",
        "issues",
        "release",
    ]
    repository_id: str | None = None
    action: str | None = None
    delivery_id: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class GitHubBranchRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    repository_id: str
    name: str
    head_sha: str
    is_default: bool
    protected: bool
    synced_at: datetime


class GitHubCommitRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    repository_id: str
    sha: str
    author_name: str | None
    author_email: str | None
    message: str
    committed_at: datetime | None
    synced_at: datetime


class GitHubPullRequestRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    repository_id: str
    number: int
    github_pr_id: int | None
    title: str
    body: str
    state: str
    draft: bool
    author_login: str | None
    base_ref: str
    base_sha: str
    head_ref: str
    head_sha: str
    merge_commit_sha: str | None
    html_url: str | None
    changed_files_count: int
    additions: int
    deletions: int
    created_at: datetime
    updated_at: datetime


class GitHubIssueRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    repository_id: str
    number: int
    title: str
    body: str
    state: str
    author_login: str | None
    labels_json: str
    html_url: str | None
    created_at: datetime
    updated_at: datetime


class GitHubReleaseRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    repository_id: str
    tag_name: str
    name: str | None
    body: str
    target_commitish: str | None
    draft: bool
    prerelease: bool
    published_at: datetime | None
    html_url: str | None
    synced_at: datetime


class GitHubOverviewRead(BaseModel):
    repository_id: str
    github_full_name: str | None
    github_installation_id: str | None
    default_branch: str | None
    branches: list[GitHubBranchRead]
    commits: list[GitHubCommitRead]
    pull_requests: list[GitHubPullRequestRead]
    issues: list[GitHubIssueRead]
    releases: list[GitHubReleaseRead]


class ArchitectureRuleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    source_pattern: str = Field(min_length=1, max_length=255)
    forbidden_target_pattern: str = Field(min_length=1, max_length=255)
    severity: Literal["info", "warning", "failure"] = "warning"
    description: str = Field(default="", max_length=1000)


class ArchitectureRuleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    repository_id: str
    name: str
    source_pattern: str
    forbidden_target_pattern: str
    severity: str
    description: str
    is_active: bool
    created_at: datetime


class PRAnalysisCreate(BaseModel):
    pr_number: int | None = Field(default=None, ge=1)
    base_commit: str | None = Field(default=None, min_length=4, max_length=64)
    head_commit: str | None = Field(default=None, min_length=4, max_length=64)
    patch_files: list[dict[str, Any]] | None = None
    publish_check: bool = True


class PRAnalysisRead(BaseModel):
    id: str
    repository_id: str
    pull_request_id: str | None
    pr_number: int | None
    base_commit: str
    head_commit: str
    base_ingestion_id: str | None
    head_ingestion_id: str | None
    risk_score: int
    risk_level: str
    risk_breakdown: list[dict[str, Any]]
    modified_files: list[dict[str, Any]]
    impacted_symbols: list[dict[str, Any]]
    impacted_routes: list[dict[str, Any]]
    recommended_tests: list[dict[str, Any]]
    coverage_gaps: list[dict[str, Any]]
    architecture_violations: list[dict[str, Any]]
    summary_markdown: str
    created_at: datetime


class GitHubCheckRunRead(BaseModel):
    id: str
    repository_id: str
    pr_analysis_id: str | None
    github_check_run_id: int | None
    name: str
    head_sha: str
    status: str
    conclusion: str | None
    title: str
    summary: str
    annotations: list[dict[str, Any]]
    details_url: str | None
    published_to_github: bool
    created_at: datetime
    completed_at: datetime | None


class AIInvestigationCreate(BaseModel):
    question: str = Field(min_length=3, max_length=2000)
    mode: Literal[
        "auto", "bug", "architecture", "tests", "impact", "callers", "definition", "search"
    ] = "auto"
    commit: str | None = Field(default=None, min_length=4, max_length=64)
    provider: Literal["auto", "deterministic", "ollama"] = "auto"
    model: str | None = Field(default=None, max_length=128)
    max_evidence: int = Field(default=8, ge=1, le=20)


class InvestigationCitationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    commit_hash: str
    path: str
    symbol_id: str | None
    qualified_name: str | None
    start_line: int
    end_line: int
    excerpt: str
    is_valid: bool


class AIInvestigationRead(BaseModel):
    id: str
    repository_id: str
    ingestion_id: str
    commit_hash: str
    question: str
    mode: str
    provider_used: str
    model_name: str | None
    status: str
    summary: str
    steps: list[dict[str, Any]]
    verified_facts: list[dict[str, Any]]
    inferences: list[dict[str, Any]]
    hypotheses: list[dict[str, Any]]
    recommended_tests: list[dict[str, Any]]
    limitations: list[str]
    citations: list[InvestigationCitationRead]
    created_at: datetime


class CodeOwnersUpdate(BaseModel):
    content: str | None = Field(default=None, max_length=200000)
    source_path: str = Field(default=".github/CODEOWNERS", max_length=255)


class CodeOwnershipRuleRead(BaseModel):
    id: str
    repository_id: str
    pattern: str
    owners: list[str]
    source_path: str
    line_number: int


class EngineeringAnalyzeRequest(BaseModel):
    base_commit: str | None = Field(default=None, min_length=4, max_length=64)
    target_commit: str | None = Field(default=None, min_length=4, max_length=64)
    max_commits: int = Field(default=100, ge=1, le=500)


class EngineeringSnapshotRead(BaseModel):
    id: str
    repository_id: str
    ingestion_id: str
    commit_hash: str
    hotspots: list[dict[str, Any]]
    tech_debt: list[dict[str, Any]]
    ownership_gaps: list[dict[str, Any]]
    architecture_drift: list[dict[str, Any]]
    contract_changes: list[dict[str, Any]]
    summary: dict[str, Any]
    created_at: datetime


class DependencyItemRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    ecosystem: str
    package_name: str
    version_spec: str
    resolved_version: str | None
    manifest_path: str


class DependencyVulnerabilityRead(BaseModel):
    id: str
    advisory_id: str
    ecosystem: str
    package_name: str
    installed_version: str | None
    fixed_version: str | None
    severity: str
    summary: str
    is_imported: bool
    is_called: bool
    reachability_status: str
    reachability_paths: list[dict[str, Any]]
    created_at: datetime


class SecurityScanRequest(BaseModel):
    commit: str | None = Field(default=None, min_length=4, max_length=64)
    query_osv: bool = True
    explicit_manifests: dict[str, str] | None = None
    explicit_advisories: list[dict[str, Any]] | None = None


class SecurityOverviewRead(BaseModel):
    repository_id: str
    commit_hash: str
    osv_status: str
    dependencies: list[DependencyItemRead]
    vulnerabilities: list[DependencyVulnerabilityRead]
    summary: dict[str, int]


class CICDSyncRequest(BaseModel):
    commit: str | None = Field(default=None, min_length=4, max_length=64)
    explicit_workflows: dict[str, str] | None = None
    explicit_runs: list[dict[str, Any]] | None = None


class CICDIntelligenceRead(BaseModel):
    repository_id: str
    commit_hash: str
    workflows: list[dict[str, Any]]
    runs: list[dict[str, Any]]
    failure_correlations: list[dict[str, Any]]
    flaky_candidates: list[dict[str, Any]]
    targeted_tests: list[dict[str, Any]]
    targeted_commands: list[str]
    workflows_error: str | None = None


class PatchProposalCreate(BaseModel):
    title: str = Field(min_length=3, max_length=255)
    description: str = Field(default="", max_length=4000)
    base_commit: str = Field(min_length=7, max_length=64)
    patch_text: str = Field(min_length=20, max_length=1_000_000)


class PatchProposalRead(BaseModel):
    id: str
    repository_id: str
    ingestion_id: str
    base_commit: str
    title: str
    description: str
    patch_text: str
    status: str
    created_by_user_id: str | None
    created_at: datetime


class PatchRunCreate(BaseModel):
    test_command: list[str] = Field(
        default_factory=lambda: ["python", "-m", "pytest", "-q"],
        min_length=1,
        max_length=16,
    )


class PatchRunRead(BaseModel):
    id: str
    proposal_id: str
    background_job_id: str | None
    test_command: list[str]
    status: str
    stdout: str
    stderr: str
    exit_code: int | None
    error: str | None
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
