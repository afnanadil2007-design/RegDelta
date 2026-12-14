"""Scoped access to the running demo's existing document and assessment workflows."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from datetime import date
from uuid import UUID

import httpx
from fastmcp.exceptions import ToolError
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.core.config import get_settings
from app.db.models.assessment import Assessment, Finding, WorkspaceState
from app.db.models.documents import LibraryDocument, inactive_policy_revision
from app.repositories.assessments import AssessmentRepository
from app.repositories.search import shareable_document
from app.repositories.temporal import circular_exclusion_reason, regulatory_today
from app.services.pdf_upload_worker import MAX_BYTES
from mcp_server.security import private_path, workspace_path

MAX_POLICY_PACKS = 20
MAX_API_JSON = 2 * 1024 * 1024


def approved_uploads():
    return select(LibraryDocument).where(shareable_document()).options(defer(LibraryDocument.pages))


async def check_external_preference(session: AsyncSession) -> None:
    if not os.environ.get("REGDELTA_MCP_STATE"):
        return
    state = await session.get(WorkspaceState, "effective-mode")
    if state is not None and state.value.get("mode") != "auto":
        raise ToolError("External source access is disabled in this workspace.")


def document_out(row: LibraryDocument) -> dict:
    metadata = row.reviewed_metadata or {}
    return {
        "document_id": str(row.id),
        "title": metadata.get("title"),
        "reference": metadata.get("circular_number"),
        "regulator": metadata.get("regulator"),
        "issue_date": metadata.get("issue_date"),
        "effective_from": row.effective_from.isoformat() if row.effective_from else None,
        "effective_to": row.effective_to.isoformat() if row.effective_to else None,
        "version": metadata.get("version") or row.circular_version_number,
        "kind": row.kind,
        "classification": row.classification,
        "status": row.status,
        "sha256": row.sha256,
        "content_sha256": row.content_sha256,
        "embedding_revision": row.embedding_revision,
        "circular_id": row.circular_id,
        "policy_pack_id": row.policy_pack_id,
        "previous_document_id": str(row.previous_id) if row.previous_id else None,
        "previous_policy_pack_id": row.previous_policy_pack_id,
        "previous_circular_id": row.previous_circular_id,
        "indexed_items": row.item_count,
    }


async def eligible_sources(
    session: AsyncSession,
    circular_id: int,
    policy_pack_ids: tuple[int, ...] | None,
    as_of: date,
) -> tuple[LibraryDocument, list[LibraryDocument]]:
    await check_external_preference(session)
    base = approved_uploads().where(LibraryDocument.status == "ready")
    circular = await session.scalar(base.where(LibraryDocument.circular_id == circular_id))
    if circular is None or await circular_exclusion_reason(session, circular_id, as_of):
        raise ToolError("The requested circular is unavailable, unapproved or outside its period.")
    return circular, await eligible_policies(session, policy_pack_ids, as_of)


async def eligible_policies(
    session: AsyncSession, policy_pack_ids: tuple[int, ...] | None, as_of: date
) -> list[LibraryDocument]:
    """Approved manuals in force on a date: the selected ones, or every one."""
    await check_external_preference(session)
    query = approved_uploads().where(
        LibraryDocument.status == "ready",
        LibraryDocument.policy_pack_id.is_not(None),
        or_(LibraryDocument.effective_from.is_(None), LibraryDocument.effective_from <= as_of),
        or_(LibraryDocument.effective_to.is_(None), LibraryDocument.effective_to > as_of),
    )
    if policy_pack_ids:
        query = query.where(LibraryDocument.policy_pack_id.in_(policy_pack_ids))
    query = query.where(~inactive_policy_revision(LibraryDocument.policy_pack_id, as_of))
    policies = list(
        await session.scalars(
            query.order_by(LibraryDocument.policy_pack_id).limit(MAX_POLICY_PACKS + 1)
        )
    )
    if not policies or len(policies) > MAX_POLICY_PACKS:
        raise ToolError("Select an explicit set of up to 20 eligible, approved policy versions.")
    if policy_pack_ids and {row.policy_pack_id for row in policies} != set(policy_pack_ids):
        raise ToolError("A requested policy version is unavailable, unapproved or out of force.")
    names = {(row.reviewed_metadata or {}).get("title", "").casefold() for row in policies}
    if len(names) != len(policies):
        raise ToolError("Choose one dated version of each policy manual.")
    return policies


async def approved_run(
    session: AsyncSession, run_id: UUID, *, with_evidence: bool = False
) -> Assessment:
    assessment = await AssessmentRepository(session).get_by_run_id(run_id)
    if assessment is None:
        raise ToolError("Assessment unavailable.")
    ids = tuple((assessment.analysis or {}).get("policy_pack_ids") or [assessment.policy_pack_id])
    await eligible_sources(
        session, assessment.circular_id, ids, assessment.as_of_date or regulatory_today()
    )
    if historical_ids := (assessment.analysis or {}).get("external_historical_document_ids"):
        ids = {UUID(value) for value in historical_ids}
        approved = await session.scalars(
            approved_uploads().where(
                LibraryDocument.id.in_(ids),
                LibraryDocument.status == "ready",
            )
        )
        if {row.id for row in approved} != ids:
            raise ToolError("An assessment source version is no longer approved.")
    if with_evidence:
        analyses = await session.scalars(
            select(Finding.analysis).where(Finding.assessment_id == assessment.id)
        )
        circular_ids, policy_ids = set(), set()
        for analysis in analyses:
            for ref in (analysis or {}).get("prior_regulatory_evidence", []):
                circular_ids.add(ref["circular_id"])
            for ref in (analysis or {}).get("policy_evidence", []):
                if ref.get("historical") and ref.get("policy_pack_id") is not None:
                    policy_ids.add(ref["policy_pack_id"])
        if circular_ids or policy_ids:
            approved = list(
                await session.scalars(
                    approved_uploads().where(
                        LibraryDocument.status == "ready",
                        or_(
                            LibraryDocument.circular_id.in_(circular_ids),
                            LibraryDocument.policy_pack_id.in_(policy_ids),
                        ),
                    )
                )
            )
            if not circular_ids <= {row.circular_id for row in approved} or not policy_ids <= {
                row.policy_pack_id for row in approved
            }:
                raise ToolError("A cited historical source is no longer approved.")
    return assessment


def read_staged_pdf(filename: str, expected_sha256: str) -> bytes:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_. -]{0,173}\.pdf", filename, re.ASCII):
        raise ToolError("Use a staged PDF basename.")
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
        raise ToolError("Supply the staged PDF's SHA-256 from local storage.")
    folder = workspace_path() / "mcp-imports"
    if not private_path(folder, directory=True):
        raise ToolError("The local PDF staging directory is unavailable.")
    try:
        directory = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(os.open(filename, flags, dir_fd=directory), "rb") as stream:
                info = os.fstat(stream.fileno())
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != os.getuid()
                    or info.st_nlink != 1
                    or not 0 < info.st_size <= MAX_BYTES
                ):
                    raise ToolError("Choose an owner-controlled regular PDF under 10 MiB.")
                payload = stream.read(MAX_BYTES + 1)
        finally:
            os.close(directory)
    except OSError:
        raise ToolError("Unable to read the staged local PDF.") from None
    if len(payload) > MAX_BYTES or not payload.startswith(b"%PDF-"):
        raise ToolError("Choose a PDF under 10 MiB.")
    if hashlib.sha256(payload).hexdigest() != expected_sha256:
        raise ToolError("The staged PDF hash changed.")
    return payload


def _rejection(status: int, code: object) -> str:
    """Describe a refusal by status and stable code; response text never reaches the client."""
    code = code if isinstance(code, str) and re.fullmatch("[a-z_]{1,50}", code) else None
    if code is None and status in {404, 405}:
        reason = (
            "The application has no such endpoint ({}). Its version may differ from this client's."
        )
    elif status == 404:
        reason = "The application could not find that record ({})."
    elif status in {401, 403}:
        reason = "The application refused permission for this operation ({})."
    elif status == 409:
        reason = "The operation conflicts with the application's current state ({})."
    elif status == 429:
        reason = "The application is rate limited ({}). Try again later."
    elif status >= 500:
        reason = "The application failed internally ({}). Its own log has the details."
    else:
        reason = "The application rejected the request as invalid ({})."
    return reason.format(f"HTTP {status}" + (f", {code}" if code else ""))


async def _response_json(client: httpx.AsyncClient, method: str, path: str, **kwargs) -> dict:
    async with client.stream(method, path, **kwargs) as result:
        content = bytearray()
        async for block in result.aiter_bytes():
            if len(content) + len(block) > MAX_API_JSON:
                raise ToolError("The application response exceeds the MCP limit. Use the browser.")
            content.extend(block)
        try:
            body = json.loads(content)
        except ValueError:
            if not result.is_error:
                raise
            body = None
        if result.is_error:
            error = body.get("error") if isinstance(body, dict) else None
            error = error if isinstance(error, dict) else {}
            detail = error.get("detail")
            if error.get("code") == "assessment_in_progress" and isinstance(detail, dict):
                return {"run_id": detail.get("run_id"), "already_running": True}
            raise ToolError(_rejection(result.status_code, error.get("code")))
        if not isinstance(body, dict):
            raise ToolError("Unexpected application response.")
        return body


async def application(method: str, api_path: str, **kwargs) -> dict:
    workspace_path()
    base = os.environ.get("REGDELTA_API_URL", "")
    if not re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}", base):
        raise ToolError("The named demo API is unavailable.")
    try:
        async with httpx.AsyncClient(
            base_url=base, timeout=120, follow_redirects=False, trust_env=False
        ) as client:
            ready = await _response_json(client, "GET", "/api/ready")
            if (
                ready.get("service") != "regdelta"
                or ready.get("ready") is not True
                or ready.get("scope") != os.environ.get("REGDELTA_WORKSPACE")
                or ready.get("database") != get_settings().postgres_db
            ):
                raise ToolError("The running demo workspace does not match this client.")
            return await _response_json(client, method, api_path, **kwargs)
    except (httpx.HTTPError, ValueError):
        raise ToolError("The named demo API did not return a usable response.") from None
