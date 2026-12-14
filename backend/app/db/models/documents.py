"""Uploaded originals, their review and indexing state, and pinned source IDs."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    Date,
    DateTime,
    ForeignKey,
    LargeBinary,
    String,
    UniqueConstraint,
    exists,
    func,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import InstrumentedAttribute, Mapped, aliased, column_property, mapped_column
from sqlalchemy.sql.selectable import Exists

from app.db.base import Base
from app.db.models.corpus import Circular


class LibraryDocument(Base):
    __tablename__ = "library_documents"
    __table_args__ = (
        UniqueConstraint("kind", "sha256", name="uq_library_document_digest"),
        UniqueConstraint("previous_circular_id", name="uq_library_documents_previous_circular_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    kind: Mapped[str] = mapped_column(String(16))
    filename: Mapped[str] = mapped_column(String(180))
    sha256: Mapped[str] = mapped_column(String(64))
    content_sha256: Mapped[str | None] = mapped_column(String(64))
    parser_version: Mapped[str] = mapped_column(String(64))
    embedding_revision: Mapped[str | None] = mapped_column(String(64))
    classification: Mapped[str] = mapped_column(String(16), default="private")
    status: Mapped[str] = mapped_column(String(16))
    raw_pdf: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    pages: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    warnings: Mapped[list[str]] = mapped_column(JSONB)
    reviewed_metadata: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    error: Mapped[str | None] = mapped_column(String(255))
    page_count: Mapped[int]
    item_count: Mapped[int] = mapped_column(default=0)
    # What a person changed after indexing: [{"at": iso, "changed": {field: [old, new]}}].
    corrections: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    corrected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    circular_id: Mapped[int | None] = mapped_column(
        ForeignKey("circulars.id", ondelete="RESTRICT"), unique=True
    )
    circular_version_number: Mapped[int | None] = column_property(
        select(Circular.source_version_number)
        .where(Circular.id == circular_id)
        .correlate_except(Circular)
        .scalar_subquery(),
        expire_on_flush=False,
    )
    policy_pack_id: Mapped[int | None] = mapped_column(
        ForeignKey("policy_packs.id", ondelete="RESTRICT"), unique=True
    )
    previous_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("library_documents.id", ondelete="RESTRICT")
    )
    previous_policy_pack_id: Mapped[int | None] = mapped_column(
        ForeignKey("policy_packs.id", ondelete="RESTRICT"), index=True
    )
    previous_circular_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "circulars.id", name="fk_library_documents_previous_circular_id", ondelete="RESTRICT"
        )
    )
    effective_from: Mapped[date | None] = mapped_column(Date)
    effective_to: Mapped[date | None] = mapped_column(Date)
    attempt: Mapped[UUID | None]
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


def archived_circular(circular_id: InstrumentedAttribute[int] | int) -> Exists:
    return exists().where(
        LibraryDocument.circular_id == circular_id, LibraryDocument.status == "archived"
    )


def archived_policy(policy_pack_id: InstrumentedAttribute[int] | int) -> Exists:
    return exists().where(
        LibraryDocument.policy_pack_id == policy_pack_id, LibraryDocument.status == "archived"
    )


def inactive_circular_revision(
    circular_id: InstrumentedAttribute[int] | int, as_of: date
) -> Exists:
    """A reviewed, issued successor closes the older version's applicability."""
    successor = aliased(LibraryDocument)
    issuer = aliased(Circular)
    return exists(
        select(1)
        .select_from(successor)
        .join(issuer, issuer.id == successor.circular_id)
        .where(
            successor.previous_circular_id == circular_id,
            successor.effective_from <= as_of,
            issuer.issue_date <= as_of,
        )
    )


def inactive_policy_revision(
    policy_pack_id: InstrumentedAttribute[int] | int, as_of: date
) -> Exists:
    """Dated descendants close earlier periods, even through an undated revision."""
    chain = (
        select(
            LibraryDocument.previous_policy_pack_id.label("previous"),
            LibraryDocument.policy_pack_id.label("current"),
            LibraryDocument.effective_from,
        )
        .where(LibraryDocument.previous_policy_pack_id.is_not(None))
        .cte("policy_revision_chain", recursive=True)
    )
    successor = aliased(LibraryDocument)
    descendants = chain.union(
        select(chain.c.previous, successor.policy_pack_id, successor.effective_from).where(
            successor.previous_policy_pack_id == chain.c.current
        )
    )
    return exists().where(
        descendants.c.previous == policy_pack_id, descendants.c.effective_from <= as_of
    )
