from typing import Any, Literal

from pydantic import BaseModel, Field

MemoryCategory = Literal[
    "identity",
    "education",
    "career",
    "skills",
    "communication_style",
    "preferences",
    "projects",
    "business",
    "technical_environment",
    "financial_context",
    "goals",
    "historical_context",
    "restricted_sensitive",
]

MemoryClassification = Literal[
    "FACT",
    "PREFERENCE",
    "GOAL",
    "PROJECT",
    "HISTORICAL",
    "INFERENCE",
    "UNKNOWN",
]

MemoryScope = Literal["personal", "project", "interaction"]

MemoryStatus = Literal[
    "active",
    "needs_confirmation",
    "superseded",
    "archived",
    "excluded",
]

VerificationState = Literal[
    "USER_CONFIRMED",
    "SOURCE_SUPPORTED",
    "INFERRED",
    "UNVERIFIED",
    "CONFLICTED",
    "OUTDATED",
]

MemorySensitivity = Literal["public", "personal", "private", "restricted"]

ALL_MEMORY_CATEGORIES: tuple[MemoryCategory, ...] = (
    "identity",
    "education",
    "career",
    "skills",
    "communication_style",
    "preferences",
    "projects",
    "business",
    "technical_environment",
    "financial_context",
    "goals",
    "historical_context",
    "restricted_sensitive",
)


class MemoryRelation(BaseModel):
    relation_type: str = Field(..., min_length=1, max_length=60)
    target_id: str = Field(..., min_length=1, max_length=120)
    note: str = Field(default="", max_length=200)


class MemoryRecord(BaseModel):
    memory_id: str = Field(..., min_length=1, max_length=120)
    memory_scope: MemoryScope = Field(default="personal")
    category: MemoryCategory
    classification: MemoryClassification
    title: str = Field(..., min_length=1, max_length=200)
    content: str = Field(..., min_length=1, max_length=4000)
    source: str = Field(default="unknown", max_length=200)
    source_reference: str | None = Field(default=None, max_length=500)
    evidence_quote: str | None = Field(default=None, max_length=2000)
    verification_state: VerificationState = "UNVERIFIED"
    created_at: str
    last_confirmed_at: str | None = None
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    status: MemoryStatus = Field(default="needs_confirmation")
    sensitivity: MemorySensitivity = Field(default="personal")
    expiration_or_review_date: str | None = None
    tags: list[str] = Field(default_factory=list)
    project_name: str | None = None
    relations: list[MemoryRelation] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class RetrievalHit(BaseModel):
    record: MemoryRecord
    score: float
    matched_via: str
