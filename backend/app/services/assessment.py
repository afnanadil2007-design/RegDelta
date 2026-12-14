"""Run an assessment: create the records, execute the graph, record the outcome.

``POST /api/assessments`` returns a run_id immediately and this runs in a
background task inside the API process, so the wall-clock limit and every
failure path live here. Outcomes:

* COMPLETED — the graph finished. ``error_reason`` may carry a note (no
  obligations to assess, or why the memo is missing).
* CAPPED — a hard limit stopped the run: the call/token budget, or the wall
  clock. Findings persisted before the limit are kept.
* FAILED — a provider configuration error or an unexpected exception. The
  stored reason is safe to show; technical detail stays in the server log.

Single-process scope: a restart abandons in-flight runs, so startup marks
anything left PENDING/RUNNING as FAILED (``recover_interrupted_runs``) rather
than leaving it spinning forever in the UI.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.gateway import GatewayError, LLMGateway
from app.ai.graph.budget import CallBudget
from app.ai.graph.build import GRAPH_VERSION, build_graph
from app.ai.graph.nodes import GraphContext
from app.ai.graph.state import AssessmentState
from app.ai.graph.tracing import Tracer
from app.ai.verification import claims
from app.core.config import Settings, get_settings
from app.core.errors import ApiError
from app.core.logging import bind_run_id, get_logger
from app.db.models.assessment import AgentRun, Assessment, WorkspaceState
from app.db.models.enums import TERMINAL_STATUSES, AssessmentStatus, QuoteStatus
from app.db.session import get_sessionmaker
from app.repositories.agent_runs import AgentRunRepository
from app.repositories.assessments import AssessmentRepository, FindingRepository
from app.repositories.temporal import circular_exclusion_reason, regulatory_today
from app.services.hosted_mode import assessment_sources_allowed

log = get_logger("app.services.assessment")

INTERRUPTED_REASON = (
    "Interrupted: the API process stopped while this assessment was running. "
    "Findings recorded before then are kept; start a new run to finish it."
)
_CANCELED = "Canceled. Previously recorded findings are kept."
_active: dict[uuid.UUID, tuple[threading.Event, bool]] = {}


def cancel_active_run(run_id: uuid.UUID) -> None:
    if run_id in _active:
        _active[run_id][0].set()


def revoke_hosted_runs() -> None:
    for event, hosted in _active.values():
        if hosted:
            event.set()


async def request_cancellation(session: AsyncSession, run_id: uuid.UUID) -> Assessment | None:
    """Cancel an unclaimed run immediately, or signal its active worker."""
    assessment = await session.scalar(
        select(Assessment).where(Assessment.run_id == run_id).with_for_update()
    )
    if assessment is None or assessment.status in TERMINAL_STATUSES:
        return assessment
    assessment.cancel_requested = True
    if assessment.status == AssessmentStatus.PENDING:
        assessment.error_reason = _CANCELED
        await AssessmentRepository(session).set_status(assessment.id, AssessmentStatus.FAILED)
        runs = AgentRunRepository(session)
        agent = await runs.get_for_assessment(assessment.id)
        if agent:
            await runs.finish(agent.id, AssessmentStatus.FAILED, error=_CANCELED)
    else:
        cancel_active_run(run_id)
    await session.commit()
    return assessment


class AssessmentInProgress(Exception):
    """A run with the same inputs is already PENDING or RUNNING."""

    def __init__(self, run_id: uuid.UUID) -> None:
        super().__init__(f"assessment {run_id} is already in progress")
        self.run_id = run_id


class ProviderUnavailable(Exception):
    """The configured provider cannot run (e.g. its API key is not set)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class RunOutcome:
    status: AssessmentStatus
    detail: str | None
    memo: str | None = None


