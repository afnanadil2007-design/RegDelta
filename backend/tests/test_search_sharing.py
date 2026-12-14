"""Identical reranked searches share one computation.

The real retriever is replaced by a counting stand-in, so these tests run in
milliseconds and need no database; the API tests exercise the real path.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import date

import pytest

from app.ai.retrieval.pipeline import RetrievalResult
from app.db.models.enums import RetrievalMode
from app.repositories.search import SearchFilters
from app.services import search as service

RERANK = RetrievalMode.HYBRID_RERANK


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    seen: list[str] = []

    async def fake_retrieve(
        session, query, *, mode, filters, top_k, cancelled, release_before_scoring
    ):
        seen.append(query)
        await asyncio.sleep(0.05)
        if query == "fails":
            raise RuntimeError("model unavailable")
        return RetrievalResult(mode=mode, below_threshold=False, top_score=0.9, threshold=0.35)

    monkeypatch.setattr(service, "retrieve", fake_retrieve)
    service._running.clear()
    service._finished.clear()
    yield seen
    service._running.clear()
    service._finished.clear()


def test_concurrent_identical_searches_compute_once(calls: list[str]) -> None:
    async def scenario() -> list[tuple[RetrievalResult, str]]:
        return await asyncio.gather(
            service.shared_rerank("margin rules", RERANK, SearchFilters(), 8),
            service.shared_rerank("margin rules", RERANK, SearchFilters(), 8),
        )

    (first, how_a), (second, how_b) = asyncio.run(scenario())
    assert calls == ["margin rules"]
    assert first is second
    assert {how_a, how_b} == {"computed", "joined"}


def test_a_recent_identical_search_is_reused(calls: list[str]) -> None:
    async def scenario() -> list[str]:
        _, first = await service.shared_rerank("margin rules", RERANK, SearchFilters(), 8)
        _, again = await service.shared_rerank("margin rules", RERANK, SearchFilters(), 8)
        return [first, again]

    assert asyncio.run(scenario()) == ["computed", "reused"]
    assert calls == ["margin rules"]


def test_different_filters_or_cutoffs_are_separate_searches(calls: list[str]) -> None:
    async def scenario() -> None:
        await service.shared_rerank("q", RERANK, SearchFilters(), 8)
        await service.shared_rerank("q", RERANK, SearchFilters(department="CFD"), 8)
        await service.shared_rerank("q", RERANK, SearchFilters(), 20)

    asyncio.run(scenario())
    assert calls == ["q", "q", "q"]


def test_cache_changes_at_current_day_and_graph_revision(calls: list[str], monkeypatch) -> None:
    async def scenario() -> None:
        monkeypatch.setattr(service, "regulatory_today", lambda: date(2026, 2, 2))
        _, first = await service.shared_rerank("q", RERANK, SearchFilters(), 8)
        monkeypatch.setattr(service, "regulatory_today", lambda: date(2026, 2, 3))
        _, cutover = await service.shared_rerank("q", RERANK, SearchFilters(), 8)
        _, rebuild = await service.shared_rerank(
            "q", RERANK, SearchFilters(), 8, library_revision=(None, 4, 8)
        )
        assert (first, cutover, rebuild) == ("computed", "computed", "computed")

    asyncio.run(scenario())
    assert calls == ["q", "q", "q"]


def test_a_waiter_that_goes_away_does_not_cancel_the_shared_work(calls: list[str]) -> None:
    async def scenario() -> str:
        leaving = asyncio.create_task(service.shared_rerank("q", RERANK, SearchFilters(), 8))
        staying = asyncio.create_task(service.shared_rerank("q", RERANK, SearchFilters(), 8))
        await asyncio.sleep(0.01)
        leaving.cancel()
        _, how = await staying
        return how

    assert asyncio.run(scenario()) == "joined"
    assert calls == ["q"]


def test_last_waiter_signals_worker_and_retry_does_not_join_it(monkeypatch) -> None:
    async def scenario() -> None:
        first_started = asyncio.Event()
        first_stopped = asyncio.Event()
        calls = 0

        async def fake_retrieve(
            session, query, *, mode, filters, top_k, cancelled, release_before_scoring
        ):
            nonlocal calls
            calls += 1
            if calls == 1:
                first_started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    assert cancelled()
                    first_stopped.set()
            return RetrievalResult(mode=mode, top_score=0.9, threshold=0.35)

        monkeypatch.setattr(service, "retrieve", fake_retrieve)
        waiter = asyncio.create_task(
            service.shared_rerank("cancel-retry", RERANK, SearchFilters(), 8)
        )
        await first_started.wait()
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        await first_stopped.wait()
        _, how = await service.shared_rerank("cancel-retry", RERANK, SearchFilters(), 8)
        assert (how, calls) == ("computed", 2)

    asyncio.run(scenario())


def test_a_failure_is_not_reused(calls: list[str]) -> None:
    async def scenario() -> None:
        for _ in range(2):
            with pytest.raises(RuntimeError):
                await service.shared_rerank("fails", RERANK, SearchFilters(), 8)

    asyncio.run(scenario())
    assert calls == ["fails", "fails"]


def test_deep_search_deadline_is_incomplete_and_does_not_cache(calls, monkeypatch) -> None:
    monkeypatch.setattr(service, "DEEP_SEARCH_TIMEOUT_SECONDS", 0.01)

    async def scenario() -> None:
        with pytest.raises(TimeoutError):
            await service.shared_rerank("timeout", RERANK, SearchFilters(), 8)

    asyncio.run(scenario())
    assert calls == ["timeout"]
    assert not service._running
    assert not service._finished


def test_cross_encoder_search_batches_keep_all_unique_texts(monkeypatch) -> None:
    from app.ai.retrieval import reranker

    batches = []

    def score(query, passages, *, cancelled):
        batches.append((query, passages))
        return [(passage_id, float(text)) for passage_id, text in passages]

    monkeypatch.setattr(reranker, "_BATCH_SIZE", 2)
    monkeypatch.setattr(reranker, "rerank", score)
    passages = [(9, "0.5"), (5, "0.2"), (6, "0.5"), (4, "0.4"), (3, "0.3")]
    scored = asyncio.run(reranker.rerank_search("q", passages, cancelled=None))
    assert batches == [("q", [(9, "0.5"), (5, "0.2")]), ("q", [(4, "0.4"), (3, "0.3")])]
    assert scored == [(6, 0.5), (9, 0.5), (4, 0.4), (3, 0.3), (5, 0.2)]


def test_finished_results_are_bounded(calls: list[str]) -> None:
    async def scenario() -> None:
        for i in range(service.SHARED_MAX_ENTRIES + 5):
            await service.shared_rerank(f"q{i}", RERANK, SearchFilters(), 8)

    asyncio.run(scenario())
    assert len(service._finished) == service.SHARED_MAX_ENTRIES
