"""Assessment graph nodes.

Control flow, and why it has this shape:

* ``plan_assessment`` loads the circular's obligations. They are independent —
  assessing one tells you nothing about the next — so they fan out.
* ``assess_obligation`` (the worker) ranks the policy pack's clauses against
  one obligation, judges each candidate above the relevance threshold, and
  verifies the judge's quotes. A grounding failure loops back to the judge up
  to ``MAX_VERIFICATION_RETRIES``; if the quotes still do not resolve, the
  judgement is stored as an *unverified* finding (quote status FAILED) so the
  analyst sees it rather than it vanishing. The worker persists its findings
  before returning, so a timeout or cap later in the run keeps them.
* ``synthesize_memo`` runs once, after the fan-in, over verified findings.

Every provider call first claims a slot from the shared ``CallBudget``; when
the call or token budget is spent, workers stop judging and the run ends
CAPPED with what it has. Errors that would fail every call the same way
(missing or rejected credentials, an unsupported provider) propagate and fail
the run; anything else fails only the task at hand, which is counted.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from datetime import datetime
from os import getenv
from threading import Event
from time import perf_counter
from typing import Any

from langgraph.types import Send
from pydantic import ValidationError

from app.ai.extraction.schemas import JudgedImpact, json_schema_for
from app.ai.gateway import GatewayError, LLMGateway, LLMResponse
from app.ai.graph.budget import BudgetExhausted, CallBudget
from app.ai.graph.hosted_analysis import (
    PriorRegulation,
    add_regulatory_context,
    complete_assessment,
    prior_regulatory_obligations,
    reserve_assessment,
    source_metadata,
)
from app.ai.graph.state import AssessmentState, FindingDraft, ObligationTask
from app.ai.graph.tracing import StepRecord, Tracer
from app.ai.hosted_dispatch import RunBudget
from app.ai.prompts import render_prompt
from app.ai.retrieval.embeddings import embed_queries
from app.ai.retrieval.execution import run_embedding, run_reranker
from app.ai.retrieval.fusion import reciprocal_rank_fusion
from app.ai.verification.claims import Facts
from app.ai.verification.grounding import GroundingResult, verify_judgement
from app.core.config import Settings
from app.core.logging import get_logger
from app.db.models.enums import ImpactType, QuoteStatus
from app.db.models.policy import PolicyClause
from app.db.session import get_sessionmaker
from app.repositories.assessments import FindingRepository
from app.repositories.circulars import CircularRepository
from app.repositories.obligations import ObligationRepository
from app.repositories.policy import PolicyRepository, clause_references
from app.services.hosted_mode import assessment_sources_allowed

log = get_logger("app.ai.graph.nodes")

_JUDGE_SCHEMA = json_schema_for(JudgedImpact)
# How many candidate clauses each obligation is judged against.
_CLAUSES_PER_OBLIGATION = 3
# Measured against the exhaustive four-obligation development fixture.
_POLICY_SHORTLIST = 8
# Gateway failure modes that would recur on every call: surface them as a run
# failure rather than as a run full of empty results.
FATAL_GATEWAY_CODES = frozenset(
    {"missing_api_key", "invalid_api_key", "invalid_request", "unsupported"}
)
# Findings the memo may describe: verified judgements, and retrieval
# no-matches (a statement about the policy pack, with no quote to verify).
_MEMO_ELIGIBLE = (QuoteStatus.VERIFIED.value, QuoteStatus.NOT_APPLICABLE.value)


@dataclass
class GraphContext:
    """Dependencies the nodes need, injected once when the graph is built."""

    gateway: LLMGateway
    settings: Settings
    tracer: Tracer
    budget: CallBudget
    # Tasks that failed outright. Kept here as well as in the graph state so
    # it survives a timeout, which discards the state.
    failed_tasks: int = 0
    hosted: bool = False
    run_id: str = ""
    cancel: Event = field(default_factory=Event)
    dispatch_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    rank_slots: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(2))
    memo_receipts: list[dict[str, object]] = field(default_factory=list)
    deadline: datetime | None = None
    hosted_budget: RunBudget | None = None
    hosted_error: str | None = None
    hosted_candidates: dict[int, list[RankedClause]] = field(default_factory=dict)
    policy_pack_ids: tuple[int, ...] = ()
    previous_findings: dict[int, tuple[str, tuple[int, ...], tuple[int, ...]]] = field(
        default_factory=dict
    )
    prior_regulation: list[PriorRegulation] = field(default_factory=list)
    historical_policy_pack_ids: tuple[int, ...] = ()
    historical_policy_candidates: dict[int, list[RankedClause]] = field(default_factory=dict)
    policy_clause_count: int = 0
    policy_vectors: dict[str, list[float]] = field(default_factory=dict)
    hosted_quota_wait_s: float = 0.0
    # Every current clause of the selected manuals, so an exception is not missed.
    current_clauses: list[RankedClause] = field(default_factory=list)
    previous_statements: list[str] = field(default_factory=list)
    previous_facts: list[Facts] = field(default_factory=list)
    # What the application holds about the sources, for the figure check.
    source_references: tuple[str, ...] = ()
    source_dates: tuple[str, ...] = ()


# --- plan ---------------------------------------------------------------


async def plan_assessment(state: AssessmentState, ctx: GraphContext) -> dict[str, Any]:
    """Load the circular's obligations; the conditional edge fans them out."""
    async with ctx.tracer.step("plan_assessment", {"circular_id": state["circular_id"]}) as step:
        async with get_sessionmaker()() as session:
            obligations = await ObligationRepository(session).list_for_circular(
                state["circular_id"]
            )

        tasks: list[ObligationTask] = [
            ObligationTask(
                obligation_id=o.id,
                text=o.text,
                actor=o.actor,
                char_start=o.char_start,
                char_end=o.char_end,
            )
            for o in obligations
            if o.id not in ctx.previous_findings
        ]
        if ctx.hosted and tasks:
            async with get_sessionmaker()() as session:
                await add_regulatory_context(
                    session, tasks, {row.id: row.paragraph_id for row in obligations}
                )
        step.summary = f"Planned {len(tasks)} obligation(s) to assess"
        step.outputs = {"obligation_count": len(tasks)}
        if ctx.hosted:
            await reserve_assessment(ctx, tasks)
        if tasks and not ctx.hosted_error and not ctx.cancel.is_set():
            policy_pack_ids = ctx.policy_pack_ids or (state["policy_pack_id"],)
            async with get_sessionmaker()() as session:
                repo = PolicyRepository(session)
                counts = await repo.clause_counts(list(policy_pack_ids))
                if (
                    ctx.hosted
                    and (as_of := state.get("as_of")) is not None
                    and getenv("REGDELTA_WORKSPACE") == "synthetic"
                ):
                    ctx.historical_policy_pack_ids = await repo.approved_predecessors(
                        policy_pack_ids, as_of
                    )
            ctx.policy_clause_count = sum(counts.values())
            step.outputs["eligible_policy_clauses"] = ctx.policy_clause_count
            step.outputs["historical_policy_pack_ids"] = list(ctx.historical_policy_pack_ids)
            if ctx.policy_clause_count > _POLICY_SHORTLIST or ctx.historical_policy_pack_ids:
                started = perf_counter()
                queries = list(dict.fromkeys(task["text"] for task in tasks))
                vectors = await run_embedding(embed_queries, queries)
                ctx.policy_vectors = dict(zip(queries, vectors, strict=True))
                step.outputs["batch_embedding_ms"] = round((perf_counter() - started) * 1000, 1)
        return {"obligations": tasks}


