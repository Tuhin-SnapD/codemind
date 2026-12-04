from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class RepositoryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    source_type: Literal["github", "local"]
    source: str = Field(min_length=1, max_length=2048)


class RepositoryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    source_type: str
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
    error: str | None
    created_at: datetime
    completed_at: datetime | None


class SymbolRead(BaseModel):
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
