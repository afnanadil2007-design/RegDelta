"""Revisioned reports for existing local assessment runs."""

import hashlib
import json
from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only
from starlette.concurrency import run_in_threadpool

from app.ai.extraction.timing import stated_timing
from app.core.config import get_settings
from app.core.errors import ApiError
from app.db.models.assessment import ReportRevision
from app.db.models.corpus import Obligation, Paragraph
from app.db.models.documents import LibraryDocument
from app.db.models.policy import PolicyClause, PolicyPack
from app.db.session import get_session
from app.repositories.assessments import AssessmentRepository
from app.repositories.circulars import CircularRepository
from app.routers.assessments import get_assessment, get_steps
from app.services.report import ReportLayoutError, render_html, render_pdf

router = APIRouter(prefix="/assessments/{run_id}", tags=["reports"])
ReportStatus = Literal["DRAFT", "PARTIAL", "REVIEWED"]


class ReportOptions(BaseModel):
    include_notes: bool = False
    include_source_content: bool = False


class ReportRef(BaseModel):
    revision: UUID
    status: ReportStatus
    created_at: datetime
    source_content_omitted: bool = False
    # False once a finding's decision differs from the one this revision pinned.
    decisions_current: bool = True


def _official_url(url: str | None) -> str | None:
    if not url or any(character.isspace() or ord(character) < 32 for character in url):
        return None
    try:
        parts = urlsplit(url)
        allowed = parts.scheme == "https" and parts.netloc.lower() in {
            "sebi.gov.in",
            "www.sebi.gov.in",
        }
    except ValueError:
        return None
    return url if allowed else None


def _report_workspace_origin() -> str | None:
    origins = get_settings().cors_origin_list
    if len(origins) != 1:
        return None
    try:
        origin = urlsplit(origins[0])
        port = origin.port
    except ValueError:
        return None
    if (
        origin.scheme in {"http", "https"}
        and origin.hostname in {"localhost", "127.0.0.1", "::1"}
        and port is not None
        and not (
            origin.username or origin.password or origin.path or origin.query or origin.fragment
        )
    ):
        return origins[0]
    return None