async def create_assessment(
    circular_id: int,
    policy_pack_id: int,
    as_of: date | None = None,
    *,
    settings: Settings | None = None,
    mode: Literal["auto", "rules"] | None = None,
    policy_pack_ids: tuple[int, ...] = (),
) -> uuid.UUID:
    """Create the assessment and its agent run; return the public run_id."""
    settings = settings or get_settings()
    as_of = as_of or regulatory_today()
    policy_pack_ids = tuple(sorted({policy_pack_id, *policy_pack_ids}))
    if mode == "rules":
        settings = settings.model_copy(update={"llm_provider": "deterministic"})
    ready, reason = (True, None) if mode == "auto" else settings.provider_readiness()
    if not ready:
        raise ProviderUnavailable(reason or "The assessment provider is not configured.")

    async with get_sessionmaker()() as session:
        assessments = AssessmentRepository(session)
        await assessments.lock_launch(circular_id)
        active = await assessments.find_active(circular_id, policy_pack_ids, as_of)
        if active is not None:
            raise AssessmentInProgress(active.run_id)

        assessment = await assessments.add(
            Assessment(
                circular_id=circular_id,
                policy_pack_id=policy_pack_id,
                as_of_date=as_of,
                status=AssessmentStatus.PENDING,
                analysis={
                    "mode": mode,
                    "policy_pack_ids": list(policy_pack_ids),
                    "batch_resume": 0 if mode == "auto" else None,
                },
            )
        )
        await AgentRunRepository(session).add(
            AgentRun(
                assessment_id=assessment.id,
                graph_version=GRAPH_VERSION,
                status=AssessmentStatus.PENDING,
                provider=None if mode == "auto" else settings.llm_provider,
                model=None if mode == "auto" else settings.effective_model,
            )
        )
        await session.commit()
        return assessment.run_id


