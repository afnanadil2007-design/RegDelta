"""Policy shortlisting and context use pinned scope and original offsets."""

from contextlib import asynccontextmanager
from datetime import date

import pytest

from app.ai.graph import nodes
from app.ai.graph.nodes import RankedClause, _policy_context
from app.db.models.documents import LibraryDocument
from app.db.models.policy import PolicyClause, PolicyPack
from app.repositories.policy import PolicyRepository


@pytest.mark.asyncio
async def test_candidates_and_cross_references_stay_within_selected_packs(
    session, monkeypatch
) -> None:
    repo = PolicyRepository(session)
    active = await repo.add_pack(PolicyPack(name="Operations", version="2"))
    second = await repo.add_pack(PolicyPack(name="Retention", version="1"))
    historical = await repo.add_pack(PolicyPack(name="Operations", version="1"))

    def clause(pack, number, order, text, heading="Reporting", char_start=100, vector=None):
        return PolicyClause(
            policy_pack_id=pack.id,
            clause_number=number,
            order_index=order,
            heading_path=heading,
            text=text,
            char_start=char_start,
            char_end=char_start + len(text),
            embedding=vector,
        )

    query_vector = [1.0, *([0.0] * 383)]
    anchor, neighbour, referral, other_pack, past = await repo.add_clauses(
        [
            clause(active, "2.1", 1, "Submit the report per section 5.2.", vector=query_vector),
            clause(active, "2.2", 2, "Do not use the rule in simulation.", char_start=140),
            clause(active, "5.2", 8, "Use the production form.", "Forms", char_start=800),
            clause(second, "2.1", 1, "Retain the report.", vector=query_vector),
            clause(historical, "2.1", 1, "Submit the report.", vector=query_vector),
        ]
    )
    scope = (active.id, second.id)
    hits = await repo.candidate_clause_ids(
        scope, "Submit the report under section 2.1", query_vector
    )
    assert hits["dense"] == [anchor.id, other_pack.id]
    assert hits["exact_reference"] == [anchor.id, other_pack.id]
    assert past.id not in hits["lexical"]

    @asynccontextmanager
    async def shared_session():
        yield session

    monkeypatch.setattr(nodes, "get_sessionmaker", lambda: shared_session)
    selected = RankedClause(
        anchor.id,
        anchor.clause_number,
        anchor.text,
        anchor.char_start,
        0.9,
        active.id,
        1,
        "Reporting",
    )
    context = await _policy_context(scope, [selected])
    assert [(row.id, row.char_start, row.expansion_reason) for row in context] == [
        (neighbour.id, 140, "adjacent_same_section"),
        (referral.id, 800, "explicit_reference"),
    ]


@pytest.mark.asyncio
async def test_previous_policy_scope_requires_issued_ready_consented_pdf(session) -> None:
    repo = PolicyRepository(session)
    old = await repo.add_pack(PolicyPack(name="Operations", version="1"))
    current = await repo.add_pack(PolicyPack(name="Operations", version="2"))
    older = LibraryDocument(
        kind="policy",
        filename="fictional-v1.pdf",
        sha256="1" * 64,
        parser_version="test",
        classification="synthetic",
        status="ready",
        pages=[],
        warnings=[],
        page_count=1,
        policy_pack_id=old.id,
        effective_from=date(2026, 7, 1),
    )
    newer = LibraryDocument(
        kind="policy",
        filename="fictional-v2.pdf",
        sha256="2" * 64,
        parser_version="test",
        classification="synthetic",
        status="ready",
        pages=[],
        warnings=[],
        page_count=1,
        policy_pack_id=current.id,
        previous_policy_pack_id=old.id,
        effective_from=date(2026, 9, 15),
    )
    session.add_all([older, newer])
    await session.flush()

    assert await repo.approved_predecessors((current.id,), date(2026, 9, 14)) == ()
    assert await repo.approved_predecessors((current.id,), date(2026, 9, 15)) == (old.id,)
    older.classification = "private"
    await session.flush()
    assert await repo.approved_predecessors((current.id,), date(2026, 9, 15)) == ()
