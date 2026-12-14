"""Regression cases for temporal evidence eligibility against PostgreSQL."""

from datetime import date
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.corpus import Chunk, Circular, Paragraph, Supersession
from app.db.models.documents import LibraryDocument
from app.db.models.enums import SupersessionType
from app.db.models.policy import PolicyPack
from app.db.session import get_session
from app.main import create_app
from app.repositories.citations import SupersessionRepository
from app.repositories.search import SearchFilters, SearchRepository
from app.repositories.temporal import circular_exclusion_reason, regulatory_today
from app.routers.circulars import router
from app.services.citation_graph import GraphReport, build_graph_for_circular

_TEXT = "Brokers must send zircon notices."


async def _source(
    session: AsyncSession, key: str, issued: date | None, text: str = _TEXT
) -> tuple[Circular, Paragraph, Chunk]:
    circular = Circular(
        circular_number=f"RD-TEMPORAL/{key}", title=key, issue_date=issued, full_text=text
    )
    session.add(circular)
    await session.flush()
    paragraph = Paragraph(
        circular_id=circular.id, order_index=0, text=text, char_start=0, char_end=len(text)
    )
    session.add(paragraph)
    await session.flush()
    chunk = Chunk(
        circular_id=circular.id,
        order_index=0,
        paragraph_ids=[paragraph.id],
        text=text,
        char_start=0,
        char_end=len(text),
        token_count=6,
    )
    session.add(chunk)
    await session.flush()
    return circular, paragraph, chunk


def _edge(
    issuer: Paragraph,
    target: Circular,
    kind: SupersessionType,
    effective: date | None,
    *,
    resolved: bool = True,
) -> Supersession:
    return Supersession(
        superseding_circular_id=issuer.circular_id,
        superseded_circular_id=target.id,
        raw_reference=target.circular_number,
        evidence_paragraph_id=issuer.id,
        supersession_type=kind,
        effective_date=effective,
        effective_date_source="explicit_date" if effective is not None else None,
        resolved=resolved,
    )


@pytest.mark.asyncio
async def test_current_and_historical_search_use_the_same_cutover(session: AsyncSession) -> None:
    prior, _, prior_chunk = await _source(session, "PRIOR", date(2024, 1, 1))
    successor, paragraph, successor_chunk = await _source(session, "SUCCESSOR", date(2025, 2, 1))
    session.add(_edge(paragraph, prior, SupersessionType.SUPERSEDES, date(2025, 4, 1)))
    await session.flush()
    repo = SearchRepository(session)

    before = {
        chunk
        for chunk, _ in await repo.lexical("zircon", SearchFilters(as_of=date(2025, 3, 31)), 20)
    }
    assert {prior_chunk.id, successor_chunk.id} <= before
    for day in [date(2025, 4, 1), date(2025, 4, 2), None]:
        hits = {chunk for chunk, _ in await repo.lexical("zircon", SearchFilters(as_of=day), 20)}
        assert successor_chunk.id in hits and prior_chunk.id not in hits
    assert (
        await circular_exclusion_reason(session, successor.id, date(2025, 1, 31))
        == "future_circular"
    )
    assert (
        await circular_exclusion_reason(session, prior.id, regulatory_today())
        == "source_superseded"
    )


@pytest.mark.asyncio
async def test_ambiguous_removal_is_excluded_without_hiding_its_evidence(
    session: AsyncSession,
) -> None:
    left, left_paragraph, _ = await _source(session, "LEFT", date(2024, 1, 1))
    right, right_paragraph, _ = await _source(session, "RIGHT", date(2024, 1, 1))
    target, _, target_chunk = await _source(session, "TARGET", date(2024, 1, 1))
    coverage_end = date(2099, 1, 1)
    await _source(session, "LATEST-UNREQUESTED", coverage_end)
    day = date(2025, 1, 1)
    session.add_all(
        [
            _edge(left_paragraph, right, SupersessionType.SUPERSEDES, day),
            _edge(right_paragraph, left, SupersessionType.RESCINDS, day),
            _edge(left_paragraph, target, SupersessionType.SUPERSEDES, day),
            _edge(right_paragraph, target, SupersessionType.RESCINDS, day),
        ]
    )
    await session.flush()
    for circular in (left, right, target):
        assert (
            await circular_exclusion_reason(session, circular.id, day)
            == "source_temporal_ambiguity"
        )
    repo = SearchRepository(session)
    probe = await repo.lexical("zircon", SearchFilters(as_of=day, include_out_of_force=True), 20)
    assert target_chunk.id in {chunk for chunk, _ in probe}
    assert await repo.excluded_by_temporal_filter([target_chunk.id], day) == [target_chunk.id]
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.dependency_overrides[get_session] = lambda: session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            "/api/circulars/applicability",
            params=[("ids", target.id), ("ids", left.id), ("as_of", day.isoformat())],
        )
    assert response.status_code == 200
    assert response.json() == {
        "as_of": day.isoformat(),
        "latest_indexed_issue_date": coverage_end.isoformat(),
        "reason_by_id": {
            str(target.id): "source_temporal_ambiguity",
            str(left.id): "source_temporal_ambiguity",
        },
    }


