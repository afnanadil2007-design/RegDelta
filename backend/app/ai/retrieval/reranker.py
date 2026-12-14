"""Cross-encoder reranking (BAAI/bge-reranker-base, CPU).

A cross-encoder reads the query and the passage *together*, so it can judge
relevance that a bi-encoder's independent embeddings cannot. It is far too
slow to run over the corpus, which is why it only ever sees the fused top-N.

``CrossEncoder.predict`` already applies the model's own activation — for this
single-label model that is a sigmoid — so scores
land in (0, 1) and ``RELEVANCE_THRESHOLD`` is expressed on that scale. They
are *not* calibrated probabilities: no calibration was measured, and the
threshold was chosen on the synthetic corpus.

Do not add a second sigmoid here. Doing so is monotonic, so ranking (and every
ablation number) looks unaffected, but it compresses the whole range into
(0.5, 0.731) and no score can ever fall below the threshold — which silently
disables refusal entirely. That bug shipped once and was caught only because
the refusal suite measured a 0.000 correct-refusal rate.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING

from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.model_sources import checked_source

if TYPE_CHECKING:
    from sentence_transformers import CrossEncoder
    from sentence_transformers.base.modality_types import PairInput

log = get_logger("app.ai.retrieval.reranker")


# Chunks target ~400 tokens, so 512 covers a passage without truncating it.
# Setting it explicitly bounds the worst case: a long passage would otherwise
# quadratically inflate attention cost on CPU.
_MAX_LENGTH = 512
_BATCH_SIZE = 16
# CrossEncoder.predict batches in the order it is given and pads each batch to
# its longest pair. Sorting by length first was measured and gave no gain here
# (chunks are 800-1500 characters; evaluation/results/latency/
# 2026-10-16-rerank-bench), so arrival order, the measured configuration,
# stays. The switch exists so that benchmark can be rerun.
SORT_BY_LENGTH = False

_reranker: CrossEncoder | None = None
_reranker_lock = threading.Lock()
# Serialises inference. The graph reranks concurrently and retrieval now runs in
# worker threads, but the model's HuggingFace fast tokenizer is not thread-safe
# — concurrent scoring raises "Already borrowed" from its Rust core. The lock is
# held inside the worker thread, so the event loop stays free either way.
_predict_lock = threading.Lock()


def model_is_loaded() -> bool:
    """Report in-process readiness without initializing the model."""
    return _reranker is not None


def get_reranker() -> CrossEncoder:
    """Load and cache the cross-encoder once, thread-safely.

    The graph reranks under concurrent fan-out, and retrieval now runs in a
    worker thread, so the first calls can land on several threads at once. A
    plain ``lru_cache`` does not serialise the wrapped body, so concurrent
    first-calls would construct the torch model in parallel and crash with a
    ``NotImplementedError`` from ``.to()``. Double-checked locking guarantees a
    single construction; every later call is a cheap ``is None`` check.
    """
    global _reranker
    if _reranker is None:
        with _reranker_lock:
            if _reranker is None:
                from sentence_transformers import CrossEncoder

                from app.ai.retrieval.embeddings import configure_torch_threads

                configure_torch_threads()
                settings = get_settings()
                log.info(
                    "reranker.loading",
                    extra={
                        "model": settings.reranker_model,
                        "revision": settings.reranker_model_revision,
                    },
                )
                _reranker = CrossEncoder(
                    # Checked again here, just before loading (model_sources).
                    checked_source(
                        "reranker", settings.reranker_model, settings.reranker_model_revision
                    ),
                    revision=settings.reranker_model_revision,
                    trust_remote_code=False,
                    token=False,
                    model_kwargs={"use_safetensors": True},
                    device="cpu",
                    max_length=_MAX_LENGTH,
                )
    return _reranker


def rerank(
    query: str,
    passages: list[tuple[int, str]],
    *,
    cancelled: Callable[[], bool] | None = None,
) -> list[tuple[int, float]]:
    """Score (chunk_id, text) pairs against the query, best first.

    Returns (chunk_id, score) where score is the model's sigmoid output in
    (0, 1), on the same scale as ``RELEVANCE_THRESHOLD``.
    """
    return rerank_many([(query, passages)], cancelled=cancelled)[0]


async def rerank_search(
    query: str, passages: list[tuple[int, str]], cancelled: Callable[[], bool] | None
) -> list[tuple[int, float]]:
    """Yield the cross-encoder lane between batches without pruning candidates."""
    from app.ai.retrieval.execution import run_reranker

    texts: dict[str, int] = {}
    for passage_id, content in passages:
        texts.setdefault(content, passage_id)
    work = [(passage_id, content) for content, passage_id in texts.items()]
    scores: dict[int, float] = {}
    for start in range(0, len(work), _BATCH_SIZE):
        scores.update(
            await run_reranker(
                rerank, query, work[start : start + _BATCH_SIZE], cancelled=cancelled
            )
        )
        if cancelled is not None and cancelled():
            raise asyncio.CancelledError
    return sorted(
        ((passage_id, scores[texts[content]]) for passage_id, content in passages),
        key=lambda pair: (-pair[1], pair[0]),
    )


def rerank_many(
    requests: list[tuple[str, list[tuple[int, str]]]],
    *,
    cancelled: Callable[[], bool] | None = None,
) -> list[list[tuple[int, float]]]:
    """Score distinct query-text pairs in one batch and keep each request's ids."""
    order = list(
        dict.fromkeys((query, text) for query, passages in requests for _, text in passages)
    )
    if not order or (cancelled is not None and cancelled()):
        return [[] for _ in requests]
    if SORT_BY_LENGTH:
        order.sort(key=lambda pair: len(pair[1]))
    model = get_reranker()
    pairs: list[PairInput] = [[query, text] for query, text in order]
    scores: Iterable[float]
    with _predict_lock:
        if cancelled is None:
            scores = model.predict(pairs, batch_size=_BATCH_SIZE, show_progress_bar=False)
        else:
            batch_scores: list[float] = []
            for start in range(0, len(pairs), _BATCH_SIZE):
                if cancelled():
                    return [[] for _ in requests]
                batch_scores.extend(
                    model.predict(
                        pairs[start : start + _BATCH_SIZE],
                        batch_size=_BATCH_SIZE,
                        show_progress_bar=False,
                    )
                )
            if cancelled():
                return [[] for _ in requests]
            scores = batch_scores

    score_by_pair = dict(zip(order, map(float, scores), strict=True))
    ranked: list[list[tuple[int, float]]] = []
    for query, passages in requests:
        scored = [(passage_id, score_by_pair[query, text]) for passage_id, text in passages]
        scored.sort(key=lambda pair: (-pair[1], pair[0]))
        ranked.append(scored)
    return ranked
