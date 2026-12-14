"""Policy pack and clause persistence."""

from __future__ import annotations

import re
from datetime import date

from sqlalchemy import Select, func, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, load_only

from app.db.models.documents import LibraryDocument, archived_policy, inactive_policy_revision
from app.db.models.policy import PolicyClause, PolicyPack

_CLAUSE_REFERENCE = re.compile(
    r"(?:\b(?:clause|section|paragraph)\s+|§\s*)([A-Za-z]*\.?\d+(?:\.[0-9A-Za-z]+)*"
    r"(?:\s*\([0-9A-Za-z]+\))?)",
    re.IGNORECASE,
)


def clause_references(text: str) -> set[str]:
    return {number.replace(" ", "").upper() for number in _CLAUSE_REFERENCE.findall(text)}


def packs_in_force(day: date) -> Select[tuple[PolicyPack]]:
    """The manuals an assessment or a question may rely on for this date."""
    return (
        select(PolicyPack)
        .outerjoin(LibraryDocument, LibraryDocument.policy_pack_id == PolicyPack.id)
        .where(
            or_(LibraryDocument.id.is_(None), LibraryDocument.status.in_(("ready", "partial"))),
            or_(LibraryDocument.effective_from.is_(None), LibraryDocument.effective_from <= day),
            or_(LibraryDocument.effective_to.is_(None), LibraryDocument.effective_to > day),
            ~inactive_policy_revision(PolicyPack.id, day),
        )
    )


class PolicyRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add_pack(self, pack: PolicyPack) -> PolicyPack:
        self.session.add(pack)
        await self.session.flush()
        return pack

    async def get_pack(self, pack_id: int) -> PolicyPack | None:
        return await self.session.get(PolicyPack, pack_id)

    async def get_pack_by_name(self, name: str, version: str) -> PolicyPack | None:
        stmt = select(PolicyPack).where(PolicyPack.name == name, PolicyPack.version == version)
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def get_many_packs(self, pack_ids: list[int]) -> dict[int, PolicyPack]:
        if not pack_ids:
            return {}
        stmt = select(PolicyPack).where(PolicyPack.id.in_(pack_ids))
        return {p.id: p for p in (await self.session.execute(stmt)).scalars()}

    async def clause_counts(self, pack_ids: list[int]) -> dict[int, int]:
        if not pack_ids:
            return {}
        stmt = (
            select(PolicyClause.policy_pack_id, func.count(PolicyClause.id))
            .where(PolicyClause.policy_pack_id.in_(pack_ids))
            .group_by(PolicyClause.policy_pack_id)
        )
        return {int(pid): int(n) for pid, n in (await self.session.execute(stmt)).all()}

    async def approved_predecessors(self, pack_ids: tuple[int, ...], day: date) -> tuple[int, ...]:
        """Pin direct, approved and historically dated versions separately."""
        previous = aliased(LibraryDocument)
        current = LibraryDocument
        stmt = (
            select(previous.policy_pack_id)
            .join(current, current.previous_policy_pack_id == previous.policy_pack_id)
            .where(
                current.policy_pack_id.in_(pack_ids),
                current.kind == "policy",
                current.status == "ready",
                current.effective_from <= day,
                previous.kind == "policy",
                previous.status == "ready",
                previous.classification == "synthetic",
                previous.effective_from < current.effective_from,
            )
            .distinct()
            .order_by(previous.policy_pack_id)
        )
        return tuple(value for value in await self.session.scalars(stmt) if value is not None)

    async def list_packs(self, *, include_archived: bool = False) -> list[PolicyPack]:
        stmt = select(PolicyPack).order_by(PolicyPack.name, PolicyPack.version)
        if not include_archived:
            stmt = stmt.where(~archived_policy(PolicyPack.id))
        return list((await self.session.execute(stmt)).scalars())

    async def add_clauses(self, clauses: list[PolicyClause]) -> list[PolicyClause]:
        self.session.add_all(clauses)
        await self.session.flush()
        return clauses

    async def get_clause(self, clause_id: int) -> PolicyClause | None:
        return await self.session.get(PolicyClause, clause_id)

    async def get_many_clauses(self, clause_ids: list[int]) -> list[PolicyClause]:
        if not clause_ids:
            return []
        stmt = select(PolicyClause).where(PolicyClause.id.in_(clause_ids))
        return list((await self.session.execute(stmt)).scalars())

    async def list_clauses(self, pack_id: int, *, number: str | None = None) -> list[PolicyClause]:
        stmt = (
            select(PolicyClause)
            .where(PolicyClause.policy_pack_id == pack_id)
            .order_by(PolicyClause.order_index)
        )
        if number is not None:
            stmt = stmt.where(PolicyClause.clause_number == number)
        return list((await self.session.execute(stmt)).scalars())

    async def candidate_clause_ids(
        self, pack_ids: tuple[int, ...], query: str, embedding: list[float] | None, limit: int = 64
    ) -> dict[str, list[int]]:
        """Score lexical and vector matches across selected versions before limiting."""
        clause = PolicyClause
        scoped = select(clause.id).where(clause.policy_pack_id.in_(pack_ids))
        dense = []
        if embedding is not None:
            dense = list(
                await self.session.scalars(
                    scoped.where(clause.embedding.is_not(None))
                    # Use exact cosine order within selected packs. Approximate
                    # indexes may discard rows before filtering.
                    .order_by(clause.embedding.cosine_distance(embedding) + 0, clause.id)
                    .limit(limit)
                )
            )
        # OR lets one material condition or actor surface evidence even if the
        # source words the rest of the obligation differently.
        terms = dict.fromkeys(re.findall(r"\b\w+\b", query.casefold()))
        lexical_query = func.websearch_to_tsquery("english", " OR ".join(terms))
        lexical = await self.session.scalars(
            scoped.where(clause.tsv.op("@@")(lexical_query))
            .order_by(func.ts_rank_cd(clause.tsv, lexical_query).desc(), clause.id)
            .limit(limit)
        )
        result = {"dense": dense, "lexical": list(lexical)}
        if refs := clause_references(query):
            exact = await self.session.scalars(
                scoped.where(func.upper(clause.clause_number).in_(refs))
                .order_by(clause.id)
                .limit(limit)
            )
            result["exact_reference"] = list(exact)
        return result

    async def evidence_clauses(
        self,
        pack_ids: tuple[int, ...],
        *,
        clause_ids: list[int] | None = None,
        positions: set[tuple[int, int]] | None = None,
        references: set[tuple[int, str]] | None = None,
    ) -> list[PolicyClause]:
        stmt = (
            select(PolicyClause)
            .where(PolicyClause.policy_pack_id.in_(pack_ids))
            .order_by(PolicyClause.policy_pack_id, PolicyClause.order_index, PolicyClause.id)
            .options(
                load_only(
                    PolicyClause.id,
                    PolicyClause.policy_pack_id,
                    PolicyClause.order_index,
                    PolicyClause.heading_path,
                    PolicyClause.clause_number,
                    PolicyClause.text,
                    PolicyClause.char_start,
                )
            )
        )
        if clause_ids is not None:
            stmt = stmt.where(PolicyClause.id.in_(clause_ids))
        if positions is not None or references is not None:
            stmt = stmt.where(
                or_(
                    tuple_(PolicyClause.policy_pack_id, PolicyClause.order_index).in_(
                        positions or ()
                    ),
                    tuple_(PolicyClause.policy_pack_id, func.upper(PolicyClause.clause_number)).in_(
                        references or ()
                    ),
                )
            )
        return list((await self.session.execute(stmt)).scalars())

    async def count_clauses(self, pack_id: int) -> int:
        stmt = select(func.count(PolicyClause.id)).where(PolicyClause.policy_pack_id == pack_id)
        return int((await self.session.execute(stmt)).scalar_one())