def fan_out(state: AssessmentState) -> list[Send]:
    """One ``Send`` per obligation — the parallel branch the brief specifies."""
    return [
        Send(
            "assess_obligation",
            {
                "task": task,
                "assessment_id": state["assessment_id"],
                "policy_pack_id": state["policy_pack_id"],
            },
        )
        for task in state.get("obligations", [])
    ]


# --- worker -------------------------------------------------------------


@dataclass(frozen=True)
class RankedClause:
    id: int
    clause_number: str
    text: str
    char_start: int
    score: float
    policy_pack_id: int | None = None
    order_index: int | None = None
    heading_path: str | None = None
    expansion_reason: str | None = None


def _ranked_clause(clause: PolicyClause, score: float, reason: str | None = None) -> RankedClause:
    return RankedClause(
        clause.id,
        clause.clause_number,
        clause.text,
        clause.char_start,
        score,
        clause.policy_pack_id,
        clause.order_index,
        clause.heading_path,
        reason,
    )


def with_policy_context(
    ranked: list[RankedClause], anchors: list[RankedClause]
) -> list[RankedClause]:
    """Add neighbouring clauses only from the same pinned section and pack."""
    positions = {
        (anchor.policy_pack_id, anchor.heading_path, anchor.order_index + delta)
        for anchor in anchors
        if anchor.policy_pack_id is not None and anchor.order_index is not None
        for delta in (-1, 1)
    }
    anchor_ids = {clause.id for clause in anchors}
    return [
        *anchors,
        *sorted(
            (
                clause
                for clause in ranked
                if clause.id not in anchor_ids
                and (clause.policy_pack_id, clause.heading_path, clause.order_index) in positions
            ),
            key=lambda clause: clause.char_start,
        ),
    ]


