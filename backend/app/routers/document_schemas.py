"""OpenAPI contract for reviewing and indexing a local PDF."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal, Self
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator, model_validator

from app.ai.extraction.metadata import suggest_metadata

DocumentKind = Literal["circular", "policy"]
DocumentStatus = Literal["review", "indexing", "ready", "partial", "failed", "archived", "canceled"]


class DocumentCorrection(BaseModel):
    """The details a person may change after a document is indexed."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, str_min_length=1)

    title: str = Field(max_length=255)
    circular_number: str | None = Field(default=None, max_length=255)
    regulator: str | None = Field(default=None, max_length=120)
    issue_date: date | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    department: str | None = Field(default=None, max_length=64)
    scope: str | None = Field(default=None, max_length=500)
    source_url: str | None = Field(default=None, max_length=500)
    organization: str | None = Field(default=None, max_length=160)
    review_date: date | None = None

    @field_validator("*", mode="before")
    @classmethod
    def no_control_characters(cls, value: object) -> object:
        if isinstance(value, str) and any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise ValueError("Control characters are not allowed.")
        return value

    @field_validator("source_url")
    @classmethod
    def official_source(cls, value: str | None) -> str | None:
        if value:
            url = urlsplit(value)
            if (
                url.scheme != "https"
                or url.netloc.lower() not in {"sebi.gov.in", "www.sebi.gov.in"}
                or "\\" in value
            ):
                raise ValueError("Use an official SEBI HTTPS URL or leave the field blank.")
        return value

    @model_validator(mode="after")
    def ordered_dates(self) -> Self:
        if self.effective_from and self.effective_to and self.effective_to <= self.effective_from:
            raise ValueError("The exclusive end date must come after the effective date.")
        return self


class DocumentReview(DocumentCorrection):
    """Everything confirmed before a draft is indexed."""

    version: str | None = Field(default=None, max_length=32)
    previous_id: UUID | None = None
    previous_circular_id: int | None = Field(default=None, ge=1)
    previous_policy_pack_id: int | None = Field(default=None, ge=1)
    accept_partial: bool = False

    @model_validator(mode="after")
    def one_predecessor(self) -> Self:
        if (
            sum(
                x is not None
                for x in (self.previous_id, self.previous_circular_id, self.previous_policy_pack_id)
            )
            > 1
        ):
            raise ValueError("Select one previous source version.")
        return self


class DocumentPage(BaseModel):
    page_number: int
    text: str


class CorrectionRecord(BaseModel):
    at: datetime
    # Field name to [previous value, new value].
    changed: dict[str, list[str | int | None]]


class DocumentSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: UUID
    kind: DocumentKind
    filename: str
    sha256: str
    content_sha256: str | None
    parser_version: str
    embedding_revision: str | None
    classification: Literal["private", "synthetic", "public"]
    status: DocumentStatus
    metadata: DocumentReview | None = Field(validation_alias="reviewed_metadata")
    error: str | None
    warnings: list[str]
    page_count: int
    item_count: int
    circular_id: int | None
    policy_pack_id: int | None
    previous_id: UUID | None
    previous_circular_id: int | None
    circular_version_number: int | None
    previous_policy_pack_id: int | None
    effective_from: date | None
    effective_to: date | None
    indexed_at: datetime | None
    archived_at: datetime | None
    created_at: datetime
    corrections: list[CorrectionRecord]


class DocumentDetail(DocumentSummary):
    pages: list[DocumentPage]

    @computed_field
    @property
    def suggestions(self) -> dict[str, str]:
        """Candidate metadata from the first page's cover block; never stored unconfirmed."""
        return suggest_metadata(self.pages[0].text, self.kind) if self.pages else {}


class DocumentList(BaseModel):
    items: list[DocumentSummary]
    total: int


class DocumentRetention(BaseModel):
    archive_allowed: bool
    delete_allowed: bool
    assessments: int
    reports: int
    reason: str


class DocumentDeleteConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