@pytest.mark.asyncio
async def test_issue_date_interval_and_edge_requirements(session: AsyncSession) -> None:
    prior, _, _ = await _source(session, "AMENDED", date(2024, 1, 1))
    issuer, paragraph, _ = await _source(session, "AMENDMENT", date(2025, 2, 1))
    undated, _, undated_chunk = await _source(session, "UNDATED", None)
    day = date(2025, 3, 1)
    end = date(2025, 4, 1)
    session.add_all(
        [
            _edge(paragraph, prior, SupersessionType.AMENDS, day),
            _edge(paragraph, prior, SupersessionType.RESCINDS, None),
            _edge(paragraph, prior, SupersessionType.SUPERSEDES, day, resolved=False),
            LibraryDocument(
                kind="circular",
                filename="test.pdf",
                sha256="a" * 64,
                parser_version="test",
                status="ready",
                circular_id=issuer.id,
                effective_from=day,
                effective_to=end,
                pages=[],
                warnings=[],
                page_count=1,
            ),
        ]
    )
    await session.flush()
    assert await circular_exclusion_reason(session, issuer.id, date(2025, 2, 28)) == (
        "source_outside_period"
    )
    assert await circular_exclusion_reason(session, issuer.id, day) is None
    assert await circular_exclusion_reason(session, issuer.id, end) == "source_outside_period"
    assert await circular_exclusion_reason(session, prior.id, end) is None
    assert await circular_exclusion_reason(session, undated.id, day) == "publication_date_unknown"
    repo = SearchRepository(session)
    assert undated_chunk.id not in {
        chunk for chunk, _ in await repo.lexical("zircon", SearchFilters(as_of=day), 20)
    }
    assert undated_chunk.id in {
        chunk for chunk, _ in await repo.lexical("zircon", SearchFilters(), 20)
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("wording", "expected_kind", "expected_source"),
    [
        (
            "This circular supersedes {ref} with effect from 2025-03-01.",
            SupersessionType.SUPERSEDES,
            "explicit_date",
        ),
        (
            "{ref} stands superseded from the date of this circular.",
            SupersessionType.SUPERSEDES,
            "issue_date_from_source",
        ),
        (
            "This circular supersedes {ref} with immediate effect.",
            SupersessionType.SUPERSEDES,
            "issue_date_from_source",
        ),
        (
            "This circular supersedes {ref} dated January 1, 2024.",
            SupersessionType.SUPERSEDES,
            None,
        ),
        (
            "This circular supersedes paragraph 3 of {ref} with effect from 2025-03-01.",
            SupersessionType.PARTIAL,
            "explicit_date",
        ),
        (
            "This circular supersedes {ref} dated January 1, 2024 with effect from 2025-03-01.",
            SupersessionType.SUPERSEDES,
            None,
        ),
    ],
)
async def test_only_scoped_exact_anchored_relationships_remove_sources(
    session: AsyncSession,
    wording: str,
    expected_kind: SupersessionType,
    expected_source: str | None,
) -> None:
    ref = "SEBI/HO/MIRSD/CIR/P/2024/901"
    issue = date(2025, 2, 1)
    prior, _, _ = await _source(session, "PREDECESSOR", date(2024, 1, 1))
    issuer, _, _ = await _source(session, "ISSUER", issue, wording.format(ref=ref))
    # A date-qualified fallback is unique but its source identity is unproven.
    fallback_only = expected_source is None and "with effect from" in wording
    await build_graph_for_circular(
        session,
        issuer.id,
        {} if fallback_only else {ref: prior.id},
        {"2024-01-01": [prior.id]},
        GraphReport(),
        issue_date=issue,
    )
    (edge,) = await SupersessionRepository(session).list_for_circular(issuer.id)
    assert edge.supersession_type is expected_kind
    assert edge.effective_date_source == expected_source
    expected_date = {
        "explicit_date": date(2025, 3, 1),
        "issue_date_from_source": issue,
    }.get(expected_source or "")
    assert edge.effective_date == expected_date
    exclusion = await circular_exclusion_reason(session, prior.id, date(2025, 3, 1))
    assert exclusion == (
        "source_superseded"
        if expected_source and expected_kind is SupersessionType.SUPERSEDES
        else None
    )


