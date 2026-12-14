"""A whole run stops at each of its hard limits: calls, tokens and wall-clock time.

These drive the real service and graph over the seeded corpus with the
deterministic provider. That provider reports no tokens and answers at once,
so the token and timeout cases wrap its call to report usage or to take time;
the budget, the timeout and the run's final status are the code under test.
The app's own count of provider calls (its ``assessment.finished`` record,
which the smoke run reads) is checked against each cap.
"""

from __future__ import annotations

import asyncio
import time
from datetime import date
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.ai.gateway import LLMGateway
from app.core.config import Settings, get_settings
from app.core.errors import ApiError
from app.db.models.corpus import Circular
from app.db.models.enums import AssessmentStatus
from app.db.models.policy import PolicyPack
from app.db.session import get_sessionmaker
from app.repositories.assessments import AssessmentRepository
from app.services import assessment as assessment_service
from app.services.assessment import AssessmentInProgress, create_assessment, run_assessment
from evaluation.provider_smoke import finished_calls
from tests.conftest import SeededCorpus

MARGIN_2024 = "SEBI/HO/MIRSD/MIRSD-PoD/CIR/P/2024/17"


def _run(corpus: SeededCorpus, **limits: Any) -> tuple[Any, list[int]]:
    settings: Settings = get_settings().model_copy(update=limits)

    async def go() -> Any:
        run_id = await create_assessment(
            corpus.id_of(MARGIN_2024), corpus.policy_pack_id, settings=settings
        )
        await run_assessment(run_id, settings)
        async with get_sessionmaker()() as session:
            return await AssessmentRepository(session).get_by_run_id(run_id)

    with finished_calls() as calls:
        assessment = asyncio.run(go())
    return assessment, calls


def _wrap_provider(monkeypatch: pytest.MonkeyPatch, *, tokens: int = 0, delay: float = 0) -> None:
    original = LLMGateway._call_deterministic

    def call(prompt: str, *, image_png: bytes | None) -> Any:
        if delay:
            time.sleep(delay)
        answer = original(prompt, image_png=image_png)
        answer.tokens_in = tokens
        return answer

    monkeypatch.setattr(LLMGateway, "_call_deterministic", staticmethod(call))


def test_a_run_stops_at_the_call_cap(corpus: SeededCorpus) -> None:
    assessment, calls = _run(corpus, max_assessment_calls=1)
    assert assessment.status is AssessmentStatus.CAPPED
    assert assessment.error_reason.startswith("Call budget reached: 1 of 1 provider calls.")
    assert calls == [1]


def test_a_run_stops_at_the_token_cap(
    corpus: SeededCorpus, monkeypatch: pytest.MonkeyPatch
) -> None:
    _wrap_provider(monkeypatch, tokens=600)
    uncapped, (all_calls,) = _run(corpus)
    assert uncapped.status is AssessmentStatus.COMPLETED and all_calls > 2

    capped, (calls,) = _run(corpus, max_assessment_tokens=1000)
    assert capped.status is AssessmentStatus.CAPPED
    assert capped.error_reason.startswith("Token budget reached:")
    # Calls already in flight when the cap is crossed complete (workers run
    # in parallel, so how many varies); every later one is refused.
    assert 2 <= calls < all_calls
    assert capped.total_tokens == 600 * calls >= 1000


def test_a_run_stops_at_the_wall_clock_limit(
    corpus: SeededCorpus, monkeypatch: pytest.MonkeyPatch
) -> None:
    _wrap_provider(monkeypatch, delay=1.5)
    assessment, _ = _run(corpus, assessment_timeout_seconds=1)
    assert assessment.status is AssessmentStatus.CAPPED
    assert assessment.error_reason.startswith("Stopped at the 1s wall-clock limit.")
    # Recorded as finished at the limit. Work already running in worker
    # threads (a provider call, a reranking) still completes afterwards.
    assert (assessment.completed_at - assessment.created_at).total_seconds() < 10


async def _pending_test_run() -> UUID:
    suffix = uuid4().hex
    async with get_sessionmaker()() as session:
        circular = Circular(
            circular_number=f"RD03/{suffix}",
            title="Test circular",
            issue_date=date(2024, 1, 1),
            full_text="Test circular",
        )
        policy = PolicyPack(name=f"Test policy {suffix}", version="1")
        session.add_all((circular, policy))
        await session.commit()
        return await create_assessment(circular.id, policy.id)


