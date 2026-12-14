"""Search SQL: dense (pgvector cosine) and lexical (tsvector) over chunks.

All retrieval SQL lives here — the ai/ layer composes and ranks, but never
writes SQL. Both retrievers apply the *same* metadata and temporal filters, so
fusion compares like with like.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import ColumnElement, Select, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.corpus import Chunk, Circular, Supersession
from app.db.models.documents import LibraryDocument
from app.repositories.temporal import circular_exclusion, regulatory_today


@dataclass
class SearchFilters:
    """Metadata and point-in-time filters shared by both retrievers."""

    as_of: date | None = None
    department: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    doc_type: str | None = None
    include_out_of_force: bool = False
    circular_id: int | None = None
    shareable_only: bool = False


def shareable_document() -> ColumnElement[bool]:
    return (LibraryDocument.classification == "synthetic") | (
        (LibraryDocument.classification == "public")
        & (LibraryDocument.kind == "circular")
        & LibraryDocument.reviewed_metadata["source_url"].astext.is_not(None)
    )


def shareable_circular() -> ColumnElement[bool]:
    uploaded = exists().where(LibraryDocument.circular_id == Circular.id)
    approved = exists().where(
        LibraryDocument.circular_id == Circular.id,
        shareable_document(),
        LibraryDocument.status == "ready",
    )
    return approved | (~uploaded & Circular.source_url.startswith("synthetic://"))


def apply_filters(stmt: Select, filters: SearchFilters) -> Select:
    """Attach metadata + temporal predicates to a chunk query."""
    conditions: list[ColumnElement[bool]] = [
        circular_exclusion(
            filters.as_of or regulatory_today(),
            allow_unknown_issue=filters.as_of is None,
            include_out_of_force=filters.include_out_of_force,
        ).is_(None),
    ]
    if filters.shareable_only:
        conditions.append(shareable_circular())
    if filters.department:
        conditions.append(Circular.department == filters.department)
    if filters.doc_type:
        conditions.append(Circular.doc_type == filters.doc_type)
    if filters.circular_id is not None:
        conditions.append(Circular.id == filters.circular_id)
    if filters.date_from:
        conditions.append(Circular.issue_date >= filters.date_from)
    if filters.date_to:
        conditions.append(Circular.issue_date <= filters.date_to)
    return stmt.where(*conditions)


class SearchRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def exact_circular_chunks(
        self, number: str, filters: SearchFilters, limit: int
    ) -> list[Chunk] | None:
        """Return eligible passages for a known circular number, in source order."""
        if not 0 < len(number) <= 255:
            return None
        candidates = select(Circular.id).where(
            Circular.circular_number.in_((number, number.upper()))
        )
        if filters.shareable_only:
            candidates = candidates.where(shareable_circular())
        ids = (await self.session.scalars(candidates)).all()
        if not ids:
            return None
        stmt = (
            select(Chunk)
            .join(Circular, Circular.id == Chunk.circular_id)
            .where(Circular.id.in_(ids))
        )
        stmt = apply_filters(stmt, filters).order_by(Chunk.order_index, Chunk.id).limit(limit)
        return list((await self.session.scalars(stmt)).all())

    async def library_revision(self) -> tuple[datetime | None, int | None, int | None]:
        row = (
            await self.session.execute(
                select(
                    func.greatest(
                        func.max(LibraryDocument.indexed_at),
                        func.max(LibraryDocument.archived_at),
                        func.max(LibraryDocument.corrected_at),
                    ),
                    select(func.max(Circular.id)).scalar_subquery(),
                    select(func.max(Supersession.id)).scalar_subquery(),
                )
            )
        ).one()
        return row[0], row[1], row[2]

    async def dense(
        self, embedding: list[float], filters: SearchFilters, limit: int
    ) -> list[tuple[int, float]]:
        """Cosine nearest neighbours. Returns (chunk_id, similarity) best first."""
        distance = Chunk.embedding.cosine_distance(embedding)
        stmt = (
            select(Chunk.id, distance.label("distance"))
            .join(Circular, Circular.id == Chunk.circular_id)
            .where(Chunk.embedding.is_not(None))
        )
        stmt = apply_filters(stmt, filters).order_by(distance).limit(limit)
        rows = (await self.session.execute(stmt)).all()
        # pgvector returns cosine *distance*; similarity is 1 - distance.
        return [(int(r[0]), 1.0 - float(r[1])) for r in rows]

    async def lexical(
        self, query: str, filters: SearchFilters, limit: int
    ) -> list[tuple[int, float]]:
        """Postgres full-text ranking with ts_rank_cd."""
        tsquery = func.websearch_to_tsquery("english", query)
        rank = func.ts_rank_cd(Chunk.tsv, tsquery)
        stmt = (
            select(Chunk.id, rank.label("rank"))
            .join(Circular, Circular.id == Chunk.circular_id)
            .where(Chunk.tsv.op("@@")(tsquery))
        )
        stmt = apply_filters(stmt, filters).order_by(rank.desc()).limit(limit)
        rows = (await self.session.execute(stmt)).all()
        return [(int(r[0]), float(r[1])) for r in rows]

    async def excluded_by_temporal_filter(self, chunk_ids: list[int], as_of: date) -> list[int]:
        """Which of these chunks the as_of filter would remove.

        Used to populate the UI banner for sources that would have ranked.
        """
        if not chunk_ids or as_of is None:
            return []
        stmt = (
            select(Chunk.id)
            .join(Circular, Circular.id == Chunk.circular_id)
            .where(
                Chunk.id.in_(chunk_ids),
                circular_exclusion(as_of).is_not(None),
            )
        )
        return [int(r[0]) for r in (await self.session.execute(stmt)).all()]