async def _snapshot(run_id: UUID, session: AsyncSession, options: ReportOptions) -> dict[str, Any]:
    # All reads for one report see one database snapshot, even while findings are reviewed.
    await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    detail = await get_assessment(run_id, session)
    circular = await CircularRepository(session).get(detail.circular_id)
    detail_data = detail.model_dump(mode="json")
    policy_ids = list(
        dict.fromkeys([detail.policy_pack_id, *detail_data.get("policy_pack_ids", [])])
    )
    packs = {
        pack.id: pack
        for pack in await session.scalars(select(PolicyPack).where(PolicyPack.id.in_(policy_ids)))
    }
    originals = (
        await session.scalars(
            select(LibraryDocument)
            .options(
                load_only(
                    LibraryDocument.circular_id,
                    LibraryDocument.classification,
                    LibraryDocument.effective_from,
                    LibraryDocument.policy_pack_id,
                    LibraryDocument.reviewed_metadata,
                )
            )
            .where(
                (LibraryDocument.circular_id == detail.circular_id)
                | LibraryDocument.policy_pack_id.in_(policy_ids)
            )
        )
    ).all()
    circular_record = next((row for row in originals if row.circular_id is not None), None)
    policy_records = {
        row.policy_pack_id: row for row in originals if row.policy_pack_id is not None
    }
    official = (
        _official_url(circular.source_url)
        if circular and (not circular_record or circular_record.classification == "public")
        else None
    )
    synthetic = bool(
        circular and not circular_record and (circular.source_url or "").startswith("synthetic://")
    )
    shareable = bool(
        (synthetic or official)
        and len(packs) == len(policy_ids)
        and all(pack.is_synthetic for pack in packs.values())
        and not policy_records
    )
    omit_content = not shareable and not options.include_source_content
    include_notes = options.include_notes and not omit_content
    findings, memo = detail_data.pop("findings"), detail_data.pop("memo")
    sources = (
        await session.execute(
            select(Obligation.id, Obligation.deadline, Paragraph.page_number)
            .join(Paragraph, Paragraph.id == Obligation.paragraph_id)
            .where(Obligation.circular_id == detail.circular_id)
        )
    ).all()
    by_obligation = {row.id: (row.deadline, row.page_number) for row in sources}
    for finding in findings:
        deadline, page = by_obligation.get(finding["obligation_id"], (None, None))
        timing = stated_timing(finding["obligation_text"])
        deadline = (
            finding.get("source_deadline_quote") or deadline or next(iter(timing.deadline), None)
        )
        if timing.retention:
            finding["regulatory_retention"] = timing.retention
        if timing.condition:
            finding["regulatory_condition"] = timing.condition
        finding["page_number"] = page
        if (
            not omit_content
            and finding["impact_type"] == "NO_MATCH"
            and finding["circular_span_start"] is None
            and finding["policy_clause_id"] is None
        ):
            finding["circular_span_start"] = finding["obligation_char_start"]
            finding["circular_span_end"] = finding["obligation_char_end"]
            finding["circular_context_only"] = True
        index = finding["obligation_text"].find(deadline) if deadline else -1
        if deadline and index >= 0:
            offset = finding["obligation_char_start"] + index
            finding["regulatory_deadline"] = deadline
            finding["regulatory_deadline_span"] = [offset, offset + len(deadline)]
        if not include_notes:
            finding["notes"] = finding["proposed_text"] = None
            finding["action_assignee"] = None
    hashes = {pack_id: hashlib.sha256() for pack_id in policy_ids}
    clauses = await session.execute(
        select(PolicyClause.policy_pack_id, PolicyClause.text)
        .where(PolicyClause.policy_pack_id.in_(policy_ids))
        .order_by(PolicyClause.policy_pack_id, PolicyClause.order_index, PolicyClause.id)
    )
    for pack_id, text in clauses:
        hashes[pack_id].update(text.encode("utf-8"))
        hashes[pack_id].update(b"\0")
    policies = []
    for pack_id in policy_ids:
        pack = packs.get(pack_id)
        record = policy_records.get(pack_id)
        policies.append(
            {
                "id": pack_id,
                "name": pack.name if pack and not omit_content else None,
                "version": pack.version if pack and not omit_content else None,
                "sha256": hashes[pack_id].hexdigest(),
                "organization": (
                    (record.reviewed_metadata or {}).get("organization")
                    if record and not omit_content
                    else None
                ),
            }
        )
    status: ReportStatus = "DRAFT"
    if (
        detail.status != "COMPLETED"
        or detail.failed_tasks
        or detail.counts.assessed_obligations < detail.obligation_count
        or not memo
    ):
        status = "PARTIAL"
    elif (
        findings
        and not detail.counts.decision_pending
        and not detail.counts.quote_failed
        and not any(finding.get("clarification_requested") for finding in findings)
    ):
        status = "REVIEWED"
    if omit_content:
        memo = None
        for field in (
            "circular_title",
            "circular_number",
            "policy_pack_name",
            "policy_pack_version",
            "status_detail",
        ):
            detail_data[field] = None
        allowed = {
            "id",
            "circular_id",
            "obligation_id",
            "policy_clause_id",
            "policy_pack_id",
            "impact_type",
            "analyst_decision",
            "clarification_requested",
            "action_closed",
            "page_number",
            "circular_span_start",
            "circular_span_end",
            "clause_span_start",
            "clause_span_end",
        }
        findings = [
            {key: value for key, value in finding.items() if key in allowed} for finding in findings
        ]
    fictional_uploads = (
        circular_record is not None
        and circular_record.classification == "synthetic"
        and len(policy_records) == len(policy_ids)
        and all(record.classification == "synthetic" for record in policy_records.values())
    )
    classification = (
        "Fictional upload sources"
        if fictional_uploads
        else "Synthetic sources"
        if shareable and synthetic
        else "Official SEBI circular · synthetic policy"
        if shareable
        else "Approved public SEBI circular and uploaded policies"
        if official
        else "Private or unclassified sources"
    )
    return {
        "format": 3,
        "status": status,
        "classification": classification,
        "assessment": detail_data,
        "circular_sha256": circular.checksum if circular else None,
        "policy_sha256": hashes[detail.policy_pack_id].hexdigest(),
        "policies": policies,
        "circular_version": circular.source_version_number if circular else None,
        "circular_issue_date": circular.issue_date.isoformat()
        if circular and circular.issue_date
        else None,
        "circular_effective_date": (
            circular_record.effective_from.isoformat()
            if circular_record and circular_record.effective_from
            else None
        ),
        "source_url": official if not omit_content else None,
        "workspace_origin": _report_workspace_origin() if options.include_source_content else None,
        "memo": memo,
        "hosted_steps": [
            {
                "seq": step.seq,
                "node": step.node,
                "receipts": [r.model_dump() for r in step.receipts],
                "quota_wait_seconds": step.quota_wait_seconds,
                "validation": step.validation,
            }
            for step in await get_steps(run_id, session)
            if step.receipts
        ]
        if detail.attempted_providers
        else [],
        "findings": findings,
        "include_notes": include_notes,
        "source_content_omitted": omit_content,
    }