async def assess_obligation(payload: dict[str, Any], ctx: GraphContext) -> dict[str, Any]:
    """Rank clauses for one obligation, judge the candidates, persist the results."""
    task: ObligationTask = payload["task"]
    if ctx.cancel.is_set() or ctx.hosted_error:
        return {}

    try:
        async with ctx.tracer.step(
            "retrieve_clauses",
            {"obligation_id": task["obligation_id"]},
        ) as step:
            queued = perf_counter()
            async with ctx.rank_slots:
                if ctx.cancel.is_set():
                    return {}
                step.outputs["slot_wait_ms"] = round((perf_counter() - queued) * 1000, 1)
                ranked, context = await _rank_clauses(
                    task, ctx.policy_pack_ids or (payload["policy_pack_id"],), step, ctx
                )
                if ctx.cancel.is_set():
                    step.summary = "Canceled before retrieval completed."
                    return {}
            threshold = ctx.settings.relevance_threshold
            candidates = [c for c in ranked[:_CLAUSES_PER_OBLIGATION] if c.score >= threshold]
            step.summary = (
                f"{len(candidates)} clause(s) at or above the {threshold:.2f} threshold"
                if ranked
                else "No suitable policy candidate was retrieved"
            )
            step.outputs.update(
                candidates=[
                    {"clause": c.clause_number, "score": round(c.score, 4)} for c in candidates
                ],
                best_below_threshold=_best_below(ranked, threshold),
            )
    except Exception:
        # The step itself recorded the error; one failed task, not a failed run.
        log.exception("graph.retrieval_failed", extra={"obligation_id": task["obligation_id"]})
        ctx.failed_tasks += 1
        return {"failed_tasks": 1}

    if ctx.cancel.is_set():
        return {}
    if ctx.hosted:
        anchors = candidates or ranked[:1]
        ctx.hosted_candidates[task["obligation_id"]] = [*anchors, *context]
        return {}

    drafts: list[FindingDraft] = []
    failed = 0
    if not candidates:
        drafts.append(_no_candidate_draft(task, ranked, ctx.settings.relevance_threshold))
    for clause in candidates:
        if ctx.budget.exhausted or ctx.cancel.is_set():
            break
        outcome = await judge_and_verify(task, clause, ctx)
        if outcome.draft is not None:
            drafts.append(outcome.draft)
        failed += int(outcome.failed)

    if drafts:
        drafts = [_consolidate_rule_drafts(drafts, [*(candidates or ranked[:1]), *context])]
        await _persist(payload["assessment_id"], drafts)
    ctx.failed_tasks += failed
    return {"findings": drafts, "failed_tasks": failed}


def _consolidate_rule_drafts(
    drafts: list[FindingDraft], evidence: list[RankedClause]
) -> FindingDraft:
    """Keep one review row and preserve all exact policy references."""
    located = [draft for draft in drafts if draft["quote_status"] == QuoteStatus.VERIFIED.value]
    material = [draft for draft in located if draft["impact_type"] != ImpactType.NO_MATCH.value]
    selected = (material or located or drafts)[0].copy()
    if len(material) > 1 or (
        selected["impact_type"] == ImpactType.ALREADY_COVERED.value and len(evidence) > 1
    ):
        selected["impact_type"] = ImpactType.NO_MATCH.value
        selected["rationale"] = (
            "Several related policy passages need analyst review. Check their scope, "
            "conditions and exceptions before recording coverage or proposing a change."
        )
    selected["confidence"] = None
    if evidence:
        selected["analysis"] = {
            "policy_evidence": [
                {
                    "clause_id": clause.id,
                    "policy_pack_id": clause.policy_pack_id,
                    "start": clause.char_start,
                    "end": clause.char_start + len(clause.text),
                }
                for clause in evidence
            ]
        }
    return selected


