"""Search orchestration.

Exists so the router does not call into ``ai/`` directly: routers hold HTTP
concerns only, and retrieval is a model-layer operation. The service runs the
pipeline and hydrates the resulting chunk ids with the circular metadata the
caller needs to render them.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from dataclasses import astuple, dataclass
from datetime import date, datetime
from threading import Event

from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.retrieval.pipeline import (
    SCORE_KIND,
    RetrievalResult,
    RetrievedChunk,
    ScoreKind,
    retrieve,
)
from app.core.config import get_settings
from app.core.logging import get_logger
from app.db.models.enums import RetrievalMode
from app.db.session import get_sessionmaker
from app.repositories.circulars import ChunkRepository, CircularRepository
from app.repositories.search import SearchFilters, SearchRepository
from app.repositories.temporal import regulatory_today

log = get_logger("app.services.search")

# Identical reranked searches share one computation. Reranking takes tens of
# seconds on a CPU, and inference is serialised. Identical requests share
# in-flight work, and finished results can be reused for a few minutes.
# With no waiters left, the worker stops at its next batch boundary.
SHARED_TTL_SECONDS = 300.0
SHARED_MAX_ENTRIES = 32
_SharedKey = tuple[object, ...]
_finished: OrderedDict[_SharedKey, tuple[float, RetrievalResult]] = OrderedDict()
DEEP_SEARCH_TIMEOUT_SECONDS = 180


@dataclass
class _SharedSearch:
    task: asyncio.Task[RetrievalResult]
    cancel: Event
    waiters: int = 0


_running: dict[_SharedKey, _SharedSearch] = {}


@dataclass
class SearchHitData:
    """A retrieved chunk plus the circular metadata needed to display it."""

    hit: RetrievedChunk
    circular_number: str
    circular_title: str
    issue_date: date | None


@dataclass
class ExcludedCircularData:
    circular_id: int
    circular_number: str
    title: str


@dataclass
class SearchOutcome:
    mode: RetrievalMode
    hits: list[SearchHitData]
    refused: bool
    top_score: float | None
    threshold: float | None
    score_kind: ScoreKind
    excluded: list[ExcludedCircularData]
    elapsed_ms: int


async def _retrieve_alone(
    query: str, mode: RetrievalMode, filters: SearchFilters, top_k: int | None, cancel: Event
) -> RetrievalResult:
    # Its own session: the requests that wait on it may end before it does.
    async with get_sessionmaker()() as session:
        return await retrieve(
            session,
            query,
            mode=mode,
            filters=filters,
            top_k=top_k,
            cancelled=cancel.is_set,
            release_before_scoring=True,
        )


async def shared_rerank(
    query: str,
    mode: RetrievalMode,
    filters: SearchFilters,
    top_k: int | None,
    *,
    library_revision: tuple[datetime | None, int | None, int | None] | None = None,
) -> tuple[RetrievalResult, str]:
    """The reranked result for this request, and whether it was computed,
    joined (an identical search was running) or reused (one finished recently)."""
    settings = get_settings()
    key: _SharedKey = (
        query,
        mode,
        astuple(filters),
        filters.as_of or regulatory_today(),
        top_k,
        library_revision,
        settings.postgres_host,
        settings.postgres_port,
        settings.postgres_db,
        settings.embedding_model_revision,
        settings.reranker_model_revision,
        settings.retrieve_top_n,
        settings.rerank_top_k,
        settings.rrf_k,
        settings.relevance_threshold,
    )
    loop = asyncio.get_running_loop()
    hit = _finished.get(key)
    if hit is not None and loop.time() - hit[0] < SHARED_TTL_SECONDS:
        _finished.move_to_end(key)
        return hit[1], "reused"
    shared = _running.get(key)
    how = "joined"
    if shared is None:
        how = "computed"
        cancel = Event()
        task = asyncio.create_task(_retrieve_alone(query, mode, filters, top_k, cancel))
        shared = _SharedSearch(task, cancel)
        _running[key] = shared

        def finished(done: asyncio.Task[RetrievalResult]) -> None:
            current = _running.get(key)
            if current is not None and current.task is done:
                _running.pop(key)
            if not done.cancelled() and done.exception() is None and not cancel.is_set():
                _finished[key] = (loop.time(), done.result())
                while len(_finished) > SHARED_MAX_ENTRIES:
                    _finished.popitem(last=False)

        task.add_done_callback(finished)
    shared.waiters += 1
    try:
        return await asyncio.wait_for(
            asyncio.shield(shared.task), timeout=DEEP_SEARCH_TIMEOUT_SECONDS
        ), how
    finally:
        shared.waiters -= 1
        if not shared.waiters and not shared.task.done():
            if _running.get(key) is shared:
                _running.pop(key)
            shared.cancel.set()
            shared.task.cancel()


async def search(
    session: AsyncSession,
    query: str,
    *,
    mode: RetrievalMode,
    filters: SearchFilters,
    top_k: int | None = None,
) -> SearchOutcome:
    """Retrieve, then attach circular metadata in a single follow-up query."""
    started = time.perf_counter()
    repo = SearchRepository(session)
    score_kind = SCORE_KIND[mode]
    exact = None
    if mode is RetrievalMode.HYBRID:
        exact = await repo.exact_circular_chunks(
            query, filters, top_k or get_settings().rerank_top_k
        )
    if mode is RetrievalMode.HYBRID_RERANK:
        async with get_sessionmaker()() as library_session:
            revision = await SearchRepository(library_session).library_revision()
        result, how = await shared_rerank(query, mode, filters, top_k, library_revision=revision)
        log.info("search.rerank", extra={"served": how})
    elif exact is not None:
        score_kind = "exact_circular_number"
        result = RetrievalResult(
            mode=mode,
            hits=[
                RetrievedChunk(
                    chunk_id=chunk.id,
                    circular_id=chunk.circular_id,
                    text=chunk.text,
                    char_start=chunk.char_start,
                    char_end=chunk.char_end,
                    heading_path=chunk.heading_path,
                    score=1.0,
                )
                for chunk in exact
            ],
        )
    else:
        result = await retrieve(session, query, mode=mode, filters=filters, top_k=top_k)

    # The temporal banner names circulars, not chunks.
    excluded_chunks = await ChunkRepository(session).get_many(result.excluded_by_temporal_filter)
    excluded_ids = sorted({chunk.circular_id for chunk in excluded_chunks})

    names = await CircularRepository(session).summaries(
        [hit.circular_id for hit in result.hits] + excluded_ids, include_archived=False
    )
    hits = [
        SearchHitData(
            hit=hit,
            circular_number=names[hit.circular_id][0],
            circular_title=names[hit.circular_id][1],
            issue_date=names[hit.circular_id][2],
        )
        for hit in result.hits
        if hit.circular_id in names
    ]
    excluded = [
        ExcludedCircularData(cid, names[cid][0], names[cid][1])
        for cid in excluded_ids
        if cid in names
    ]
    return SearchOutcome(
        mode=result.mode,
        hits=hits,
        refused=result.below_threshold,
        top_score=result.top_score,
        threshold=result.threshold,
        score_kind=score_kind,
        excluded=excluded,
        elapsed_ms=int((time.perf_counter() - started) * 1000),
    )