def test_pending_cancellation_is_persisted_before_a_worker_can_claim(
    migrated_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def should_not_run(*args: Any) -> None:
        raise AssertionError("A canceled pending assessment reached the graph.")

    monkeypatch.setattr(assessment_service, "_execute", should_not_run)

    async def verify() -> None:
        run_id = await _pending_test_run()
        async with get_sessionmaker()() as session:
            canceled = await assessment_service.request_cancellation(session, run_id)
            assert canceled and canceled.cancel_requested and canceled.completed_at
        await run_assessment(run_id)
        async with get_sessionmaker()() as session:
            saved = await AssessmentRepository(session).get_by_run_id(run_id)
            assert saved and saved.status is AssessmentStatus.FAILED
            assert saved.error_reason.startswith("Canceled.")

    asyncio.run(verify())


def test_persisted_worker_claim_prevents_a_second_dispatch(
    migrated_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def verify() -> None:
        first_claimed = asyncio.Event()
        finish_first = asyncio.Event()
        calls = 0

        async def execute(*args: Any) -> assessment_service.RunOutcome:
            nonlocal calls
            calls += 1
            first_claimed.set()
            await finish_first.wait()
            return assessment_service.RunOutcome(AssessmentStatus.COMPLETED, None)

        monkeypatch.setattr(assessment_service, "_execute", execute)
        run_id = await _pending_test_run()
        worker = asyncio.create_task(run_assessment(run_id))
        await first_claimed.wait()
        # A second process has no entry in the first worker's in-memory registry.
        assessment_service._active.pop(run_id)
        try:
            await asyncio.wait_for(run_assessment(run_id), timeout=2)
        finally:
            finish_first.set()
            await worker
        assert calls == 1

    asyncio.run(verify())


def test_policy_scope_uses_same_active_run_without_changing_primary(
    migrated_database: str,
) -> None:
    async def verify() -> None:
        suffix = uuid4().hex
        async with get_sessionmaker()() as session:
            circular = Circular(
                circular_number=f"RD05/{suffix}",
                title="Multiple policy sources",
                issue_date=date(2024, 1, 1),
                full_text="Evidence fixture",
            )
            first = PolicyPack(name=f"First {suffix}", version="1")
            second = PolicyPack(name=f"Second {suffix}", version="1")
            session.add_all((circular, first, second))
            await session.commit()
        run_id = await create_assessment(circular.id, second.id, policy_pack_ids=(first.id,))
        async with get_sessionmaker()() as session:
            saved = await AssessmentRepository(session).get_by_run_id(run_id)
            assert saved and saved.policy_pack_id == second.id
            assert saved.analysis["policy_pack_ids"] == [first.id, second.id]
        with pytest.raises(AssessmentInProgress) as duplicate:
            await create_assessment(circular.id, first.id, policy_pack_ids=(second.id,))
        assert duplicate.value.run_id == run_id
        distinct = await create_assessment(circular.id, first.id)
        assert distinct != run_id

    asyncio.run(verify())


def test_a_failed_hosted_run_can_be_resumed_at_most_three_times(
    migrated_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def allowed(*args: Any) -> bool:
        return True

    monkeypatch.setattr(assessment_service, "assessment_sources_allowed", allowed)

    async def mark_failed(run_id: UUID) -> None:
        async with get_sessionmaker()() as session:
            repo = AssessmentRepository(session)
            row = await repo.get_by_run_id(run_id)
            assert row
            await repo.set_status(row.id, AssessmentStatus.FAILED)
            await session.commit()

    async def resume(run_id: UUID) -> None:
        async with get_sessionmaker()() as session:
            await assessment_service.resume_assessment(session, run_id)

    async def verify() -> None:
        suffix = uuid4().hex
        async with get_sessionmaker()() as session:
            circular = Circular(
                circular_number=f"RESUME/{suffix}",
                title="Test circular",
                issue_date=date(2024, 1, 1),
                full_text="Test circular",
            )
            policy = PolicyPack(name=f"Test policy {suffix}", version="1")
            session.add_all((circular, policy))
            await session.commit()
            run_id = await create_assessment(circular.id, policy.id, mode="auto")
        # A run that is still queued is not resumable.
        with pytest.raises(ApiError, match="cannot be resumed"):
            await resume(run_id)
        for attempt in (1, 2, 3):
            await mark_failed(run_id)
            await resume(run_id)
            async with get_sessionmaker()() as session:
                row = await AssessmentRepository(session).get_by_run_id(run_id)
                assert row and row.status is AssessmentStatus.PENDING
                assert row.analysis["batch_resume"] == attempt
        await mark_failed(run_id)
        with pytest.raises(ApiError, match="cannot be resumed"):
            await resume(run_id)

    asyncio.run(verify())