async def _rank_clauses(
    task: ObligationTask, policy_pack_ids: tuple[int, ...], step: StepRecord, ctx: GraphContext
) -> tuple[list[RankedClause], list[RankedClause]]:
    """Shortlist within all selected versions, then score and restore source context."""
    from app.ai.retrieval.reranker import rerank

    started = perf_counter()
    historical_rows = []
    async with get_sessionmaker()() as session:
        repo = PolicyRepository(session)
        vector = ctx.policy_vectors.get(task["text"])
        clause_ids = None
        if vector is not None and ctx.policy_clause_count > _POLICY_SHORTLIST:
            rankings = await repo.candidate_clause_ids(policy_pack_ids, task["text"], vector)
            fused = reciprocal_rank_fusion(rankings, k=ctx.settings.rrf_k)
            ids = dict.fromkeys(
                [*rankings.get("exact_reference", []), *(entry.chunk_id for entry in fused)]
            )
            clause_ids = list(ids)[:_POLICY_SHORTLIST]
        clauses = await repo.evidence_clauses(policy_pack_ids, clause_ids=clause_ids)
        if vector is not None and ctx.historical_policy_pack_ids:
            history = await repo.candidate_clause_ids(
                ctx.historical_policy_pack_ids, task["text"], vector
            )
            historical_rank = reciprocal_rank_fusion(history, k=ctx.settings.rrf_k)[:2]
            historical_rows = await repo.evidence_clauses(
                ctx.historical_policy_pack_ids,
                clause_ids=[entry.chunk_id for entry in historical_rank],
            )
    if historical_rows:
        ctx.historical_policy_candidates[task["obligation_id"]] = [
            _ranked_clause(row, 0.0, "previous_policy_version") for row in historical_rows
        ]
    step.outputs.update(
        candidate_sql_ms=round((perf_counter() - started) * 1000, 1),
        eligible_policy_pack_ids=list(policy_pack_ids),
        pair_count=len({clause.text for clause in clauses}),
        shortlist_count=len(clauses),
    )
    if not clauses or ctx.cancel.is_set():
        return [], []

    # Reranking is a synchronous CPU call; inline it would block the event
    # loop that also serves the live trace stream.
    passages = [(clause.id, clause.text) for clause in clauses]
    queued = perf_counter()

    def score() -> tuple[list[tuple[int, float]], float, float]:
        started = perf_counter()
        ranked = rerank(task["text"], passages, cancelled=ctx.cancel.is_set)
        return ranked, started - queued, perf_counter() - started

    scored, queue_seconds, rerank_seconds = await run_reranker(score)
    step.outputs.update(
        executor_wait_ms=round(queue_seconds * 1000, 1),
        rerank_ms=round(rerank_seconds * 1000, 1),
    )
    by_id = {c.id: c for c in clauses}
    ranked = [_ranked_clause(by_id[clause_id], score) for clause_id, score in scored]
    context: list[RankedClause] = []
    if ranked and not ctx.cancel.is_set():
        anchors = [
            clause
            for clause in ranked[:_CLAUSES_PER_OBLIGATION]
            if clause.score >= ctx.settings.relevance_threshold
        ] or ranked[:1]
        start = perf_counter()
        context = await _policy_context(policy_pack_ids, anchors)
        step.outputs["context_sql_ms"] = round((perf_counter() - start) * 1000, 1)
        step.outputs["context_clause_count"] = len(context)
    return ranked, context


async def _policy_context(
    pack_ids: tuple[int, ...], anchors: list[RankedClause]
) -> list[RankedClause]:
    """Locate neighbours and cited sections without cross-encoding them again."""
    positions = {
        (anchor.policy_pack_id, anchor.order_index + delta)
        for anchor in anchors
        if anchor.policy_pack_id is not None and anchor.order_index is not None
        for delta in (-1, 1)
    }
    references = {
        (anchor.policy_pack_id, number)
        for anchor in anchors
        if anchor.policy_pack_id is not None
        for number in sorted(clause_references(anchor.text))[:3]
    }
    async with get_sessionmaker()() as session:
        clauses = await PolicyRepository(session).evidence_clauses(
            pack_ids, positions=positions, references=references
        )
    anchor_ids = {anchor.id for anchor in anchors}
    available = [
        _ranked_clause(
            row,
            0.0,
            "explicit_reference"
            if (row.policy_pack_id, row.clause_number.upper()) in references
            else "adjacent_same_section",
        )
        for row in clauses
        if row.id not in anchor_ids
    ]
    adjacent_ids = {row.id for row in with_policy_context(available, anchors)[len(anchors) :]}
    return [
        row
        for row in available
        if row.id in adjacent_ids or row.expansion_reason == "explicit_reference"
    ]


