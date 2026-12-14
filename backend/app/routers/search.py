"""Search endpoint.

``mode`` is part of the request so the evaluation harness and the UI traverse
the identical code path — an ablation that measured a parallel implementation
would be measuring the wrong thing.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApiError
from app.db.models.enums import RetrievalMode
from app.db.session import get_session
from app.repositories.search import SearchFilters
from app.routers.schemas import (
    ExcludedCircular,
    SearchHit,
    SearchRequest,
    SearchResponse,
)
from app.services.search import SearchHitData
from app.services.search import search as search_service

router = APIRouter(tags=["search"])


def _to_hit(row: SearchHitData) -> SearchHit:
    return SearchHit(
        chunk_id=row.hit.chunk_id,
        circular_id=row.hit.circular_id,
        circular_number=row.circular_number,
        circular_title=row.circular_title,
        issue_date=row.issue_date,
        text=row.hit.text,
        char_start=row.hit.char_start,
        char_end=row.hit.char_end,
        heading_path=row.hit.heading_path,
        score=row.hit.score,
        dense_rank=row.hit.dense_rank,
        lexical_rank=row.hit.lexical_rank,
        rrf_score=row.hit.rrf_score,
        rerank_score=row.hit.rerank_score,
    )


async def search(payload: SearchRequest, session: AsyncSession) -> SearchResponse:
    outcome = await search_service(
        session,
        payload.query.strip(),
        mode=payload.mode,
        filters=SearchFilters(
            as_of=payload.as_of,
            department=payload.department,
            date_from=payload.date_from,
            date_to=payload.date_to,
            doc_type=payload.doc_type,
            circular_id=payload.circular_id,
        ),
        top_k=payload.top_k,
    )
    return SearchResponse(
        mode=outcome.mode,
        hits=[_to_hit(row) for row in outcome.hits],
        refused=outcome.refused,
        top_score=outcome.top_score,
        threshold=outcome.threshold,
        score_kind=outcome.score_kind,
        excluded_by_temporal_filter=[
            ExcludedCircular(
                circular_id=e.circular_id, circular_number=e.circular_number, title=e.title
            )
            for e in outcome.excluded
        ],
        elapsed_ms=outcome.elapsed_ms,
    )


@router.post("/search", response_model=SearchResponse, operation_id="search_api_search_post")
async def search_endpoint(
    payload: SearchRequest, request: Request, session: AsyncSession = Depends(get_session)
) -> SearchResponse | Response:
    if payload.mode is not RetrievalMode.HYBRID_RERANK:
        return await search(payload, session)

    async def disconnected() -> None:
        while (await request.receive())["type"] != "http.disconnect":
            pass

    results = asyncio.create_task(search(payload, session))
    gone = asyncio.create_task(disconnected())
    try:
        done, _ = await asyncio.wait((results, gone), return_when=asyncio.FIRST_COMPLETED)
        if results not in done:
            return Response(status_code=499)
        return results.result()
    except TimeoutError as exc:
        raise ApiError(
            503,
            "deep_search_incomplete",
            "Deep search did not finish in time. Narrow the scope or try Hybrid search.",
        ) from exc
    finally:
        for task in (results, gone):
            if not task.done():
                task.cancel()
        await asyncio.gather(results, gone, return_exceptions=True)
