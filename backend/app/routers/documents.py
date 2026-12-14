"""Local document library and bounded PDF upload."""

from __future__ import annotations

import asyncio
import os
from urllib.parse import unquote
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.core.errors import ApiError
from app.db.models.documents import LibraryDocument
from app.db.session import get_session
from app.routers.document_schemas import (
    DocumentCorrection,
    DocumentDeleteConfirmation,
    DocumentDetail,
    DocumentKind,
    DocumentList,
    DocumentRetention,
    DocumentReview,
    DocumentStatus,
    DocumentSummary,
)
from app.services import document_library as library
from app.services.pdf_upload_worker import MAX_BYTES, MAX_PAGES


def private_response(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(
    prefix="/documents", tags=["documents"], dependencies=[Depends(private_response)]
)
_upload_slots = asyncio.Semaphore(2)


@router.get("", response_model=DocumentList)
async def list_documents(
    kind: DocumentKind | None = None,
    status: DocumentStatus | None = None,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> DocumentList:
    conditions = []
    if kind:
        conditions.append(LibraryDocument.kind == kind)
    if status:
        conditions.append(LibraryDocument.status == status)
    total = await session.scalar(select(func.count(LibraryDocument.id)).where(*conditions))
    query = (
        select(LibraryDocument)
        .where(*conditions)
        .options(defer(LibraryDocument.pages))
        .order_by(LibraryDocument.created_at.desc(), LibraryDocument.id)
        .limit(limit)
        .offset(offset)
    )
    items = (await session.execute(query)).scalars()
    return DocumentList(
        items=[DocumentSummary.model_validate(row) for row in items], total=total or 0
    )


@router.post(
    "/preview",
    response_model=DocumentDetail,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}},
        },
    },
)
async def preview_pdf(
    request: Request,
    kind: DocumentKind,
    x_filename: str = Header(max_length=1200),
    session: AsyncSession = Depends(get_session),
    synthetic_consent: bool = False,
    public_consent: bool = False,
) -> DocumentDetail:
    """Stage a PDF for review. Maximum size 10 MiB and 80 pages."""
    if os.environ.get("REGDELTA_WORKSPACE") == "sample":
        raise ApiError(
            403,
            "workspace_read_only",
            "The sample library is fixed. Select a private workspace to upload documents.",
        )
    if (synthetic_consent or public_consent) and os.environ.get(
        "REGDELTA_WORKSPACE"
    ) != "synthetic":
        raise ApiError(403, "synthetic_scope_required", "Use the hosted upload workspace.")
    if public_consent and (synthetic_consent or kind != "circular"):
        raise ApiError(
            422, "classification_conflict", "Approve public sharing only for official circulars."
        )
    try:
        filename = unquote(x_filename, errors="strict")
    except UnicodeError:
        raise ApiError(422, "pdf_filename", "The filename is not valid UTF-8.") from None
    if (
        len(filename) > 180
        or not filename.lower().endswith(".pdf")
        or "/" in filename
        or "\\" in filename
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in filename)
        or request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        != "application/pdf"
    ):
        raise ApiError(415, "pdf_required", "Select a PDF file with a .pdf extension.")

    if request.headers.get("content-length", "0").isdigit():
        if int(request.headers.get("content-length", "0")) > MAX_BYTES:
            raise _size_limit()
    async with _upload_slots:
        body = bytearray()
        try:
            async with asyncio.timeout(30):
                async for chunk in request.stream():
                    if len(body) + len(chunk) > MAX_BYTES:
                        raise _size_limit()
                    body.extend(chunk)
        except TimeoutError:
            raise ApiError(
                408, "pdf_upload_timeout", "The upload timed out. Retry the file."
            ) from None
        document = await library.preview(
            session,
            kind,
            filename,
            bytes(body),
            classification="public"
            if public_consent
            else "synthetic"
            if synthetic_consent
            else "private",
        )
    return DocumentDetail.model_validate(document)


def _size_limit() -> ApiError:
    return ApiError(413, "pdf_size", f"Upload a PDF under 10 MiB and {MAX_PAGES} pages.")


@router.get("/{document_id}", response_model=DocumentDetail)
async def get_document(
    document_id: UUID, session: AsyncSession = Depends(get_session)
) -> DocumentDetail:
    return DocumentDetail.model_validate(await library.get_document(session, document_id))


@router.post("/{document_id}/review", response_model=DocumentDetail)
async def save_review(
    document_id: UUID, review: DocumentReview, session: AsyncSession = Depends(get_session)
) -> DocumentDetail:
    return DocumentDetail.model_validate(await library.save_review(session, document_id, review))


@router.post("/{document_id}/publish", response_model=DocumentDetail)
async def publish_document(
    document_id: UUID, review: DocumentReview, session: AsyncSession = Depends(get_session)
) -> DocumentDetail:
    return DocumentDetail.model_validate(await library.publish(session, document_id, review))


@router.post("/{document_id}/correct", response_model=DocumentDetail)
async def correct_document(
    document_id: UUID,
    correction: DocumentCorrection,
    session: AsyncSession = Depends(get_session),
) -> DocumentDetail:
    """Change an indexed document's details, keeping a record of what changed."""
    return DocumentDetail.model_validate(await library.correct(session, document_id, correction))


@router.post("/{document_id}/cancel", response_model=DocumentDetail)
async def cancel_document(
    document_id: UUID, session: AsyncSession = Depends(get_session)
) -> DocumentDetail:
    return DocumentDetail.model_validate(await library.cancel(session, document_id))


@router.post("/{document_id}/archive", response_model=DocumentDetail)
async def archive_document(
    document_id: UUID, session: AsyncSession = Depends(get_session)
) -> DocumentDetail:
    return DocumentDetail.model_validate(await library.archive(session, document_id))


@router.get("/{document_id}/retention", response_model=DocumentRetention)
async def preview_retention(
    document_id: UUID, session: AsyncSession = Depends(get_session)
) -> DocumentRetention:
    return await library.retention(session, document_id)


@router.delete("/{document_id}", status_code=204)
async def delete_draft(
    document_id: UUID,
    confirmation: DocumentDeleteConfirmation,
    session: AsyncSession = Depends(get_session),
) -> Response:
    await library.delete_draft(session, document_id, confirmation.confirm_sha256)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.get("/{document_id}/source")
async def download_original(
    document_id: UUID, session: AsyncSession = Depends(get_session)
) -> Response:
    raw = await session.scalar(
        select(LibraryDocument.raw_pdf).where(LibraryDocument.id == document_id)
    )
    if raw is None:
        raise ApiError(404, "source_missing", "The original PDF is unavailable.")
    return Response(
        content=raw,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="document-{document_id}.pdf"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'",
        },
    )