def _best_below(ranked: list[RankedClause], threshold: float) -> dict[str, Any] | None:
    below = [c for c in ranked if c.score < threshold]
    if not below:
        return None
    return {"clause": below[0].clause_number, "score": round(below[0].score, 4)}


def _no_candidate_draft(
    task: ObligationTask, ranked: list[RankedClause], threshold: float
) -> FindingDraft:
    """A retrieval-level no-match: no clause was close enough to judge."""
    if ranked:
        closest = ranked[0]
        detail = f" The closest was {closest.clause_number} at {closest.score:.2f}."
    else:
        detail = " The selected versions supplied no candidate passages."
    return FindingDraft(
        obligation_id=task["obligation_id"],
        policy_clause_id=None,
        clause_number=None,
        impact_type=ImpactType.NO_MATCH.value,
        rationale=(
            "No retrieved policy clause scored at or above the relevance threshold "
            f"({threshold:.2f}) for this obligation, so no judgement was made.{detail}"
        ),
        confidence=None,
        circular_span_start=None,
        circular_span_end=None,
        clause_span_start=None,
        clause_span_end=None,
        quote_status=QuoteStatus.NOT_APPLICABLE.value,
        verification_note=None,
        unlocated_quote=None,
        verification_attempts=0,
    )


async def _persist(assessment_id: int, drafts: list[FindingDraft]) -> None:
    async with get_sessionmaker()() as session:
        await FindingRepository(session).add_drafts(assessment_id, drafts)
        await session.commit()


@dataclass(frozen=True)
class JudgeOutcome:
    """A finding (verified or not), or a task that failed without one."""

    draft: FindingDraft | None
    failed: bool = False


async def judge_and_verify(
    task: ObligationTask, clause: RankedClause, ctx: GraphContext
) -> JudgeOutcome:
    """Judge one (obligation, clause) pair and verify its quotes.

    Up to ``max_verification_retries`` re-judgements are made when a quote does
    not resolve, each told which quote failed. A judgement whose quotes never
    resolve is returned as a FAILED-quote draft, not dropped.
    """
    feedback: str | None = None
    last: tuple[JudgedImpact, str] | None = None
    attempts = 0

    while attempts <= ctx.settings.max_verification_retries:
        attempts += 1
        try:
            async with ctx.tracer.step(
                "judge_impact",
                {
                    "obligation_id": task["obligation_id"],
                    "clause_number": clause.clause_number,
                    "attempt": attempts,
                },
            ) as step:
                # The provider call is synchronous network I/O; run it off the
                # event loop so the live trace stream keeps updating.
                judged, error = await asyncio.to_thread(_judge, task, clause, ctx, feedback, step)
                if judged is None:
                    step.summary = f"Judge failed: {error}"
                    step.outputs = {"error": error}
                else:
                    step.summary = (
                        f"{judged.impact_type.value} (model score {judged.confidence:.2f})"
                    )
                    step.outputs = {
                        "impact_type": judged.impact_type.value,
                        "confidence": judged.confidence,
                    }
        except BudgetExhausted:
            if last is None:
                return JudgeOutcome(None)
            return JudgeOutcome(_unverified(task, clause, last, attempts - 1))

        if judged is None:
            return JudgeOutcome(None, failed=True)

        async with ctx.tracer.step(
            "verify_grounding",
            {"obligation_id": task["obligation_id"], "attempt": attempts},
        ) as step:
            draft, problem = _verify(task, clause, judged, attempts)
            step.summary = "Quotes located in source" if draft else f"Quote not located: {problem}"
            step.outputs = {"quotes_located": draft is not None, "problem": problem}

        if draft is not None:
            return JudgeOutcome(draft)
        last = (judged, problem or "a quote could not be located")
        feedback = problem

    log.warning(
        "graph.quote_unverified",
        extra={"obligation_id": task["obligation_id"], "clause": clause.clause_number},
    )
    return JudgeOutcome(_unverified(task, clause, last, attempts) if last else None)


