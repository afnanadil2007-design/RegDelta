import asyncio
from threading import Event

import pytest

from app.ai.retrieval import reranker
from app.ai.retrieval.execution import run_embedding, run_reranker


def test_batch_scores_distinct_pairs_and_preserves_each_request_identity(monkeypatch) -> None:
    class Model:
        def predict(self, pairs: list[list[str]], **kwargs: object) -> list[float]:
            assert pairs == [["query", "same"], ["query", "other"], ["follow-up", "same"]]
            return [0.8, 0.1, 0.4]

    monkeypatch.setattr(reranker, "get_reranker", Model)
    requests = [
        ("query", [(9, "same"), (1, "other"), (2, "same")]),
        ("query", [(4, "same")]),
        ("follow-up", [(2, "same")]),
        ("empty", []),
    ]
    assert reranker.rerank_many(requests) == [
        [(2, 0.8), (9, 0.8), (1, 0.1)],
        [(4, 0.8)],
        [(2, 0.4)],
        [],
    ]


def test_cancellation_skips_unstarted_batches_and_discards_partial_rankings(monkeypatch) -> None:
    cancel = Event()
    calls: list[list[list[str]]] = []

    class Model:
        def predict(self, pairs: list[list[str]], **kwargs: object) -> list[float]:
            calls.append(pairs)
            cancel.set()
            return [0.8] * len(pairs)

    monkeypatch.setattr(reranker, "get_reranker", Model)
    monkeypatch.setattr(reranker, "_BATCH_SIZE", 2)
    requests = [("test", [(1, "first"), (2, "second"), (3, "third")])]
    assert reranker.rerank_many(requests, cancelled=cancel.is_set) == [[]]
    assert calls == [[["test", "first"], ["test", "second"]]]


@pytest.mark.asyncio
async def test_embedding_lane_remains_available_and_queued_rerank_can_cancel() -> None:
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = Event()
    unwanted = Event()

    def slow_rerank() -> None:
        loop.call_soon_threadsafe(started.set)
        assert release.wait(timeout=10)

    running = asyncio.create_task(run_reranker(slow_rerank))
    try:
        await asyncio.wait_for(started.wait(), timeout=3)
        assert await asyncio.wait_for(run_embedding(pow, 2, 3), timeout=3) == 8
        queued = asyncio.create_task(run_reranker(unwanted.set))
        await asyncio.sleep(0)
        queued.cancel()
        with pytest.raises(asyncio.CancelledError):
            await queued
    finally:
        release.set()
        await running
    await run_reranker(pow, 2, 3)
    assert not unwanted.is_set()
