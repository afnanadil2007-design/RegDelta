"""Structured comparison and synthesis inside the assessment graph."""

import asyncio
import re
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime
from time import monotonic
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.ai.graph.budget import BudgetExhausted
from app.ai.graph.state import FindingDraft, ObligationTask
from app.ai.hosted_dispatch import (
    AnalysisRequest,
    AnalysisResult,
    BudgetStage,
    EvidenceSlice,
    request_token_ceiling,
    reserve_run,
)
from app.ai.hosted_ledger import HostedLedger
from app.ai.verification import claims
from app.ai.verification.grounding import unsupported_figures
from app.core.logging import get_logger
from app.db.models.corpus import Circular, Obligation, Paragraph, Supersession
from app.db.models.documents import LibraryDocument
from app.db.models.enums import ImpactType, QuoteStatus
from app.repositories.temporal import circular_exclusion
from app.services.hosted_mode import mode_allows_dispatch, synthetic_sources_allowed

if TYPE_CHECKING:
    from app.ai.graph.nodes import GraphContext, RankedClause

log = get_logger("app.ai.graph.hosted_analysis")


class CompactFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    obligation_id: str
    policy_ids: list[str] = Field(max_length=8)
    regulation_ids: list[str] = Field(default_factory=list, max_length=4)
    impact: ImpactType
    rationale: str = Field(min_length=8, max_length=900)
    draft: str = Field(max_length=700)


class CompactAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    findings: list[CompactFinding] = Field(min_length=1, max_length=4)
    summary: str = Field(min_length=8, max_length=1000)
    finding_refs: list[str] = Field(min_length=1, max_length=4)


@dataclass(frozen=True)
class PriorRegulation:
    obligation_id: int
    circular_id: int
    number: str
    text: str
    start: int
    end: int


async def add_regulatory_context(
    session: AsyncSession, tasks: list[ObligationTask], paragraph_ids: dict[int, int]
) -> None:
    """Give a duty its whole paragraph when the rest of it limits or extends the duty."""
    rows = await session.scalars(
        select(Paragraph).where(Paragraph.id.in_(list(paragraph_ids.values())))
    )
    paragraphs = {paragraph.id: paragraph for paragraph in rows}
    for task in tasks:
        paragraph = paragraphs.get(paragraph_ids[task["obligation_id"]])
        if paragraph is None:
            continue
        start = task["char_start"] - paragraph.char_start
        end = start + len(task["text"])
        neighbour = paragraph.text[:start] + " " + paragraph.text[end:]
        if paragraph.text[start:end] == task["text"] and (
            claims.EXCEPTION.search(neighbour) or re.search(r"\binclude\b", neighbour, re.I)
        ):
            task["regulatory_context"] = (paragraph.text, paragraph.char_start, paragraph.char_end)


async def prior_regulatory_obligations(
    session: AsyncSession, circular_id: int, day: date
) -> list[PriorRegulation]:
    document = aliased(LibraryDocument)
    predecessor = select(LibraryDocument.previous_circular_id).where(
        LibraryDocument.circular_id == circular_id
    )
    effective_edges = (
        select(Supersession.superseded_circular_id)
        .join(Paragraph, Supersession.evidence_paragraph_id == Paragraph.id)
        .where(
            Supersession.superseding_circular_id == circular_id,
            Supersession.resolved.is_(True),
            Supersession.effective_date_source.in_(("explicit_date", "issue_date_from_source")),
            Supersession.effective_date <= day,
            Paragraph.circular_id == circular_id,
        )
    )
    rows = await session.execute(
        select(Obligation, Circular, document)
        .join(Circular, Circular.id == Obligation.circular_id)
        .outerjoin(document, document.circular_id == Circular.id)
        .where(
            Circular.id != circular_id,
            circular_exclusion(day, include_out_of_force=True).is_(None),
            or_(Circular.id.in_(predecessor), Circular.id.in_(effective_edges)),
        )
        .order_by(Circular.id, Obligation.char_start)
    )
    return [
        PriorRegulation(
            o.id, circular.id, circular.circular_number, o.text, o.char_start, o.char_end
        )
        for o, circular, upload in rows
        if synthetic_sources_allowed([circular], [], [upload] if upload else [])
    ]


class ExecutiveSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: str = Field(min_length=8, max_length=1800)


ASSESSMENT_TOKENS = 7500
# Medium-effort reasoning counts here too. A four-obligation batch must still fit the envelope.
_OUTPUT_TOKENS = 2000
_POLICY_EXCERPT_LIMIT = 1800
_MAX_BATCH_OBLIGATIONS = 4
_MAX_STAGE_EVIDENCE = 12
# Sourced facts of one batch as the synthesis reads them; reserved at this size.
_DIGEST_LIMIT = 1600
FALLBACK_NOTE = (
    "The model's narrative did not pass the source checks. The summary is assembled from the "
    "checked findings."
)
# The provider answered but the answer was unusable. Capacity failures are not in this list.
_BAD_OUTPUT = {"invalid_structured_output", "incomplete_generation", "invalid_response"}
_DRAFTED = (ImpactType.MODIFIED, ImpactType.CONFLICT, ImpactType.NEW_REQUIREMENT)