def _call(ctx: GraphContext, step: StepRecord, prompt: str) -> LLMResponse:
    """One budgeted, accounted provider call for the judge."""
    ctx.budget.acquire()
    response = ctx.gateway.complete(prompt, json_schema=_JUDGE_SCHEMA)
    ctx.budget.record(response)
    step.add_call(response)
    return response


def _judge(
    task: ObligationTask,
    clause: RankedClause,
    ctx: GraphContext,
    feedback: str | None,
    step: StepRecord,
) -> tuple[JudgedImpact | None, str | None]:
    """One judgement, with schema validation and a single repair attempt."""
    prompt = render_prompt(
        "judge_impact",
        obligation=task["text"],
        clause=clause.text,
        clause_number=clause.clause_number,
    )
    if feedback:
        prompt += (
            "\n\n## Previous attempt was not grounded\n\n"
            f"{feedback}\n\n"
            "Quote exactly from the material above this time."
        )

    try:
        response = _call(ctx, step, prompt)
    except GatewayError as exc:
        if exc.code in FATAL_GATEWAY_CODES:
            raise
        return None, f"gateway: {exc.human_message}"
    if response.refused:
        return None, "provider refused"

    try:
        return JudgedImpact.model_validate_json(response.text), None
    except ValueError as exc:  # pydantic.ValidationError subclasses ValueError
        error = _short_error(exc)

    repair_prompt = (
        f"{prompt}\n\n## Repair required\n\nYour previous response did not "
        f"satisfy the schema.\n\nResponse:\n{response.text[:1500]}\n\n"
        f"Error:\n{error}\n\nReturn corrected JSON only."
    )
    try:
        repair = _call(ctx, step, repair_prompt)
    except GatewayError as exc:
        if exc.code in FATAL_GATEWAY_CODES:
            raise
        return None, f"gateway during repair: {exc.human_message}"
    try:
        return JudgedImpact.model_validate_json(repair.text), None
    except ValueError as exc:
        return None, f"schema violation after repair: {_short_error(exc)}"


def _short_error(exc: ValueError) -> str:
    if isinstance(exc, ValidationError) and exc.errors():
        first = exc.errors()[0]
        location = ".".join(str(part) for part in first.get("loc", ()))
        return f"{location}: {first.get('msg', 'invalid')}" if location else first.get("msg", "")
    return str(exc)[:300]


def _verify(
    task: ObligationTask,
    clause: RankedClause,
    judged: JudgedImpact,
    attempts: int,
) -> tuple[FindingDraft | None, str | None]:
    """Layer 1 groundedness — see app/ai/verification/grounding.py."""
    result = _ground(task, clause, judged)
    if not result.grounded:
        return None, result.problem
    return _draft(task, clause, judged, attempts, QuoteStatus.VERIFIED, None, result), None


def _unverified(
    task: ObligationTask,
    clause: RankedClause,
    last: tuple[JudgedImpact, str],
    attempts: int,
) -> FindingDraft:
    judged, problem = last
    result = _ground(task, clause, judged)
    return _draft(task, clause, judged, attempts, QuoteStatus.FAILED, problem, result)


def _ground(task: ObligationTask, clause: RankedClause, judged: JudgedImpact) -> GroundingResult:
    return verify_judgement(
        judged,
        obligation_text=task["text"],
        obligation_char_start=task["char_start"],
        clause_text=clause.text,
        clause_char_start=clause.char_start,
    )


def _draft(
    task: ObligationTask,
    clause: RankedClause,
    judged: JudgedImpact,
    attempts: int,
    status: QuoteStatus,
    note: str | None,
    result: GroundingResult,
) -> FindingDraft:
    """A finding from a judgement; only quotes that resolved get offsets."""
    circular, clause_span = result.circular_span, result.clause_span
    unlocated = None
    if status is QuoteStatus.FAILED:
        unlocated = judged.circular_span if circular is None else judged.clause_span
    return FindingDraft(
        obligation_id=task["obligation_id"],
        policy_clause_id=clause.id,
        clause_number=clause.clause_number,
        impact_type=judged.impact_type.value,
        rationale=judged.rationale,
        confidence=judged.confidence,
        circular_span_start=circular.char_start if circular else None,
        circular_span_end=circular.char_end if circular else None,
        clause_span_start=clause_span.char_start if clause_span else None,
        clause_span_end=clause_span.char_end if clause_span else None,
        quote_status=status.value,
        verification_note=note,
        unlocated_quote=unlocated or None,
        verification_attempts=attempts,
    )


