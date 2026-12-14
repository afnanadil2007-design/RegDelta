"""Assessment routes, including the Server-Sent Events trace stream.

``POST /api/assessments`` returns ``{run_id}`` immediately and runs the graph
as a background task. The UI then opens the SSE stream (protocol in
``app.services.assessment_stream``) and renders each node as it changes.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, date, datetime
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request, Response
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import EventSourceResponse

from app.core.config import Settings, get_settings
from app.core.errors import ApiError
from app.db.models.assessment import AgentRun, AgentStep, Assessment, Finding
from app.db.models.corpus import Circular
from app.db.models.documents import (
    LibraryDocument,
    inactive_policy_revision,
)
from app.db.models.enums import AnalystDecision, ImpactType, QuoteStatus
from app.db.models.policy import PolicyClause, PolicyPack
from app.db.session import get_session
from app.repositories.agent_runs import AgentRunRepository
from app.repositories.assessments import (
    AssessmentRepository,
    FindingContext,
    FindingCounts,
    FindingRepository,
)
from app.repositories.circulars import CircularRepository
from app.repositories.obligations import ObligationRepository
from app.repositories.policy import PolicyRepository
from app.repositories.temporal import circular_exclusion_reason, regulatory_today
from app.routers.schemas import (
    AgentStepOut,
    AssessmentDetail,
    AssessmentPage,
    AssessmentSummary,
    CreateAssessmentRequest,
    CreateAssessmentResponse,
    DecisionRequest,
    FindingCountsOut,
    FindingOut,
    HostedReceiptOut,
    PolicyEvidenceOut,
    PriorRegulatoryEvidenceOut,
    ProviderOut,
    ReviewHistoryOut,
    ReviewRevisionOut,
    UsageOut,
)
from app.services.assessment import (
    AssessmentInProgress,
    ProviderUnavailable,
    create_assessment,
    request_cancellation,
    resume_assessment,
    run_assessment,
)
from app.services.assessment_stream import trace_events
from app.services.hosted_mode import synthetic_sources_allowed

router = APIRouter(tags=["assessments"])

_CIRCULAR_ERRORS = {
    "source_unavailable": "The circular has been archived.",
    "source_version_replaced": "Select the circular version in force on that date.",
    "source_superseded": "This circular had been superseded or rescinded by that date.",
    "source_temporal_ambiguity": "Resolve the circular's conflicting applicability evidence first.",
}


def _day(value: date) -> str:
    return f"{value.day} {value:%B %Y}"


async def _exclusion_error(
    session: AsyncSession, circular: Circular, reason: str, day: date
) -> ApiError:
    """Say what is wrong with the date or the circular's details, and what would fix it."""
    document = (
        await session.execute(
            select(
                LibraryDocument.id, LibraryDocument.effective_from, LibraryDocument.effective_to
            ).where(LibraryDocument.circular_id == circular.id)
        )
    ).one_or_none()
    detail = {"document_id": str(document.id)} if document else None
    if reason == "publication_date_unknown":
        message = "This circular has no confirmed issue date. Add it to the circular's details."
    elif reason == "future_circular" and circular.issue_date:
        message = (
            f"The circular was issued on {_day(circular.issue_date)}. "
            f"Choose an assessment date on or after that day, not {_day(day)}."
        )
    elif reason == "source_outside_period" and document:
        if document.effective_from and document.effective_from > day:
            message = (
                f"The circular takes effect on {_day(document.effective_from)}. "
                f"Choose that date or a later one, not {_day(day)}."
            )
        else:
            message = (
                f"The circular stopped applying on {_day(document.effective_to)}. "
                "Choose an earlier assessment date."
            )
    else:
        message = _CIRCULAR_ERRORS.get(reason, "The circular cannot be assessed on that date.")
    return ApiError(409, reason, message, detail=detail)