@pytest.mark.asyncio
async def test_a_header_with_the_own_number_does_not_undate_an_edge(
    session: AsyncSession,
) -> None:
    """A PDF header has no full stop, so it joins the first sentence."""
    ref = "SEBI/HO/MIRSD/CIR/P/2024/901"
    own = "SEBI/HO/MIRSD/CIR/P/2025/902"
    prior, _, _ = await _source(session, "PREDECESSOR", date(2024, 1, 1))
    issuer, _, _ = await _source(
        session,
        "ISSUER",
        date(2025, 2, 1),
        f"Circular Number: {own}\nDate: 2025-02-01\n"
        f"This circular supersedes paragraph 2 of {ref} with effect from 2025-03-01.",
    )
    await build_graph_for_circular(
        session,
        issuer.id,
        {ref: prior.id},
        {},
        GraphReport(),
        own_number=own,
        issue_date=date(2025, 2, 1),
    )
    (edge,) = await SupersessionRepository(session).list_for_circular(issuer.id)
    assert (edge.effective_date, edge.effective_date_source) == (date(2025, 3, 1), "explicit_date")


@pytest.mark.asyncio
async def test_legacy_dated_edge_requires_a_source_witness(session: AsyncSession) -> None:
    prior, _, _ = await _source(session, "LEGACY-PRIOR", date(2024, 1, 1))
    _, paragraph, _ = await _source(session, "LEGACY-LATER", date(2025, 1, 1))
    legacy = _edge(paragraph, prior, SupersessionType.SUPERSEDES, date(2025, 1, 1))
    legacy.effective_date_source = None
    session.add(legacy)
    await session.flush()
    assert await circular_exclusion_reason(session, prior.id, date(2025, 1, 1)) is None


@pytest.mark.asyncio
async def test_ask_and_assessment_api_share_the_circular_cutover(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.ai.retrieval import pipeline
    from app.routers import assessments

    prior, _, _ = await _source(session, "ROUTE-PRIOR", date(2024, 1, 1))
    successor, paragraph, _ = await _source(session, "ROUTE-LATER", date(2025, 1, 1))
    pack = PolicyPack(name="Temporal test", version="2025")
    cutoff = date(2025, 3, 1)
    session.add_all([pack, _edge(paragraph, prior, SupersessionType.SUPERSEDES, cutoff)])
    await session.flush()
    accepted: list[date] = []

    async def start_without_work(_circular_id, _pack_id, day, **_options):
        accepted.append(day)
        return uuid4()

    async def no_background_work(_run, _settings):
        return None

    monkeypatch.setattr(pipeline, "embed_query", lambda _query: [1.0] + [0.0] * 383)
    monkeypatch.setattr(assessments, "create_assessment", start_without_work)
    monkeypatch.setattr(assessments, "run_assessment", no_background_work)
    app = create_app()
    app.dependency_overrides[get_session] = lambda: session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        for day, expected in (
            ("2025-02-28", {prior.id, successor.id}),
            ("2025-03-01", {successor.id}),
        ):
            ask = await client.post(
                "/api/ask", json={"query": "zircon notices", "as_of": day, "mode": "retrieval"}
            )
            assert ask.status_code == 200, ask.text
            assert ask.json()["as_of"] == day and not ask.json()["receipts"]
            hit_circulars = {hit["circular_id"] for hit in ask.json()["citations"]}
            assert hit_circulars & {prior.id, successor.id} == expected
            result = await client.post(
                "/api/assessments",
                json={
                    "circular_id": prior.id,
                    "policy_pack_id": pack.id,
                    "as_of": day,
                    "mode": "rules",
                },
            )
            if prior.id in expected:
                assert result.status_code == 202, result.text
            else:
                assert result.status_code == 409
                assert result.json()["error"]["code"] == "source_superseded"
    assert accepted == [date(2025, 2, 28)]