@router.get("/reports")
async def list_reports(
    run_id: UUID, session: AsyncSession = Depends(get_session)
) -> list[ReportRef]:
    assessment = await AssessmentRepository(session).get_by_run_id(run_id)
    if assessment is None:
        raise ApiError(404, "assessment_not_found", "Assessment not found.")
    detail = await get_assessment(run_id, session)
    current = _decisions(detail.model_dump(mode="json")["findings"])
    rows = await session.scalars(
        select(ReportRevision)
        .where(ReportRevision.assessment_id == assessment.id)
        .order_by(ReportRevision.created_at.desc(), ReportRevision.id.desc())
    )
    return [_ref(row, current) for row in rows]


@router.post("/reports", status_code=201)
async def create_report(
    run_id: UUID, options: ReportOptions, session: AsyncSession = Depends(get_session)
) -> ReportRef:
    snapshot = await _snapshot(run_id, session, options)
    digest = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
    # Serialize concurrent identical saves in a fresh read-committed transaction.
    await session.rollback()
    await session.execute(
        insert(ReportRevision)
        .values(assessment_id=snapshot["assessment"]["id"], digest=digest, snapshot=snapshot)
        .on_conflict_do_nothing(constraint="uq_report_assessment_digest")
    )
    row = (
        await session.execute(
            select(ReportRevision).where(
                ReportRevision.assessment_id == snapshot["assessment"]["id"],
                ReportRevision.digest == digest,
            )
        )
    ).scalar_one()
    await session.commit()
    return _ref(row)


def _decisions(findings: list[dict[str, Any]]) -> set[tuple[Any, str, bool]]:
    return {
        (f.get("id"), f.get("analyst_decision"), bool(f.get("clarification_requested")))
        for f in findings
    }


def _ref(row: ReportRevision, current: set[tuple[Any, str, bool]] | None = None) -> ReportRef:
    return ReportRef(
        decisions_current=current is None or _decisions(row.snapshot["findings"]) == current,
        revision=row.id,
        status=row.snapshot["status"],
        created_at=row.created_at,
        source_content_omitted=row.snapshot.get("source_content_omitted", False),
    )


async def _selected_snapshot(
    run_id: UUID, revision: UUID | None, session: AsyncSession, options: ReportOptions
) -> dict[str, Any]:
    if revision is None:
        return await _snapshot(run_id, session, options)
    assessment = await AssessmentRepository(session).get_by_run_id(run_id)
    row = await session.get(ReportRevision, revision)
    if assessment is None or row is None or row.assessment_id != assessment.id:
        raise ApiError(404, "report_not_found", "Report revision not found.")
    return row.snapshot


@router.get("/report.html", response_class=HTMLResponse)
async def preview_report(
    run_id: UUID,
    revision: UUID | None = None,
    include_notes: bool = False,
    include_source_content: bool = False,
    session: AsyncSession = Depends(get_session),
) -> HTMLResponse:
    snapshot = await _selected_snapshot(
        run_id,
        revision,
        session,
        ReportOptions(include_notes=include_notes, include_source_content=include_source_content),
    )
    return HTMLResponse(
        render_html(snapshot),
        headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": (
                "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'self'"
            ),
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/report.pdf", response_class=Response, responses={200: {"content": {"application/pdf": {}}}}
)
async def download_report(
    run_id: UUID, revision: UUID | None = None, session: AsyncSession = Depends(get_session)
) -> Response:
    snapshot = await _selected_snapshot(run_id, revision, session, ReportOptions())
    try:
        payload = await run_in_threadpool(render_pdf, snapshot, str(revision or run_id))
    except ReportLayoutError as exc:
        raise ApiError(422, "report_layout_limit", str(exc)) from exc
    return Response(
        content=payload,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="regdelta-{revision or run_id}.pdf"',
            "Cache-Control": "no-store",
        },
    )