@router.post("/assessments", response_model=CreateAssessmentResponse, status_code=202)
async def start_assessment(
    payload: CreateAssessmentRequest,
    background: BackgroundTasks,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> CreateAssessmentResponse:
    circular = await CircularRepository(session).get(payload.circular_id)
    if circular is None:
        raise ApiError(404, "circular_not_found", f"No circular with id {payload.circular_id}.")
    pack = await PolicyRepository(session).get_pack(payload.policy_pack_id)
    if pack is None:
        raise ApiError(
            404, "policy_pack_not_found", f"No policy pack with id {payload.policy_pack_id}."
        )
    policy_ids = tuple(sorted({pack.id, *payload.policy_pack_ids}))
    selected_packs = await PolicyRepository(session).get_many_packs(list(policy_ids))
    if len(selected_packs) != len(policy_ids):
        raise ApiError(404, "policy_pack_not_found", "A selected policy version was not found.")
    if len({policy.name.casefold() for policy in selected_packs.values()}) != len(policy_ids):
        raise ApiError(409, "policy_versions_conflict", "Choose one version of each policy manual.")

    day = payload.as_of or regulatory_today()
    reason = await circular_exclusion_reason(session, circular.id, day)
    if reason is not None:
        raise await _exclusion_error(session, circular, reason, day)

    scoped_docs = await session.scalars(
        select(LibraryDocument).where(
            (LibraryDocument.circular_id == payload.circular_id)
            | LibraryDocument.policy_pack_id.in_(policy_ids)
        )
    )
    sources = list(scoped_docs)
    for doc in sources:
        if doc.policy_pack_id not in policy_ids:
            continue
        if doc.status not in {"ready", "partial"}:
            raise ApiError(
                409, "source_unavailable", "An indexed source is unavailable or archived."
            )
        if (doc.effective_from and doc.effective_from > day) or (
            doc.effective_to and doc.effective_to <= day
        ):
            name = selected_packs[doc.policy_pack_id].name
            raise ApiError(
                409,
                "source_outside_period",
                f"{name} is not in force on {_day(day)}. Choose another version or date.",
            )
    inactive = await session.scalar(
        select(PolicyPack.id)
        .where(PolicyPack.id.in_(policy_ids), inactive_policy_revision(PolicyPack.id, day))
        .limit(1)
    )
    if inactive:
        raise ApiError(
            409, "source_version_replaced", "Select the source version in force on that date."
        )
    mode = payload.mode
    if mode in (None, "auto"):
        from app.routers.workspace import workspace

        state = await workspace(session)
        if mode is None and state.mode == "auto":
            mode = "auto"
    if mode == "auto":
        if state.mode != "auto" or not state.ai_available:
            raise ApiError(
                409, "hosted_unavailable", state.reason or "Enable AI Auto in this workspace."
            )
        if not synthetic_sources_allowed([circular], selected_packs.values(), sources):
            raise ApiError(
                409, "scope_not_authorized", "The assessment includes unapproved evidence."
            )
    try:
        run_id = await create_assessment(
            payload.circular_id,
            pack.id,
            day,
            settings=settings,
            mode=mode,
            policy_pack_ids=policy_ids,
        )
    except ProviderUnavailable as exc:
        raise ApiError(503, "provider_unavailable", exc.reason) from exc
    except AssessmentInProgress as exc:
        raise ApiError(
            409,
            "assessment_in_progress",
            "An assessment of this circular against this policy pack is already running.",
            detail={"run_id": str(exc.run_id)},
        ) from exc

    background.add_task(run_assessment, run_id, settings)
    return CreateAssessmentResponse(run_id=run_id)


@router.get("/assessments", response_model=AssessmentPage)
async def list_assessments(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> AssessmentPage:
    repo = AssessmentRepository(session)
    rows = await repo.list_assessments(limit=limit, offset=offset)
    items = await _summaries(session, rows)
    return AssessmentPage(items=items, total=await repo.count(), limit=limit, offset=offset)


@router.get("/assessments/{run_id}", response_model=AssessmentDetail)
async def get_assessment(
    run_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> AssessmentDetail:
    assessment = await AssessmentRepository(session).get_by_run_id(run_id)
    if assessment is None:
        raise ApiError(404, "assessment_not_found", f"No assessment with run_id {run_id}.")
    summary = (await _summaries(session, [assessment]))[0]
    findings = await FindingRepository(session).list_with_context(assessment.id)
    refs = {
        item.finding.id: [
            ref
            for ref in (item.finding.analysis or {}).get("policy_evidence", [])
            if ref["clause_id"] != item.finding.policy_clause_id
        ]
        for item in findings
    }
    ref_ids = {ref["clause_id"] for related in refs.values() for ref in related}
    source_clauses = {}
    historical_pack_ids = {
        ref["policy_pack_id"]
        for related in refs.values()
        for ref in related
        if ref.get("historical") and ref.get("policy_pack_id") is not None
    }
    if ref_ids:
        rows = await session.execute(
            select(PolicyClause, PolicyPack)
            .join(PolicyPack, PolicyPack.id == PolicyClause.policy_pack_id)
            .where(
                PolicyClause.id.in_(ref_ids),
                PolicyPack.id.in_([*summary.policy_pack_ids, *historical_pack_ids]),
            )
        )
        source_clauses = {clause.id: (clause, pack) for clause, pack in rows}
    rendered = []
    for item in findings:
        view = finding_out(item)
        view.regulatory_context_quote = (item.finding.analysis or {}).get("regulation_quote")
        view.prior_regulatory_evidence = [
            PriorRegulatoryEvidenceOut.model_validate(ref)
            for ref in (item.finding.analysis or {}).get("prior_regulatory_evidence", [])
        ]
        for ref in refs[item.finding.id]:
            pair = source_clauses.get(ref["clause_id"])
            if pair is None:
                continue
            clause, pack = pair
            if pack.id not in summary.policy_pack_ids and (
                not ref.get("historical") or ref.get("policy_pack_id") != pack.id
            ):
                continue
            start, end = ref["start"] - clause.char_start, ref["end"] - clause.char_start
            if 0 <= start < end <= len(clause.text):
                view.additional_policy_evidence.append(
                    PolicyEvidenceOut(
                        clause_id=clause.id,
                        clause_number=clause.clause_number,
                        policy_name=pack.name,
                        policy_version=pack.version,
                        policy_pack_id=pack.id,
                        historical=bool(ref.get("historical")),
                        start=ref["start"],
                        end=ref["end"],
                        text=clause.text[start:end],
                    )
                )
        rendered.append(view)
    return AssessmentDetail(
        **summary.model_dump(),
        memo=assessment.memo,
        findings=rendered,
    )


@router.get("/assessments/{run_id}/steps", response_model=list[AgentStepOut])
async def get_steps(
    run_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> list[AgentStepOut]:
    """The full trace, for reloading a finished run's timeline."""
    assessment = await AssessmentRepository(session).get_by_run_id(run_id)
    if assessment is None:
        raise ApiError(404, "assessment_not_found", f"No assessment with run_id {run_id}.")
    runs = AgentRunRepository(session)
    agent_run = await runs.get_for_assessment(assessment.id)
    if agent_run is None:
        return []
    return [step_out(s) for s in await runs.list_steps(agent_run.id)]


@router.get("/assessments/findings/{finding_id}/review-history", response_model=ReviewHistoryOut)
async def review_history(
    finding_id: int,
    response: Response,
    offset: int = Query(0, ge=0),
    limit: int = Query(10, ge=1, le=30),
    session: AsyncSession = Depends(get_session),
) -> ReviewHistoryOut:
    finding = await session.get(Finding, finding_id)
    if finding is None:
        raise ApiError(404, "finding_not_found", f"No finding with id {finding_id}.")
    history = (finding.review or {}).get("history", [])
    end = max(0, len(history) - offset)
    page = reversed(history[max(0, end - limit) : end])
    response.headers["Cache-Control"] = "no-store"
    return ReviewHistoryOut(
        items=[ReviewRevisionOut.model_validate(entry) for entry in page], total=len(history)
    )


@router.post("/assessments/findings/{finding_id}/decision", response_model=FindingOut)
async def set_decision(
    finding_id: int,
    payload: DecisionRequest,
    session: AsyncSession = Depends(get_session),
) -> FindingOut:
    findings = FindingRepository(session)
    finding = await session.scalar(
        select(Finding).where(Finding.id == finding_id).with_for_update()
    )
    if finding is None:
        raise ApiError(404, "finding_not_found", f"No finding with id {finding_id}.")
    review = dict(finding.review or {})
    revision = review.get("revision", 0)
    if payload.revision is not None and revision != payload.revision:
        raise ApiError(409, "stale_review", "This finding was edited. Reload before saving again.")
    edits_action = bool(payload.model_fields_set & {"action_assignee", "action_closed"})
    if edits_action and payload.revision is None:
        raise ApiError(409, "stale_review", "Reload the current review before editing its action.")
    updates = payload.model_dump(
        mode="json", include={"notes", "proposed_text", "target_date"}, exclude_unset=True
    )
    if edits_action:
        assignee = (
            (payload.action_assignee or "").strip() or None
            if "action_assignee" in payload.model_fields_set
            else review.get("action_assignee")
        )
        closed = (
            payload.action_closed
            if payload.action_closed is not None
            else review.get("action_closed", False)
        )
        if closed and (not assignee or payload.decision is not AnalystDecision.ACCEPTED):
            raise ApiError(
                409,
                "action_not_ready",
                "Accept the finding and assign an action owner before closing.",
            )
        updates.update(action_assignee=assignee, action_closed=closed)
    elif review.get("action_closed") and payload.decision is not AnalystDecision.ACCEPTED:
        updates["action_closed"] = False
    clarification = payload.decision is AnalystDecision.PENDING and (
        payload.clarification_requested
        if payload.clarification_requested is not None
        else bool(review.get("clarification_requested"))
    )
    # A repeated click must not add a revision or move the time of the decision.
    repeat = (
        payload.decision is finding.analyst_decision
        and clarification == bool(review.get("clarification_requested"))
        and all(review.get(key) == value for key, value in updates.items())
    )
    if repeat:
        context = await findings.get_with_context(finding_id)
        if context is None:  # pragma: no cover - the row is locked above
            raise ApiError(404, "finding_not_found", f"No finding with id {finding_id}.")
        return finding_out(context)
    history = list(review.get("history", []))
    if revision:
        history.append(
            {
                "decision": finding.analyst_decision.value,
                "changed_at": finding.decided_at.isoformat() if finding.decided_at else None,
                **{key: value for key, value in review.items() if key != "history"},
            }
        )
    finding.review = {
        **review,
        **updates,
        "revision": revision + 1,
        "decision": payload.decision.value,
        "clarification_requested": clarification,
        "changed_at": datetime.now(UTC).isoformat(),
        "history": history,
    }
    decided_at = finding.decided_at
    same_decision = payload.decision is finding.analyst_decision
    await findings.set_decision(finding_id, payload.decision)
    if same_decision:  # notes or an action changed, not the decision
        finding.decided_at = decided_at
    await session.commit()
    context = await findings.get_with_context(finding_id)
    if context is None:  # pragma: no cover - the row was just written
        raise ApiError(404, "finding_not_found", f"No finding with id {finding_id}.")
    return finding_out(context)


@router.post(
    "/assessments/{run_id}/resume", response_model=CreateAssessmentResponse, status_code=202
)
async def resume_run(
    run_id: uuid.UUID,
    background: BackgroundTasks,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> CreateAssessmentResponse:
    await resume_assessment(session, run_id)
    background.add_task(run_assessment, run_id, settings)
    return CreateAssessmentResponse(run_id=run_id)


@router.post("/assessments/{run_id}/cancel")
async def cancel_assessment(
    run_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> dict[str, bool]:
    assessment = await request_cancellation(session, run_id)
    if assessment is None:
        raise ApiError(404, "assessment_not_found", "Assessment not found.")
    return {"cancel_requested": assessment.cancel_requested}


@router.get("/assessments/{run_id}/stream")
async def stream_assessment(run_id: uuid.UUID, request: Request) -> EventSourceResponse:
    """The live trace; see app.services.assessment_stream for the protocol."""
    events = trace_events(
        run_id,
        step_view=lambda step: step_out(step).model_dump(mode="json"),
        is_disconnected=request.is_disconnected,
    )
    return EventSourceResponse(events)


# --- views ----------------------------------------------------------------


def step_out(step: AgentStep) -> AgentStepOut:
    inputs: dict[str, Any] = step.inputs or {}
    outputs = step.outputs or {}
    return AgentStepOut(
        seq=step.seq,
        node=step.node,
        status=step.status,
        summary=step.summary,
        tokens=step.tokens_in + step.tokens_out,
        cost_usd=step.cost_usd,
        latency_ms=step.latency_ms,
        error=step.error,
        obligation_id=_int_or_none(inputs.get("obligation_id")),
        clause_number=inputs.get("clause_number"),
        attempt=_int_or_none(inputs.get("attempt")),
        started_at=step.started_at,
        finished_at=step.finished_at,
        receipts=_step_receipts(outputs.get("receipts")),
        quota_wait_seconds=outputs.get("quota_wait_seconds"),
        validation=outputs.get("validation"),
    )


def _step_receipts(value: object) -> list[HostedReceiptOut]:
    receipts: list[HostedReceiptOut] = []
    if isinstance(value, list):
        for raw in value:
            try:
                receipts.append(HostedReceiptOut.model_validate(raw))
            except ValidationError:
                continue  # Historical rows may predate the dispatch receipt contract.
    return receipts


def _stated_deadline(source: str) -> tuple[date | None, str | None]:
    matches = list(
        re.finditer(
            r"\b(?:no later than|on or before|by)\s+(\d{4}-\d{2}-\d{2})(?![\d-])",
            source,
            re.I,
        )
    )
    if len(matches) != 1:
        return None, None
    try:
        return date.fromisoformat(matches[0][1]), matches[0][0]
    except ValueError:
        return None, None


def finding_out(context: FindingContext) -> FindingOut:
    f = context.finding
    review = f.review or {}
    analysis = f.analysis or {}
    source_deadline, deadline_quote = _stated_deadline(context.obligation_text)
    return FindingOut(
        id=f.id,
        circular_id=context.circular_id,
        obligation_id=f.obligation_id,
        obligation_text=context.obligation_text,
        obligation_char_start=context.obligation_char_start,
        obligation_char_end=context.obligation_char_end,
        policy_clause_id=f.policy_clause_id,
        policy_pack_id=context.policy_pack_id,
        clause_number=context.clause_number,
        clause_heading=context.clause_heading,
        clause_text=context.clause_text,
        clause_char_start=context.clause_char_start,
        impact_type=f.impact_type,
        rationale=f.rationale,
        model_confidence=f.confidence,
        circular_span_start=f.circular_span_start,
        circular_span_end=f.circular_span_end,
        clause_span_start=f.clause_span_start,
        clause_span_end=f.clause_span_end,
        quote_status=f.quote_status,
        verification_note=f.verification_note,
        unlocated_quote=f.unlocated_quote,
        verification_attempts=f.verification_attempts,
        analyst_decision=f.analyst_decision,
        decided_at=f.decided_at,
        revision=review.get("revision", 0),
        notes=review.get("notes"),
        proposed_text=review.get("proposed_text"),
        target_date=review.get("target_date"),
        clarification_requested=review.get("clarification_requested", False),
        action_assignee=review.get("action_assignee"),
        action_closed=review.get("action_closed", False),
        source_deadline=source_deadline,
        source_deadline_quote=deadline_quote,
        draft_recommendation=analysis.get("draft"),
        receipts=analysis.get("receipts", []),
    )


async def _summaries(session: AsyncSession, rows: list[Assessment]) -> list[AssessmentSummary]:
    """Hydrate assessments with their circular, pack, run, and counts in batch."""
    ids = [a.id for a in rows]
    circular_ids = list({a.circular_id for a in rows})
    circulars = await CircularRepository(session).summaries(circular_ids)
    packs = await PolicyRepository(session).get_many_packs(list({a.policy_pack_id for a in rows}))
    runs = await AgentRunRepository(session).latest_for_assessments(ids)
    attempts: dict[int, dict[tuple[str, str], ProviderOut]] = {}
    if hosted_run_ids := [
        runs[a.id].id for a in rows if (a.analysis or {}).get("mode") == "auto" and a.id in runs
    ]:
        rows_with_receipts = await session.execute(
            select(AgentStep.agent_run_id, AgentStep.outputs["receipts"])
            .where(
                AgentStep.agent_run_id.in_(hosted_run_ids), AgentStep.outputs.has_key("receipts")
            )
            .order_by(AgentStep.agent_run_id, AgentStep.seq)
        )
        for run_pk, raw in rows_with_receipts:
            for receipt in _step_receipts(raw):
                attempts.setdefault(run_pk, {})[receipt.provider, receipt.model] = ProviderOut(
                    name=receipt.provider, model=receipt.model, deterministic=False
                )
    counts = await FindingRepository(session).counts(ids)
    obligation_counts = await ObligationRepository(session).counts_by_circular(circular_ids)

    out: list[AssessmentSummary] = []
    for a in rows:
        circular = circulars.get(a.circular_id)
        pack = packs.get(a.policy_pack_id)
        run = runs.get(a.id)
        analysis = a.analysis or {}
        out.append(
            AssessmentSummary(
                id=a.id,
                run_id=a.run_id,
                circular_id=a.circular_id,
                circular_number=circular[0] if circular else None,
                circular_title=circular[1] if circular else None,
                policy_pack_id=a.policy_pack_id,
                policy_pack_ids=analysis.get("policy_pack_ids") or [a.policy_pack_id],
                policy_pack_name=pack.name if pack else None,
                policy_pack_version=pack.version if pack else None,
                as_of=a.as_of_date,
                status=a.status,
                status_detail=a.error_reason,
                provider=_provider_out(run),
                graph_version=run.graph_version if run else None,
                usage=_usage_out(a),
                failed_tasks=a.failed_tasks,
                obligation_count=obligation_counts.get(a.circular_id, 0),
                counts=_counts_out(counts.get(a.id, FindingCounts())),
                created_at=a.created_at,
                completed_at=a.completed_at,
                cancel_requested=a.cancel_requested,
                can_resume=(
                    type((a.analysis or {}).get("batch_resume")) is int
                    and (a.analysis or {})["batch_resume"] < 3
                    and a.status.value in {"FAILED", "CAPPED"}
                ),
                mode=analysis.get("mode"),
                launch_receipts=analysis.get("memo_receipts", []),
                attempted_providers=list(attempts.get(run.id, {}).values()) if run else [],
            )
        )
    return out


def _provider_out(run: AgentRun | None) -> ProviderOut | None:
    if run is None or run.provider is None:
        return None
    return ProviderOut(
        name=run.provider, model=run.model, deterministic=run.provider == "deterministic"
    )


def _usage_out(assessment: Assessment) -> UsageOut:
    """Cost is unknown, not zero, when nothing that ran had a list price."""
    priced_nothing = assessment.unpriced_calls > 0 and assessment.total_cost_usd == 0
    return UsageOut(
        total_tokens=assessment.total_tokens,
        estimated_cost_usd=None if priced_nothing else assessment.total_cost_usd,
        cost_complete=assessment.unpriced_calls == 0,
        unpriced_calls=assessment.unpriced_calls,
    )


def _counts_out(counts: FindingCounts) -> FindingCountsOut:
    return FindingCountsOut(
        total=counts.total,
        assessed_obligations=counts.assessed_obligations,
        quote_verified=counts.by_quote_status.get(QuoteStatus.VERIFIED, 0),
        quote_failed=counts.by_quote_status.get(QuoteStatus.FAILED, 0),
        quote_not_applicable=counts.by_quote_status.get(QuoteStatus.NOT_APPLICABLE, 0),
        by_impact={impact: counts.by_impact.get(impact, 0) for impact in ImpactType},
        decision_pending=counts.by_decision.get(AnalystDecision.PENDING, 0),
        decision_accepted=counts.by_decision.get(AnalystDecision.ACCEPTED, 0),
        decision_rejected=counts.by_decision.get(AnalystDecision.REJECTED, 0),
    )


def _int_or_none(value: Any) -> int | None:
    return value if isinstance(value, int) else None