async def resume_assessment(session: AsyncSession, run_id: uuid.UUID) -> None:
    assessments = AssessmentRepository(session)
    snapshot = await assessments.get_by_run_id(run_id)
    if snapshot is None:
        raise ApiError(404, "assessment_not_found", "Assessment not found.")
    await assessments.lock_launch(snapshot.circular_id)
    assessment = await session.scalar(
        select(Assessment)
        .where(Assessment.id == snapshot.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if assessment is None:
        raise ApiError(404, "assessment_not_found", "Assessment not found.")
    data = assessment.analysis or {}
    index = data.get("batch_resume")
    if (
        type(index) is not int
        or index >= 3
        or assessment.status not in (AssessmentStatus.CAPPED, AssessmentStatus.FAILED)
    ):
        raise ApiError(409, "resume_unavailable", "This assessment cannot be resumed.")
    scope = tuple(data["policy_pack_ids"])
    day = assessment.as_of_date or regulatory_today()
    if await assessments.find_active(assessment.circular_id, scope, day):
        raise ApiError(409, "assessment_in_progress", "An assessment of this scope is running.")
    if await circular_exclusion_reason(session, assessment.circular_id, day):
        raise ApiError(409, "source_unavailable", "The pinned circular is no longer applicable.")
    stored = await session.get(WorkspaceState, "effective-mode")
    if (stored and stored.value.get("mode") != "auto") or not await assessment_sources_allowed(
        session, assessment.circular_id, scope
    ):
        raise ApiError(
            409, "scope_not_authorized", "The pinned sources are unavailable for hosting."
        )
    agent = await AgentRunRepository(session).get_for_assessment(assessment.id)
    if agent is None:
        raise ApiError(409, "resume_unavailable", "The original assessment trace is missing.")
    assessment.analysis = {**data, "batch_resume": index + 1}
    assessment.cancel_requested = False
    assessment.error_reason = None
    assessment.completed_at = None
    assessment.status = agent.status = AssessmentStatus.PENDING
    agent.error = None
    agent.finished_at = None
    await session.commit()


async def run_assessment(run_id: uuid.UUID, settings: Settings | None = None) -> None:
    """Execute the graph for an assessment. Never raises into the caller."""
    settings = settings or get_settings()
    bind_run_id(str(run_id))
    event = threading.Event()
    hosted_denial = None

    async with get_sessionmaker()() as session:
        assessment = await session.scalar(
            select(Assessment).where(Assessment.run_id == run_id).with_for_update()
        )
        if assessment is None:
            log.error("assessment.not_found", extra={"run_id": str(run_id)})
            return
        if assessment.status != AssessmentStatus.PENDING:
            return
        agent_run = await AgentRunRepository(session).get_for_assessment(assessment.id)
        if agent_run is None:
            log.error("assessment.no_agent_run", extra={"run_id": str(run_id)})
            return
        assessment_id, agent_run_pk = assessment.id, agent_run.id
        analysis = assessment.analysis or {}
        mode = analysis.get("mode")
        policy_ids = tuple(analysis.get("policy_pack_ids") or [assessment.policy_pack_id])
        hosted = mode == "auto"
        attempt = analysis.get("batch_resume") or 0
        previous_findings = {}
        previous_statements: list[str] = []
        previous_facts = []
        if hosted and attempt:
            for finding in await FindingRepository(session).list_for_assessment(assessment_id):
                if finding.quote_status != QuoteStatus.VERIFIED:
                    continue
                evidence = finding.analysis or {}
                if evidence.get("statement"):
                    previous_statements.append(evidence["statement"])
                    previous_facts.append(claims.load_facts(evidence["facts"]))
                summary = f"{finding.impact_type.value}. {finding.rationale}"
                if evidence.get("draft"):
                    summary += f" Recommended draft: {evidence['draft']}"
                previous_findings[finding.obligation_id] = (
                    summary,
                    tuple(
                        ref["circular_id"] for ref in evidence.get("prior_regulatory_evidence", [])
                    ),
                    tuple(
                        ref["policy_pack_id"]
                        for ref in evidence.get("policy_evidence", [])
                        if ref.get("policy_pack_id")
                    ),
                )
        if mode == "rules":
            settings = settings.model_copy(update={"llm_provider": "deterministic"})
        if assessment.cancel_requested:
            event.set()
        if hosted:
            state = await session.get(WorkspaceState, "effective-mode")
            if not event.is_set() and (
                (state and state.value.get("mode") != "auto")
                or not await assessment_sources_allowed(session, assessment.circular_id, policy_ids)
            ):
                hosted_denial = "Hosted permission or indexed source eligibility changed."
        initial: AssessmentState = {
            "assessment_id": assessment.id,
            "agent_run_id": agent_run.id,
            "circular_id": assessment.circular_id,
            "policy_pack_id": assessment.policy_pack_id,
            "as_of": assessment.as_of_date,
            "findings": [],
            "failed_tasks": 0,
        }
        await AssessmentRepository(session).set_status(assessment_id, AssessmentStatus.RUNNING)
        await AgentRunRepository(session).set_status(agent_run_pk, AssessmentStatus.RUNNING)
        _active[run_id] = (event, hosted)
        try:
            await session.commit()
        except BaseException:
            _active.pop(run_id, None)
            raise

    budget = CallBudget(settings.max_assessment_calls, settings.max_assessment_tokens)
    ctx = GraphContext(
        gateway=LLMGateway(settings),
        settings=settings,
        tracer=Tracer(agent_run_pk),
        budget=budget,
        cancel=event,
        hosted=hosted,
        run_id=f"{run_id}:retry{attempt}" if attempt else str(run_id),
        policy_pack_ids=policy_ids,
        previous_findings=previous_findings,
        previous_statements=previous_statements,
        previous_facts=previous_facts,
        deadline=datetime.now(UTC) + timedelta(seconds=settings.assessment_timeout_seconds),
    )
    try:
        outcome = (
            RunOutcome(AssessmentStatus.FAILED, _CANCELED)
            if event.is_set()
            else RunOutcome(AssessmentStatus.FAILED, hosted_denial)
            if hosted_denial
            else await _execute(ctx, initial, run_id)
        )
        await _finish(assessment_id, agent_run_pk, outcome, ctx)
    finally:
        event.set()
        _active.pop(run_id, None)
        if ctx.hosted_budget is not None:
            await asyncio.to_thread(ctx.gateway.release_hosted_run, ctx.hosted_budget)


async def _execute(ctx: GraphContext, initial: AssessmentState, run_id: uuid.UUID) -> RunOutcome:
    timeout = ctx.settings.assessment_timeout_seconds
    try:
        final = await asyncio.wait_for(build_graph(ctx).ainvoke(initial), timeout=timeout)
    except TimeoutError:
        ctx.cancel.set()
        return RunOutcome(
            AssessmentStatus.CAPPED,
            f"Stopped at the {timeout}s wall-clock limit. Findings recorded before then "
            "are kept; the memo was not written.",
        )
    except GatewayError as exc:
        log.exception("assessment.failed", extra={"run_id": str(run_id), "code": exc.code})
        return RunOutcome(
            AssessmentStatus.FAILED, f"{exc.human_message} (provider error: {exc.code})"
        )
    except Exception as exc:  # noqa: BLE001 - a failed run is stored, not raised
        log.exception("assessment.failed", extra={"run_id": str(run_id)})
        return RunOutcome(
            AssessmentStatus.FAILED,
            f"The assessment stopped on an unexpected {type(exc).__name__}. "
            f"The server log has details for run {run_id}.",
        )

    if ctx.cancel.is_set():
        return RunOutcome(AssessmentStatus.FAILED, _CANCELED)
    if ctx.budget.exhausted:
        return RunOutcome(
            AssessmentStatus.CAPPED,
            f"{ctx.budget.exhausted_reason} Findings recorded before the limit are kept; "
            "the memo was not written.",
        )
    if ctx.hosted and (not final.get("memo") or ctx.failed_tasks):
        return RunOutcome(
            AssessmentStatus.FAILED,
            final.get("memo_note")
            or "AI analysis incomplete. Available checked findings are kept.",
            final.get("memo"),
        )
    if not final.get("obligations") and not ctx.previous_findings:
        return RunOutcome(
            AssessmentStatus.COMPLETED,
            "This circular has no extracted obligations, so there was nothing to assess.",
        )
    return RunOutcome(AssessmentStatus.COMPLETED, final.get("memo_note"), final.get("memo"))


async def _finish(
    assessment_id: int, agent_run_pk: int, outcome: RunOutcome, ctx: GraphContext
) -> None:
    budget = ctx.budget
    async with get_sessionmaker()() as session:
        assessment = await session.scalar(
            select(Assessment).where(Assessment.id == assessment_id).with_for_update()
        )
        if assessment and (
            assessment.cancel_requested or (ctx.cancel.is_set() and outcome.detail == _CANCELED)
        ):
            assessment.cancel_requested = True
            outcome = RunOutcome(AssessmentStatus.FAILED, _CANCELED)
        if assessment and ctx.hosted:
            assessment.analysis = {
                **(assessment.analysis or {}),
                "memo_receipts": [
                    *(assessment.analysis or {}).get("memo_receipts", []),
                    *ctx.memo_receipts,
                ],
            }
            agent = await session.get(AgentRun, agent_run_pk)
            if agent and ctx.memo_receipts and outcome.memo:
                receipt = ctx.memo_receipts[-1]
                agent.provider, agent.model = str(receipt["provider"]), str(receipt["model"])
        await AssessmentRepository(session).finish(
            assessment_id,
            outcome.status,
            detail=outcome.detail,
            memo=outcome.memo,
            tokens=budget.tokens + (assessment.total_tokens if assessment else 0),
            cost_usd=budget.cost_usd + (assessment.total_cost_usd if assessment else 0),
            unpriced_calls=budget.unpriced_calls + (assessment.unpriced_calls if assessment else 0),
            failed_tasks=ctx.failed_tasks,
        )
        await AgentRunRepository(session).finish(
            agent_run_pk,
            outcome.status,
            error=outcome.detail if outcome.status is not AssessmentStatus.COMPLETED else None,
            tokens=budget.tokens,
            cost_usd=budget.cost_usd,
        )
        await session.commit()
    log.info(
        "assessment.finished",
        extra={
            "status": outcome.status.value,
            "calls": budget.calls,
            "tokens": budget.tokens,
            "cost_usd": round(budget.cost_usd, 6),
            "unpriced_calls": budget.unpriced_calls,
            "failed_tasks": ctx.failed_tasks,
        },
    )


async def recover_interrupted_runs() -> int:
    """Fail runs a previous process left PENDING/RUNNING. Returns how many."""
    async with get_sessionmaker()() as session:
        assessment_ids = await AssessmentRepository(session).fail_unfinished(INTERRUPTED_REASON)
        await AgentRunRepository(session).fail_unfinished(INTERRUPTED_REASON)
        await session.commit()
    if assessment_ids:
        log.warning("assessment.interrupted_runs_failed", extra={"count": len(assessment_ids)})
    return len(assessment_ids)