# --- synthesis ----------------------------------------------------------


async def synthesize_memo(state: AssessmentState, ctx: GraphContext) -> dict[str, Any]:
    """Write the analyst-facing memo.

    It covers the findings whose quotes were located in their sources and the
    obligations no clause matched. A located quote shows the quoted text
    exists, not that the judgement is right, so the memo is told which is
    which and never calls a finding verified.
    """
    findings = [f for f in state.get("findings", []) if f["quote_status"] in _MEMO_ELIGIBLE]

    async with ctx.tracer.step("synthesize_memo", {"finding_count": len(findings)}) as step:
        if ctx.cancel.is_set():
            return {}
        if ctx.hosted:
            if not ctx.hosted_error:
                async with get_sessionmaker()() as session:
                    if not await assessment_sources_allowed(
                        session, state["circular_id"], ctx.policy_pack_ids
                    ):
                        ctx.hosted_error = "Indexed source eligibility changed during retrieval."
                    else:
                        ctx.current_clauses = [
                            _ranked_clause(row, 0.0)
                            for row in await PolicyRepository(session).evidence_clauses(
                                ctx.policy_pack_ids or (state["policy_pack_id"],)
                            )
                        ]
                        ctx.source_references, ctx.source_dates = await source_metadata(
                            session,
                            state["circular_id"],
                            ctx.policy_pack_ids or (state["policy_pack_id"],),
                            state.get("as_of"),
                        )
                        if (as_of := state.get("as_of")) is not None:
                            ctx.prior_regulation = await prior_regulatory_obligations(
                                session, state["circular_id"], as_of
                            )

            async def persist_batch(drafts: list[FindingDraft]) -> None:
                await _persist(state["assessment_id"], drafts)

            drafts, memo, note = await complete_assessment(
                ctx, state.get("obligations", []), state["circular_id"], persist_batch
            )
            step.outputs = {
                "receipts": ctx.memo_receipts,
                "validation": "passed" if memo and not note else "incomplete",
                "quota_wait_seconds": round(ctx.hosted_quota_wait_s, 3),
                "validated_findings": len(drafts),
            }
            step.tokens_in = sum(int(str(r.get("tokens_in") or 0)) for r in ctx.memo_receipts)
            step.tokens_out = sum(int(str(r.get("tokens_out") or 0)) for r in ctx.memo_receipts)
            if ctx.memo_receipts:
                step.cost_usd = None
            step.summary = note or "Hosted executive summary passed reference validation."
            return {"memo": memo, "memo_note": note}
        if not findings:
            step.summary = "No finding with located quotes or a no-match result; memo skipped"
            return {
                "memo": None,
                "memo_note": "No finding had its quotes located, so no memo was written.",
            }

        async with get_sessionmaker()() as session:
            circular = await CircularRepository(session).get(state["circular_id"])

        rendered = json.dumps(
            [
                {
                    "clause": f["clause_number"],
                    "impact": f["impact_type"],
                    "quotes": (
                        "located"
                        if f["quote_status"] == QuoteStatus.VERIFIED.value
                        else "none (no clause to compare)"
                    ),
                    "rationale": f["rationale"],
                }
                for f in findings
            ],
            indent=2,
        )
        prompt = render_prompt(
            "synthesize_memo",
            findings=rendered,
            circular_number=circular.circular_number if circular else "",
            circular_title=circular.title if circular else "",
        )

        try:
            ctx.budget.acquire()
            response = await asyncio.to_thread(ctx.gateway.complete, prompt, max_tokens=4000)
        except BudgetExhausted:
            step.summary = "Budget spent before the memo; memo skipped"
            return {"memo": None, "memo_note": None}
        except GatewayError as exc:
            if exc.code in FATAL_GATEWAY_CODES:
                raise
            step.summary = f"Memo failed: {exc.human_message}"
            return {
                "memo": None,
                "memo_note": f"The memo could not be written: {exc.human_message}",
            }

        ctx.budget.record(response)
        step.add_call(response)
        step.summary = f"Memo written ({len(response.text)} chars)"
        return {"memo": response.text, "memo_note": None}
