"""Policy pack routes."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApiError
from app.db.models.documents import LibraryDocument
from app.db.models.policy import PolicyPack
from app.db.session import get_session
from app.repositories.policy import PolicyRepository, packs_in_force
from app.repositories.temporal import regulatory_today
from app.routers.schemas import PolicyClauseOut, PolicyPackOut

router = APIRouter(tags=["policy"])


@router.get("/policy-packs", response_model=list[PolicyPackOut])
async def list_packs(
    include_archived: bool = False,
    as_of: date | None = None,
    applicable: bool = False,
    session: AsyncSession = Depends(get_session),
) -> list[PolicyPackOut]:
    repo = PolicyRepository(session)
    if applicable:
        day = as_of or regulatory_today()
        packs = list(
            await session.scalars(
                packs_in_force(day).order_by(PolicyPack.name, PolicyPack.version.desc())
            )
        )
    else:
        packs = await repo.list_packs(include_archived=include_archived)
    counts = await repo.clause_counts([p.id for p in packs])
    periods = {
        row.policy_pack_id: (row.effective_from, row.effective_to)
        for row in await session.execute(
            select(
                LibraryDocument.policy_pack_id,
                LibraryDocument.effective_from,
                LibraryDocument.effective_to,
            ).where(LibraryDocument.policy_pack_id.in_([p.id for p in packs]))
        )
    }
    return [
        PolicyPackOut(
            id=p.id,
            name=p.name,
            version=p.version,
            description=p.description,
            is_synthetic=p.is_synthetic,
            clause_count=counts.get(p.id, 0),
            created_at=p.created_at,
            effective_from=periods.get(p.id, (None, None))[0],
            effective_to=periods.get(p.id, (None, None))[1],
        )
        for p in packs
    ]


@router.get("/policy-packs/{pack_id}/clauses", response_model=list[PolicyClauseOut])
async def list_clauses(
    pack_id: int,
    session: AsyncSession = Depends(get_session),
    number: str | None = Query(None, min_length=1, max_length=32),
) -> list[PolicyClauseOut]:
    repo = PolicyRepository(session)
    if await repo.get_pack(pack_id) is None:
        raise ApiError(404, "policy_pack_not_found", f"No policy pack with id {pack_id}.")
    return [
        PolicyClauseOut(
            id=c.id,
            clause_number=c.clause_number,
            heading=c.heading,
            heading_path=c.heading_path,
            text=c.text,
            char_start=c.char_start,
            char_end=c.char_end,
        )
        for c in await repo.list_clauses(
            pack_id, number=number.strip() if number is not None else None
        )
    ]