async def source_metadata(
    session: AsyncSession, circular_id: int, policy_pack_ids: tuple[int, ...], as_of: date | None
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Circular references and document dates a narrative may name without quoting them."""
    circular = await session.get(Circular, circular_id)
    uploads = await session.execute(
        select(LibraryDocument.effective_from).where(
            or_(
                LibraryDocument.circular_id == circular_id,
                LibraryDocument.policy_pack_id.in_(policy_pack_ids),
            )
        )
    )
    dates = [as_of, circular.issue_date if circular else None, *uploads.scalars()]
    references = (circular.circular_number,) if circular and circular.circular_number else ()
    return references, tuple(day.isoformat() for day in dates if day)


async def reserve_assessment(ctx: "GraphContext", tasks: list[ObligationTask]) -> None:
    """Check configuration before retrieval. Reserve measured stages once evidence is assembled."""
    if not tasks and not ctx.previous_findings:
        ctx.hosted_error = "The circular has no indexed obligations to assess."
        return
    if not await mode_allows_dispatch() or ctx.cancel.is_set():
        ctx.hosted_error = "Hosted mode was revoked."
        return
    statuses = await asyncio.to_thread(ctx.gateway.hosted_status, ctx.settings.postgres_db)
    groq = next(row for row in statuses if row["provider"] == "groq")
    if groq["status"] in {"blocked", "invalid_key"}:
        ctx.hosted_error = f"Hosted analysis is unavailable ({groq['reason']})."
        return
    minimum_batches = max(1, (len(tasks) + _MAX_BATCH_OBLIGATIONS - 1) // _MAX_BATCH_OBLIGATIONS)
    minimum = tuple(
        BudgetStage(f"{ctx.run_id}:check:{i}", "comparison", _OUTPUT_TOKENS + 1, _OUTPUT_TOKENS)
        for i in range(minimum_batches)
    )
    capacity = await asyncio.to_thread(
        reserve_run,
        ctx.settings,
        ctx.run_id,
        ctx.settings.postgres_db,
        frozenset({"synthetic"}),
        minimum,
        deadline=ctx.deadline,
        allow_fallback=True,
        check_only=True,
    )
    if capacity.failure:
        ctx.hosted_error = (
            f"The provider cannot admit even {minimum_batches} comparison requests "
            f"before retrieval ({capacity.failure}). Retry when capacity returns."
        )


async def _reserve_batches(
    ctx: "GraphContext", requests: list[AnalysisRequest[BaseModel]]
) -> str | None:
    stages = tuple(
        BudgetStage(
            request.request_id,
            request.task,
            request_token_ceiling(ctx.settings, request),
            request.max_output_tokens,
        )
        for request in requests
    )
    total = sum(stage.reserved_tokens for stage in stages)
    if len(stages) > ctx.budget.max_calls or total > ctx.budget.max_tokens:
        return "The complete assessment exceeds its configured call or token budget."
    ctx.hosted_budget = await asyncio.to_thread(
        ctx.gateway.reserve_hosted_run,
        ctx.run_id,
        ctx.settings.postgres_db,
        frozenset({"synthetic"}),
        stages,
        allow_fallback=True,
        deadline=ctx.deadline,
    )
    reason = ctx.hosted_budget.failure
    if reason:
        return (
            f"Hosted capacity blocked ({reason}). This run needs {len(stages)} requests "
            f"and up to {total:,} reserved tokens. Retry when capacity returns."
        )
    return None


async def _wait_for_window(ctx: "GraphContext", delay: float) -> bool:
    """Sit out the local one-minute window, visibly in the trace. False when revoked."""
    tracer = getattr(ctx, "tracer", None)
    waiting = tracer.step("wait_for_quota", {"seconds": round(delay)}) if tracer else nullcontext()
    async with waiting as step:
        if step is not None:
            step.summary = (
                f"Waited about {round(delay)} s for the Free-plan one-minute window, then "
                "continued without any action."
            )
        while delay > 0:
            if ctx.cancel.is_set() or not await mode_allows_dispatch():
                if step is not None:
                    step.summary = "Stopped while waiting for the one-minute window."
                return False
            interval = min(delay, 1.0)
            started = monotonic()
            await asyncio.sleep(interval)
            ctx.hosted_quota_wait_s += monotonic() - started
            delay -= interval
    return True


async def dispatch(
    ctx: "GraphContext", request: AnalysisRequest[BaseModel]
) -> AnalysisResult[BaseModel]:
    async with ctx.dispatch_lock:
        if ctx.cancel.is_set():
            return AnalysisResult(None, "cancelled")
        if ctx.hosted_budget is None or ctx.hosted_budget.failure:
            return AnalysisResult(None, ctx.hosted_error or "assessment_budget_unavailable")
        if not await mode_allows_dispatch():
            ctx.cancel.set()
            return AnalysisResult(None, "authorization_changed")
        try:
            ctx.budget.acquire()
        except BudgetExhausted:
            return AnalysisResult(None, "assessment_call_budget")
        while True:
            result = await asyncio.to_thread(
                ctx.gateway.complete_hosted,
                request,
                cancelled=ctx.cancel.is_set,
                budget=ctx.hosted_budget,
            )
            # Admission failure has no dispatch receipt and does not consume the step.
            if result.failure != "local_rate_limit" or result.receipts:
                break
            try:
                delay = await asyncio.to_thread(HostedLedger().next_minute_release)
            except (OSError, sqlite3.Error):
                break
            if delay is None or (
                ctx.deadline and (ctx.deadline - datetime.now(UTC)).total_seconds() <= delay
            ):
                break
            if not await _wait_for_window(ctx, delay):
                return AnalysisResult(None, "authorization_changed")
        for receipt in result.receipts:
            ctx.budget.record_hosted((receipt.tokens_in or 0) + (receipt.tokens_out or 0))
    return result


def _complete_chunks(text: str, limit: int) -> list[str]:
    if limit < 100:
        raise ValueError("Evidence chunk limit must allow complete clauses.")
    pieces = []
    while len(text) > limit:
        boundary = text.rfind(" ", limit // 2, limit)
        end = boundary + 1 if boundary != -1 else limit
        pieces.append(text[:end])
        text = text[end:]
    if text:
        pieces.append(text)
    return pieces


def compact_request(
    ctx: "GraphContext", tasks: list[ObligationTask], limit: int, circular_id: int
) -> tuple[AnalysisRequest[BaseModel], dict[str, dict[str, "RankedClause"]]]:
    registry: dict[str, EvidenceSlice] = {}
    allowed: dict[str, dict[str, RankedClause]] = {}
    groups: list[tuple[str, tuple[str, ...]]] = []
    history = getattr(ctx, "prior_regulation", [])
    historical_policies = getattr(ctx, "historical_policy_candidates", {})
    prior_circular_ids = set()
    historical_pack_ids = set()
    for task in tasks:
        oid = str(task["obligation_id"])
        text, _, _ = task.get(
            "regulatory_context", (task["text"], task["char_start"], task["char_end"])
        )
        ob_parts = _complete_chunks(text, _POLICY_EXCERPT_LIMIT)
        for i, part in enumerate(ob_parts, start=1):
            key = oid if i == 1 else f"{oid}.{i}"
            registry[key] = EvidenceSlice(key, "synthetic", part)
        allowed[oid] = {}
        current = ctx.hosted_candidates.get(task["obligation_id"], [])
        historical = historical_policies.get(task["obligation_id"], [])
        for clause, prefix in [(c, "p") for c in current] + [(c, "h") for c in historical]:
            cid = f"{prefix}{clause.id}"
            if prefix == "h" and clause.policy_pack_id is not None:
                historical_pack_ids.add(clause.policy_pack_id)
            if cid in allowed[oid]:
                continue
            allowed[oid][cid] = clause
            for i, part in enumerate(_complete_chunks(clause.text, limit), start=1):
                key = cid if i == 1 else f"{cid}.{i}"
                registry[key] = EvidenceSlice(key, "synthetic", part)
        prior_refs = []
        words = set(re.findall(r"[a-z]{4,}", task["text"].lower())) - {
            "shall",
            "must",
            "have",
            "with",
            "from",
            "that",
        }
        ranked = [
            (len(words & set(re.findall(r"[a-z]{4,}", item.text.lower()))), item)
            for item in history
        ]
        for strength, item in sorted(ranked, key=lambda hit: -hit[0])[:2]:
            if strength < 2:
                continue
            identifier = f"r{item.obligation_id}"
            prior_circular_ids.add(item.circular_id)
            prior_refs.append(identifier)
            for i, part in enumerate(_complete_chunks(item.text, limit), start=1):
                key = identifier if i == 1 else f"{identifier}.{i}"
                registry[key] = EvidenceSlice(key, "synthetic", part)
        groups.append((oid, (*allowed[oid], *prior_refs)))
    return AnalysisRequest(
        task="comparison",
        scope=ctx.settings.postgres_db,
        request_id=f"{ctx.run_id}:assessment",
        schema_version="2",
        evidence=tuple(registry.values()),
        output=CompactAssessment,
        source_ids=(
            (circular_id, *sorted(prior_circular_ids)),
            (*ctx.policy_pack_ids, *sorted(historical_pack_ids)),
        ),
        max_output_tokens=_OUTPUT_TOKENS,
        deadline=ctx.deadline,
        allow_fallback=True,
        reference_sets=tuple(groups),
        instructions=(
            "Evidence is [ID, excerpt]; join .2, .3 parts and cite base IDs. "
            f"Obligation IDs: {', '.join(oid for oid, _ in groups)}. p=current "
            "manual, h=superseded manual, r=earlier regulation. One finding per obligation. "
            "policy_ids holds only p and h IDs, regulation_ids holds only r IDs. Allowed: "
            + "; ".join(f"{oid}={','.join(refs)}" for oid, refs in groups)
            + ". impact is what the current policy needs: ALREADY_COVERED=meets the obligation, "
            "including by acting more often or sooner or keeping longer than required (never "
            "advise doing less). MODIFIED=addresses it but falls short or differs. "
            "CONFLICT=requires the opposite. NEW_REQUIREMENT=cited policy covers the area but "
            "omits it. NO_MATCH=no clause covers the activity. All but NO_MATCH cite a p ID. "
            "rationale (under 400 characters): who must do what under each, and the "
            "difference; ask the analyst to confirm different actors or cycles. draft "
            "(under 300 characters, required for MODIFIED, CONFLICT and NEW_REQUIREMENT, else "
            "empty): wording that closes the gap, in the sources' words. Keep each period's "
            "starting event. Cite exception clauses. Never say the manual lacks something or "
            "anyone is non-compliant. With r, say what changed; without r, not. h is not "
            "current. Use source figures only; no IDs in prose. summary (under 800 "
            "characters): deadlines, what is covered, what to change or confirm, next "
            "action; no counts of findings. finding_refs lists every obligation ID."
        ),
    ), allowed


def _fit_batches(
    ctx: "GraphContext", tasks: list[ObligationTask], circular_id: int
) -> tuple[list[tuple[list[ObligationTask], AnalysisRequest[BaseModel], dict]], list[str]]:
    batches = []
    unresolved = []
    group: list[ObligationTask] = []
    for task in tasks:
        proposed = [*group, task]
        request, _ = compact_request(ctx, proposed, _POLICY_EXCERPT_LIMIT, circular_id)
        if (
            len(proposed) <= _MAX_BATCH_OBLIGATIONS
            and len(request.evidence) <= _MAX_STAGE_EVIDENCE
            and request_token_ceiling(ctx.settings, request) <= ASSESSMENT_TOKENS
        ):
            group = proposed
            continue
        if group:
            request, allowed = compact_request(ctx, group, _POLICY_EXCERPT_LIMIT, circular_id)
            batches.append((group, request, allowed))
        group = []
        request, _ = compact_request(ctx, [task], _POLICY_EXCERPT_LIMIT, circular_id)
        if (
            len(request.evidence) <= _MAX_STAGE_EVIDENCE
            and request_token_ceiling(ctx.settings, request) <= ASSESSMENT_TOKENS
        ):
            group = [task]
        else:
            unresolved.append(str(task["obligation_id"]))
    if group:
        request, allowed = compact_request(ctx, group, _POLICY_EXCERPT_LIMIT, circular_id)
        batches.append((group, request, allowed))
    if len(batches) > 1:
        batches = [
            (group, replace(request, request_id=f"{request.request_id}:{i}"), allowed)
            for i, (group, request, allowed) in enumerate(batches, start=1)
        ]
    return batches, unresolved


_ORDINALS = (
    "first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth"
).split()


def _ordinal(position: int) -> str:
    return _ORDINALS[position - 1] if position <= len(_ORDINALS) else "next"


def plain_prose(text: str, refs: set[str], ordinals: dict[str, int]) -> str:
    """Swap the internal IDs a model leaves in its prose for words a reader understands."""
    if ordinals:
        one_id = "(?:" + "|".join(map(re.escape, ordinals)) + r")\b"
        listed = rf"{one_id}(?:\s*(?:,\s*(?:and\s+|&\s*)?|and\s+|&\s*){one_id})+"
        text = re.sub(rf"\s*[(\[]\s*(?:IDs?\s+)?{listed}\s*[)\]]", "", text)

        def named(match: re.Match[str]) -> str:
            """ "obligations 17 and 19" -> "the first and third requirements"."""
            words = [
                _ordinal(ordinals[oid]) for oid in re.findall(one_id, match[0]) if oid in ordinals
            ]
            return f"the {', '.join(words[:-1])} and {words[-1]} requirements"

        text = re.sub(
            rf"\b(?:the\s+)?(?:obligations|requirements)\s+{listed}", named, text, flags=re.I
        )
    for oid, position in ordinals.items():
        word = _ordinal(position)
        text = re.sub(rf"\s*\(ID\s+{oid}\)", "", text)
        text = re.sub(
            rf"\b(?:the\s+)?(?:obligation|requirement)\s+{oid}\b",
            f"the {word} requirement",
            text,
            flags=re.I,
        )
    if refs:
        one = "(?:" + "|".join(sorted(map(re.escape, refs), key=len, reverse=True)) + r")(?![\w-])"
        run = rf"{one}(?:\s*(?:,|/|\+|and|or|&)\s*{one})*"
        text = re.sub(rf"\s*[(\[]\s*{run}\s*[)\]]", "", text)
        names = {"p": "the manual", "h": "the earlier manual", "r": "the earlier regulation"}
        text = re.sub(
            rf"\b(?:(?:the\s+)?(?:current\s+)?(?:policy|policies|manuals?)\s+)?(?:clauses?\s+)?"
            rf"(?=(?P<kind>[phr])\d){run}",
            lambda match: names[match["kind"].lower()],
            text,
            flags=re.I,
        )
    return re.sub(r"(^|[.!?]\s+)t(he|hese) ", lambda match: f"{match[1]}T{match[2]} ", text)


def validate_compact(
    tasks: list[ObligationTask],
    request: AnalysisRequest[BaseModel],
    allowed: dict[str, dict[str, "RankedClause"]],
    output: CompactAssessment,
    *,
    prior_regulation: list[PriorRegulation] | None = None,
    ordinals: dict[str, int] | None = None,
    pool: list["RankedClause"] | None = None,
    issues: list[str] | None = None,
    references: tuple[str, ...] = (),
    dates: tuple[str, ...] = (),
) -> tuple[list[FindingDraft], str | None, list[str]]:
    """Accept findings whose sources check out, then state their facts from those sources.

    Prose the sources contradict is left out and reported in ``issues``; an external caller
    rejects on those instead. The summary is None when its narrative cannot be kept.
    """
    # Positions follow the circular, so a later batch does not restart at "first".
    ordinals = ordinals or {str(task["obligation_id"]): i for i, task in enumerate(tasks, 1)}
    refs = {ref for clauses in allowed.values() for ref in clauses}
    refs |= {f"r{item.obligation_id}" for item in prior_regulation or []}
    excerpts: dict[str, str] = {}
    for item in request.evidence:
        base, _, _ = item.source_id.partition(".")
        excerpts[base] = excerpts.get(base, "") + item.text
    historical = {f"r{item.obligation_id}": item for item in prior_regulation or []}
    # Identifiers that name a source. Repeating one is not a numerical claim.
    references = (
        *references,
        *(item.number for item in historical.values()),
        *(clause.clause_number for clauses in allowed.values() for clause in clauses.values()),
    )
    reference_sets = dict(request.reference_sets)
    drafts: list[FindingDraft] = []
    unresolved: list[str] = []
    referenced: list[str] = []
    facts: list[claims.Facts] = []
    for task in tasks:
        oid = str(task["obligation_id"])
        matches = [row for row in output.findings if row.obligation_id == oid]
        if len(matches) != 1:
            unresolved.append(oid)
            continue
        row = matches[0]
        row = row.model_copy(
            update={
                "rationale": plain_prose(row.rationale, refs, ordinals),
                "draft": plain_prose(row.draft, refs, ordinals),
            }
        )
        text, start, _ = task.get(
            "regulatory_context", (task["text"], task["char_start"], task["char_end"])
        )
        policy_ids = row.policy_ids
        # The obligation is already the primary source; naming it again adds nothing.
        regulatory_ids = [ref for ref in row.regulation_ids if ref != oid]
        current_ids = [ref for ref in policy_ids if ref.startswith("p")]
        sources = [oid, *policy_ids, *regulatory_ids]
        reason = None
        if len(set(policy_ids)) != len(policy_ids) or not set(policy_ids) <= allowed[oid].keys():
            reason = "unknown_policy_reference"
        elif row.impact != ImpactType.NO_MATCH and not current_ids:
            reason = "no_current_policy_cited"
        elif len(set(regulatory_ids)) != len(regulatory_ids) or not set(regulatory_ids) <= set(
            reference_sets.get(oid, ())
        ):
            reason = "unknown_regulation_reference"
        elif (
            any(
                ref not in historical or excerpts.get(ref) != historical[ref].text
                for ref in regulatory_ids
            )
            or excerpts.get(oid) != text
            or any(excerpts.get(ref) != allowed[oid][ref].text for ref in policy_ids)
        ):
            reason = "excerpt_differs_from_source"
        if reason:
            log.warning("hosted.unresolved", extra={"obligation": oid, "reason": reason})
            unresolved.append(oid)
            continue
        impact = row.impact
        cited = [allowed[oid][ref] for ref in current_ids]
        # Current clauses that may carry an exception, whether or not the model cited them.
        nearby = list(
            {
                item.id: item
                for item in [
                    *(c for ref, c in allowed[oid].items() if ref.startswith("p")),
                    *(pool or []),
                ]
            }.values()
        )
        fact, attached = claims.compare(
            task["text"],
            text,
            [(c.clause_number, c.text) for c in cited],
            [(c.clause_number, c.text) for c in nearby],
        )
        noted: list[str] = []
        topic = claims.stems(task["text"]) - claims.stems(fact.duty_actor)
        if (
            impact != ImpactType.NO_MATCH
            and len(topic & claims.stems(" ".join(c.text for c in cited))) < 2
        ):
            impact = ImpactType.NO_MATCH
            noted.append("the cited clause does not concern this duty, so it is an evidence gap")
        elif impact == ImpactType.ALREADY_COVERED and fact.weaker:
            impact = ImpactType.MODIFIED
            noted.append("the manual's figure or exception falls short of the circular's")
        if impact == ImpactType.NO_MATCH:
            fact, attached = claims.compare(task["text"], text, [], [])
            cited, current_ids, policy_ids = [], [], []
        current_ids = sorted(
            current_ids, key=lambda ref: fact.policy not in claims.plain(allowed[oid][ref].text)
        )
        # An earlier provision is prior evidence only if it concerns this duty.
        regulatory_ids = [
            ref for ref in regulatory_ids if len(topic & claims.stems(historical[ref].text)) >= 2
        ]
        fact = replace(fact, prior=tuple(claims.plain(excerpts[ref]) for ref in regulatory_ids))
        # A figure no cited source states takes its sentence with it, not the finding.
        cited_text = " ".join(excerpts[item] for item in [oid, *policy_ids, *regulatory_ids])
        said = claims.sentences(row.rationale)
        traced = [
            line
            for line in said
            if not unsupported_figures(line, cited_text, references=references, dates=dates)
        ]
        prose, reasons = claims.clean(" ".join(traced), [fact])
        if len(traced) < len(said):
            reasons.append("it states a figure that the cited sources do not")
        noted.extend(
            reason
            for reason in reasons
            if impact != ImpactType.NO_MATCH or "lacks something" not in reason
        )
        draft = None
        if impact in _DRAFTED:
            problem = (
                claims.draft_problem(row.draft, fact, [c.text for c in cited])
                if row.draft
                else "no draft"
            )
            if not problem and unsupported_figures(
                row.draft, cited_text, references=references, dates=dates
            ):
                problem = "the draft states a figure that the cited sources do not"
            draft = claims.extractive_draft(fact) if problem else row.draft
            if problem and row.draft:
                noted.append(problem)
        if noted:
            log.warning("hosted.claims_narrowed", extra={"obligation": oid, "reason": noted[:4]})
            if issues is not None:
                issues.extend(f"Obligation {oid}: {reason}." for reason in noted)
        evidence_refs = [
            {
                "clause_id": allowed[oid][ref].id,
                "policy_pack_id": allowed[oid][ref].policy_pack_id,
                "historical": ref.startswith("h"),
                "start": allowed[oid][ref].char_start,
                "end": allowed[oid][ref].char_start + len(excerpts[ref]),
            }
            for ref in policy_ids
        ]
        evidence_refs.extend(
            {
                "clause_id": item.id,
                "policy_pack_id": item.policy_pack_id,
                "historical": False,
                "start": item.char_start,
                "end": item.char_start + len(item.text),
            }
            for item in (nearby[index] for index in attached)
            if item.id not in {ref["clause_id"] for ref in evidence_refs}
        )
        clause = allowed[oid][current_ids[0]] if current_ids else None
        policy_quote = excerpts[current_ids[0]] if current_ids else None
        facts.append(fact)
        drafts.append(
            FindingDraft(
                obligation_id=task["obligation_id"],
                policy_clause_id=clause.id if clause else None,
                clause_number=clause.clause_number if clause else None,
                impact_type=impact.value,
                rationale=claims.rationale(impact.value, fact, prose, narrowed=bool(reasons)),
                confidence=None,
                circular_span_start=start,
                circular_span_end=start + len(excerpts[oid]),
                clause_span_start=clause.char_start if clause else None,
                clause_span_end=clause.char_start + len(policy_quote)
                if clause and policy_quote
                else None,
                quote_status=QuoteStatus.VERIFIED.value,
                verification_note="Source spans pinned. Interpretation requires analyst review.",
                unlocated_quote=None,
                verification_attempts=1,
                analysis={
                    "draft": draft,
                    "needs_review": impact == ImpactType.NO_MATCH or bool(fact.notes),
                    "statement": claims.statement(impact.value, fact),
                    "facts": asdict(fact),
                    "regulation_quote": excerpts[oid],
                    "policy_quote": policy_quote,
                    "prior_regulatory_evidence": [
                        {
                            "circular_id": historical[ref].circular_id,
                            "number": historical[ref].number,
                            "start": historical[ref].start,
                            "end": historical[ref].end,
                            "text": excerpts[ref],
                        }
                        for ref in regulatory_ids
                    ],
                    "policy_evidence": evidence_refs,
                },
            )
        )
        referenced.extend(sources)
    expected = {str(task["obligation_id"]) for task in tasks}
    summary = None
    written = plain_prose(output.summary, refs, ordinals)
    summary_figures = unsupported_figures(
        written,
        " ".join(excerpts.get(ref, "") for ref in dict.fromkeys(referenced)),
        references=references,
        dates=dates,
    )
    if (
        not unresolved
        and len(output.findings) == len(tasks)
        and set(output.finding_refs) == expected
        and len(output.finding_refs) == len(tasks)
        and not summary_figures
    ):
        kept, reasons = claims.clean(written, facts)
        summary = kept or None
        if reasons:
            log.warning("hosted.summary_narrowed", extra={"reason": reasons[:4]})
            if issues is not None:
                issues.extend(f"Summary: {reason}." for reason in reasons)
    elif not unresolved:
        log.warning(
            "hosted.summary_rejected",
            extra={"obligations": len(tasks), "figures": sorted(summary_figures)[:8]},
        )
    return drafts, summary, unresolved


async def _retry_summary(
    ctx: "GraphContext",
    synthesis: AnalysisRequest[BaseModel],
    failed: AnalysisResult[BaseModel],
) -> AnalysisResult[BaseModel]:
    """One more summary attempt on its own reservation. Findings are never re-run.

    It is reserved only now, so a run that needs no retry asks for no extra allowance.
    """
    again = replace(synthesis, request_id=f"{synthesis.request_id}:again")
    held = await asyncio.to_thread(
        ctx.gateway.reserve_hosted_run,
        again.request_id,
        ctx.settings.postgres_db,
        frozenset({"synthetic"}),
        (
            BudgetStage(
                again.request_id,
                again.task,
                request_token_ceiling(ctx.settings, again),
                again.max_output_tokens,
            ),
        ),
        allow_fallback=True,
        deadline=ctx.deadline,
    )
    if held.failure:
        return failed
    first, ctx.hosted_budget = ctx.hosted_budget, held
    try:
        result = await dispatch(ctx, again)
    finally:
        await asyncio.to_thread(ctx.gateway.release_hosted_run, held)
        ctx.hosted_budget = first
    ctx.memo_receipts.extend(receipt.model_dump(mode="json") for receipt in result.receipts)
    return result


async def complete_assessment(
    ctx: "GraphContext",
    tasks: list[ObligationTask],
    circular_id: int,
    persist: Callable[[list[FindingDraft]], Awaitable[None]] | None = None,
) -> tuple[list[FindingDraft], str | None, str | None]:
    if ctx.hosted_error:
        return [], None, ctx.hosted_error
    if any(task["obligation_id"] not in ctx.hosted_candidates for task in tasks):
        return [], None, "Policy retrieval did not finish for every obligation."

    batches, unresolved = _fit_batches(ctx, tasks, circular_id)
    requests = [request for _, request, _ in batches]
    synthesis: AnalysisRequest[BaseModel] | None = None
    reserve = requests.copy()
    previous = getattr(ctx, "previous_findings", {})
    earlier = tuple(
        EvidenceSlice(f"prior:{oid}", "synthetic", reference[0])
        for oid, reference in previous.items()
    )
    if (
        (len(batches) > 1 or earlier)
        and not unresolved
        and len(batches) + len(earlier) <= _MAX_STAGE_EVIDENCE
    ):
        circular_ids = {circular_id}
        policy_ids = set(ctx.policy_pack_ids)
        for request in requests:
            if request.source_ids:
                circular_ids.update(request.source_ids[0])
                policy_ids.update(request.source_ids[1])
        for _, prior_circular_ids, prior_pack_ids in previous.values():
            circular_ids.update(prior_circular_ids)
            policy_ids.update(prior_pack_ids)
        synthesis = AnalysisRequest(
            task="summary",
            schema_version="summary-v3",
            scope=ctx.settings.postgres_db,
            request_id=f"{ctx.run_id}:summary",
            output=ExecutiveSummary,
            max_output_tokens=900,
            deadline=ctx.deadline,
            allow_fallback=True,
            source_ids=(tuple(sorted(circular_ids)), tuple(sorted(policy_ids))),
            instructions=(
                "Synthesize all validated findings and batches. Preserve uncertainty, conditions, "
                "and actionable recommendations. Use only supplied figures, and write every "
                "period with the whole event it starts from. Never say a manual lacks "
                "something; say no supporting clause was found in the reviewed passages. A "
                "regulation does not supersede a manual, and a gap is not noncompliance. Do not "
                "count or number the findings, and never mention IDs or batches. Keep the "
                "summary under 900 characters."
            ),
            evidence=(
                *earlier,
                *(
                    EvidenceSlice(f"batch:{i}", "synthetic", "x" * _DIGEST_LIMIT)
                    for i, _ in enumerate(batches, start=1)
                ),
            ),
        )
        ceiling = request_token_ceiling(ctx.settings, synthesis)
        if ceiling <= ASSESSMENT_TOKENS:
            reserve.append(synthesis)
        else:
            synthesis = None
    if not reserve:
        return (
            [],
            None,
            (
                f"Full evidence exceeded the request envelope for: {', '.join(unresolved)}."
                if unresolved
                else "The complete synthesis exceeds one request."
            ),
        )
    if reason := await _reserve_batches(ctx, reserve):
        return [], None, reason

    drafts: list[FindingDraft] = []
    narratives: list[str] = []
    digests: list[str] = []
    failures: list[str] = []
    for group, request, allowed in batches:
        result = await dispatch(ctx, request)
        receipts = [receipt.model_dump(mode="json") for receipt in result.receipts]
        ctx.memo_receipts.extend(receipts)
        if not isinstance(result.output, CompactAssessment):
            unresolved.extend(str(task["obligation_id"]) for task in group)
            failures.append(result.failure or "No structured analysis was returned.")
            continue
        checked, summary, missing = validate_compact(
            group,
            request,
            allowed,
            result.output,
            prior_regulation=getattr(ctx, "prior_regulation", []),
            ordinals={str(task["obligation_id"]): i for i, task in enumerate(tasks, 1)},
            pool=getattr(ctx, "current_clauses", []),
            references=getattr(ctx, "source_references", ()),
            dates=getattr(ctx, "source_dates", ()),
        )
        unresolved.extend(missing)
        for draft in checked:
            draft["analysis"]["receipts"] = receipts
        if persist is not None and checked:
            await persist(checked)
        drafts.extend(checked)
        narratives.append(summary or "")
        digests.append("\n".join(d["analysis"]["statement"] for d in checked)[:_DIGEST_LIMIT])

    if unresolved:
        extra = f" ({', '.join(dict.fromkeys(failures))})" if failures else ""
        return (
            drafts,
            None,
            f"Evidence or execution left obligations unresolved: {', '.join(unresolved)}{extra}.",
        )
    statements = [
        *getattr(ctx, "previous_statements", []),
        *(draft["analysis"]["statement"] for draft in drafts),
    ]

    def finished(narrative: str) -> tuple[list[FindingDraft], str, str | None]:
        note = None if narrative else FALLBACK_NOTE
        return drafts, claims.memo(narrative, statements), note

    if len(batches) == 1 and not earlier:
        return finished(narratives[0])
    if synthesis is None:
        return finished("")
    synthesis = replace(
        synthesis,
        evidence=tuple(
            (
                source
                if index < len(earlier)
                else replace(source, text=digests[index - len(earlier)])
            )
            for index, source in enumerate(synthesis.evidence)
        ),
    )
    if request_token_ceiling(ctx.settings, synthesis) > ceiling:
        return finished("")
    result = await dispatch(ctx, synthesis)
    ctx.memo_receipts.extend(receipt.model_dump(mode="json") for receipt in result.receipts)
    if result.failure in _BAD_OUTPUT:
        result = await _retry_summary(ctx, synthesis, result)
    if result.failure in _BAD_OUTPUT:
        return finished("")
    if not isinstance(result.output, ExecutiveSummary):
        return drafts, None, result.failure or "Executive synthesis returned no structured result."
    written = plain_prose(
        result.output.summary,
        {ref for _, _, allowed in batches for refs in allowed.values() for ref in refs},
        {str(task["obligation_id"]): i for i, task in enumerate(tasks, 1)},
    )
    figures = unsupported_figures(
        written,
        " ".join(item.text for item in synthesis.evidence),
        references=(
            *getattr(ctx, "source_references", ()),
            *(
                clause.clause_number
                for _, _, allowed in batches
                for clauses in allowed.values()
                for clause in clauses.values()
            ),
        ),
        dates=getattr(ctx, "source_dates", ()),
    )
    facts = [
        *getattr(ctx, "previous_facts", []),
        *(claims.load_facts(draft["analysis"]["facts"]) for draft in drafts),
    ]
    kept, reasons = claims.clean(written, facts)
    if figures or reasons:
        log.warning(
            "hosted.synthesis_narrowed",
            extra={"figures": sorted(figures)[:8], "reason": reasons[:4]},
        )
    if figures:
        # Each batch narrative already passed the same checks against its own sources.
        kept = "\n\n".join(narratives) if narratives and all(narratives) and not earlier else ""
    return finished(kept)
