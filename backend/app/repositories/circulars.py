"""Circular, paragraph, and chunk persistence.

All SQL touching the corpus lives here. Callers pass plain values; repositories
own statement construction and are the only place raw SQL may appear.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import Select, exists, func, or_, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.corpus import Chunk, Circular, Paragraph
from app.db.models.documents import LibraryDocument, archived_circular, inactive_circular_revision
from app.db.models.enums import ExtractionMethod
from app.repositories.temporal import regulatory_today


class CircularRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add(self, circular: Circular) -> Circular:
        self.session.add(circular)
        await self.session.flush()
        return circular

    async def get(self, circular_id: int) -> Circular | None:
        return await self.session.get(Circular, circular_id)

    async def lock_corpus_writes(self) -> None:
        """Serialize file ingest and source publication before the identity check."""
        await self.session.execute(select(func.pg_advisory_xact_lock(837839482)))

    async def get_by_number(
        self, circular_number: str, *, include_history: bool = False
    ) -> Circular | None:
        stmt = select(Circular).where(Circular.circular_number == circular_number)
        if not include_history:
            today = regulatory_today()
            stmt = stmt.where(
                or_(Circular.issue_date.is_(None), Circular.issue_date <= today),
                ~archived_circular(Circular.id),
                ~inactive_circular_revision(Circular.id, today),
                ~exists().where(
                    LibraryDocument.circular_id == Circular.id,
                    or_(
                        LibraryDocument.effective_from > today,
                        LibraryDocument.effective_to <= today,
                    ),
                ),
            )
        return await self.session.scalar(
            stmt.order_by(Circular.source_version_number.desc()).limit(1)
        )

    async def get_by_checksum(self, checksum: str) -> Circular | None:
        """Used to make re-ingestion idempotent."""
        stmt = select(Circular).where(Circular.checksum == checksum)
        return (await self.session.execute(stmt)).scalar_one_or_none()

    # Named `list_circulars`, not `list`: a method named `list` shadows the
    # builtin inside the class body and breaks later `list[...]` annotations.
    async def list_circulars(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        query: str | None = None,
        department: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        include_archived: bool = False,
    ) -> list[Circular]:
        stmt = self._filtered(select(Circular), query, department, date_from, date_to)
        if not include_archived:
            stmt = stmt.where(~archived_circular(Circular.id))
        stmt = stmt.order_by(Circular.issue_date.desc().nullslast(), Circular.id.desc())
        return list((await self.session.execute(stmt.limit(limit).offset(offset))).scalars())

    async def count_matching(
        self,
        *,
        query: str | None = None,
        department: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        include_archived: bool = False,
    ) -> int:
        stmt = self._filtered(
            select(func.count(Circular.id)), query, department, date_from, date_to
        )
        if not include_archived:
            stmt = stmt.where(~archived_circular(Circular.id))
        return int((await self.session.execute(stmt)).scalar_one())

    @staticmethod
    def _filtered(
        stmt: Select[Any],
        query: str | None,
        department: str | None,
        date_from: date | None,
        date_to: date | None,
    ) -> Select[Any]:
        """Metadata filters for the circular list. ``query`` matches number or title."""
        if query:
            pattern = f"%{_escape_like(query.strip())}%"
            stmt = stmt.where(
                Circular.circular_number.ilike(pattern, escape="\\")
                | Circular.title.ilike(pattern, escape="\\")
            )
        if department:
            stmt = stmt.where(Circular.department == department)
        if date_from:
            stmt = stmt.where(Circular.issue_date >= date_from)
        if date_to:
            stmt = stmt.where(Circular.issue_date <= date_to)
        return stmt

    async def count(self) -> int:
        return int((await self.session.execute(select(func.count(Circular.id)))).scalar_one())

    async def departments(self) -> list[str]:
        """Distinct departments, for the metadata filter dropdown."""
        stmt = (
            select(Circular.department)
            .where(Circular.department.is_not(None), ~archived_circular(Circular.id))
            .distinct()
            .order_by(Circular.department)
        )
        return [d for d in (await self.session.execute(stmt)).scalars() if d]

    async def summaries(
        self, ids: list[int], *, include_archived: bool = True
    ) -> dict[int, tuple[str, str, date | None]]:
        """Number, title, and issue date per id — one query, for hydrating hits."""
        if not ids:
            return {}
        stmt = select(
            Circular.id, Circular.circular_number, Circular.title, Circular.issue_date
        ).where(Circular.id.in_(ids))
        if not include_archived:
            stmt = stmt.where(~archived_circular(Circular.id))
        rows = (await self.session.execute(stmt)).all()
        return {int(r[0]): (r[1], r[2], r[3]) for r in rows}

    async def schema_revision(self) -> str | None:
        """The Alembic revision the database is at, or None if unmigrated."""
        try:
            row = await self.session.execute(text("SELECT version_num FROM alembic_version"))
        except SQLAlchemyError:
            await self.session.rollback()
            return None
        return row.scalar_one_or_none()

    async def ping(self) -> bool:
        """Cheapest possible round-trip, for the health endpoint."""
        try:
            await self.session.execute(select(1))
        except SQLAlchemyError:
            return False
        return True


class ParagraphRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add_all(self, paragraphs: list[Paragraph]) -> list[Paragraph]:
        self.session.add_all(paragraphs)
        await self.session.flush()
        return paragraphs

    async def get(self, paragraph_id: int) -> Paragraph | None:
        return await self.session.get(Paragraph, paragraph_id)

    async def list_for_circular(self, circular_id: int) -> list[Paragraph]:
        stmt = (
            select(Paragraph)
            .where(Paragraph.circular_id == circular_id)
            .order_by(Paragraph.order_index)
        )
        return list((await self.session.execute(stmt)).scalars())

    async def vision_page_fraction(self) -> float:
        """Fraction of paragraphs that took the vision path — an ingestion KPI."""
        total = (await self.session.execute(select(func.count(Paragraph.id)))).scalar_one()
        if not total:
            return 0.0
        vision = (
            await self.session.execute(
                select(func.count(Paragraph.id)).where(
                    Paragraph.extraction_method == ExtractionMethod.VISION
                )
            )
        ).scalar_one()
        return float(vision) / float(total)


class ChunkRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add_all(self, chunks: list[Chunk]) -> list[Chunk]:
        self.session.add_all(chunks)
        await self.session.flush()
        return chunks

    async def get(self, chunk_id: int) -> Chunk | None:
        return await self.session.get(Chunk, chunk_id)

    async def get_many(self, chunk_ids: list[int]) -> list[Chunk]:
        if not chunk_ids:
            return []
        stmt = select(Chunk).where(Chunk.id.in_(chunk_ids))
        return list((await self.session.execute(stmt)).scalars())

    async def list_for_circular(self, circular_id: int) -> list[Chunk]:
        stmt = select(Chunk).where(Chunk.circular_id == circular_id).order_by(Chunk.order_index)
        return list((await self.session.execute(stmt)).scalars())

    async def count(self) -> int:
        return int((await self.session.execute(select(func.count(Chunk.id)))).scalar_one())


def _escape_like(text: str) -> str:
    """Make user text literal inside a LIKE pattern."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
