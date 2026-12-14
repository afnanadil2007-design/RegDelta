"""Profile the isolated 60-document fictional demo without consulting held-out labels."""

import asyncio
import json
import os
import time
from collections import defaultdict
from contextlib import ExitStack
from unittest.mock import patch

from sqlalchemy import func, select

from app.ai.retrieval import embeddings, pipeline, reranker
from app.core.config import get_settings
from app.db.models.assessment import Assessment, Finding
from app.db.models.corpus import Circular
from app.db.models.enums import QuoteStatus, RetrievalMode
from app.db.models.policy import PolicyPack
from app.db.session import get_engine, get_sessionmaker
from app.repositories.search import SearchFilters, SearchRepository
from app.services.assessment import create_assessment, run_assessment

CASES = {
    "scope": "risk disclosure requirements for brokers and their clients",
    "margin": "collecting margins from clients before settlement",
    "records": "minimum retention period for investor complaint records",
    "identifier": None,
    "out_of_scope": "instructions for sourdough bread with a rye starter",
}


def emit(**payload: object) -> None:
    print(json.dumps(payload, sort_keys=True), flush=True)


def mark(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 1)


async def profile_assessment(circular_id: int, policy_pack_id: int) -> None:
    started = time.perf_counter()
    run_id = await create_assessment(circular_id, policy_pack_id, mode="rules")
    simulation = asyncio.create_task(run_assessment(run_id))
    first_useful_ms = None
    async with get_sessionmaker()() as session:
        while not simulation.done():
            if first_useful_ms is None:
                found = await session.scalar(
                    select(func.count(Finding.id))
                    .join(Assessment, Assessment.id == Finding.assessment_id)
                    .where(
                        Assessment.run_id == run_id, Finding.quote_status == QuoteStatus.VERIFIED
                    )
                )
                if found:
                    first_useful_ms = mark(started)
            await asyncio.wait({simulation}, timeout=0.2)
        await simulation
        assessment = await session.scalar(select(Assessment).where(Assessment.run_id == run_id))
    assert assessment is not None
    emit(
        stage="assessment",
        first_useful_ms=first_useful_ms,
        wall_ms=mark(started),
        status=assessment.status,
        run_id=str(run_id),
        failed_tasks=assessment.failed_tasks,
    )


async def main() -> None:
    settings = get_settings()
    if (
        settings.postgres_db != "regdelta_rd03_bench"
        or settings.postgres_host not in {"127.0.0.1", "localhost", "::1"}
        or settings.llm_provider != "deterministic"
    ):
        raise SystemExit("Select the isolated regdelta_rd03_bench database and deterministic mode.")
    async with get_sessionmaker()() as session:
        total = await session.scalar(select(func.count(Circular.id)))
        synthetic = await session.scalar(
            select(func.count(Circular.id)).where(Circular.source_url.startswith("synthetic://"))
        )
        target = await session.scalar(
            select(Circular).where(Circular.circular_number.endswith("/2024/69"))
        )
        pack = await session.scalar(select(PolicyPack).where(PolicyPack.is_synthetic.is_(True)))
        if total != 60 or total != synthetic or target is None or pack is None:
            raise SystemExit("Unexpected fictional source manifest.")
        emit(
            stage="environment",
            load=os.getloadavg(),
            circulars=total,
            cpu_count=os.cpu_count(),
            top_n=settings.retrieve_top_n,
            embedding=settings.embedding_model_revision,
            reranker=settings.reranker_model_revision,
        )
        for name, load in (
            ("embedding", embeddings.get_model),
            ("reranker", reranker.get_reranker),
        ):
            started = time.perf_counter()
            load()
            emit(stage="model_load", model=name, wall_ms=mark(started))

        stages: dict[str, list[tuple[float, int]]] = defaultdict(list)

        def sync_probe(name, operation):
            def probe(*args, **kwargs):
                started = time.perf_counter()
                result = operation(*args, **kwargs)
                size = len(args[1]) if name == "rerank" else len(result)
                stages[name].append((mark(started), size))
                return result

            return probe

        def async_probe(name, operation):
            async def probe(*args, **kwargs):
                started = time.perf_counter()
                result = await operation(*args, **kwargs)
                stages[name].append((mark(started), len(result)))
                return result

            return probe

        with ExitStack() as probes:
            for name in ("embed_query", "rerank"):
                operation = getattr(pipeline, name, None)
                if operation is not None:
                    probes.enter_context(patch.object(pipeline, name, sync_probe(name, operation)))
            for name in ("dense", "lexical"):
                probes.enter_context(
                    patch.object(
                        SearchRepository, name, async_probe(name, getattr(SearchRepository, name))
                    )
                )
            # Run the first query separately because thread initialization can outlast model load.
            started = time.perf_counter()
            await pipeline.retrieve(session, CASES["scope"], mode=RetrievalMode.HYBRID)
            emit(stage="first_query", wall_ms=mark(started), parts=dict(stages))
            for name, query in CASES.items():
                for mode in (RetrievalMode.HYBRID, RetrievalMode.HYBRID_RERANK):
                    stages.clear()
                    started = time.perf_counter()
                    result = await pipeline.retrieve(
                        session,
                        query or target.circular_number,
                        mode=mode,
                        filters=SearchFilters(include_out_of_force=True),
                        top_k=10,
                        apply_threshold=False,
                    )
                    emit(
                        stage="retrieval",
                        case=name,
                        mode=mode,
                        wall_ms=mark(started),
                        ranks=[item.chunk_id for item in result.hits],
                        scores=[round(item.score, 6) for item in result.hits],
                        below_threshold=result.below_threshold,
                        parts=dict(stages),
                    )
        circular_id, pack_id = target.id, pack.id
    await profile_assessment(circular_id, pack_id)
    await get_engine().dispose()


if __name__ == "__main__":
    asyncio.run(main())
