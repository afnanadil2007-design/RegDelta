"""Review local PDF text and publish indexed sources in one transaction."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import sys
from collections import Counter
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.ai.extraction.chunking import chunk_paragraphs
from app.ai.extraction.citations import normalise_reference
from app.ai.extraction.rules import EXTRACTOR_NAME, extract_obligations_by_rule
from app.ai.extraction.segment import SegmentedParagraph, segment_pages
from app.ai.extraction.timing import stated_timing
from app.ai.retrieval.embeddings import embed_documents
from app.ai.retrieval.execution import run_embedding
from app.core.config import get_settings
from app.core.errors import ApiError
from app.core.logging import get_logger
from app.db.models.assessment import Assessment, ReportRevision
from app.db.models.corpus import Circular, Obligation, Paragraph
from app.db.models.documents import LibraryDocument
from app.db.models.enums import ExtractionMethod
from app.db.models.policy import PolicyClause, PolicyPack
from app.repositories.circulars import CircularRepository, ParagraphRepository
from app.repositories.citations import CitationRepository, SupersessionRepository
from app.repositories.obligations import ObligationRepository
from app.repositories.policy import PolicyRepository
from app.routers.document_schemas import (
    DocumentCorrection,
    DocumentKind,
    DocumentRetention,
    DocumentReview,
)
from app.services.citation_graph import GraphReport, build_graph_for_circular, source_lookup
from app.services.hosted_mode import lock_mode_update
from app.services.ingestion import _save_chunks, _save_paragraphs

log = get_logger("app.services.document_library")
_WORKER = Path(__file__).with_name("pdf_upload_worker.py")
_MUTABLE = {"review", "failed", "indexing"}
_PUBLISHED = {"ready", "partial"}
_INDEX_LEASE = timedelta(minutes=15)


@dataclass
class PreparedSource:
    canonical: str
    paragraphs: list[SegmentedParagraph]
    index_texts: list[str]
    item_count: int
    warnings: list[str]


@dataclass(frozen=True)
class ReviewedPredecessor:
    document_id: UUID | None = None
    circular: Circular | None = None
    policy_pack_id: int | None = None


async def extract_pdf(payload: bytes) -> dict[str, Any]:
    if not payload.startswith(b"%PDF-"):
        raise ApiError(415, "pdf_signature", "The file must contain a valid PDF signature.")
    if not payload.rstrip(b"\x00\t\n\f\r ").endswith(b"%%EOF"):
        raise ApiError(422, "pdf_incomplete", "The PDF is missing its end marker.")
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        str(_WORKER),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={"PATH": os.defpath, "LANG": "C.UTF-8"},
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(payload), timeout=15)
        extracted = json.loads(output)
    except (asyncio.CancelledError, TimeoutError) as exc:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
        await process.communicate()
        if isinstance(exc, asyncio.CancelledError):
            raise
        raise ApiError(422, "pdf_parse_limit", "This PDF took too long to parse.") from None
    except (UnicodeError, ValueError):
        raise ApiError(
            422, "pdf_parse_limit", "The PDF could not be read within parser limits."
        ) from None
    if extracted.get("error"):
        raise ApiError(422, "pdf_rejected", extracted["error"])
    return extracted


def _prepare(pages: list[dict[str, Any]], kind: str) -> PreparedSource:
    canonical, paragraphs = segment_pages(
        [(p["page_number"], p["text"], ExtractionMethod.TEXT, None) for p in pages]
    )
    if not paragraphs:
        raise ApiError(422, "pdf_no_text", "This PDF has no text layer. Upload a searchable PDF.")

    incomplete = [
        str(p["page_number"]) for p in pages if not p["text"].strip() or p.get("sparse_image_page")
    ]
    warnings = []
    if incomplete:
        warnings.append(f"Little or no text on pages {', '.join(incomplete)}. Check the original.")
    if kind == "policy":
        clauses = [p for p in paragraphs if p.para_number or len(p.text.split()) >= 5]
        if not clauses:
            raise ApiError(422, "policy_no_clauses", "No usable policy passages were extracted.")
        return PreparedSource(canonical, clauses, [p.text for p in clauses], len(clauses), warnings)

    unique_spans = {
        (p.char_start + item.char_start, p.char_start + item.char_end)
        for p in paragraphs
        for item in extract_obligations_by_rule(p.text)
    }
    if not unique_spans:
        warnings.append("No candidate obligations were found by the rule extractor.")
    return PreparedSource(
        canonical,
        paragraphs,
        [c.text for c in chunk_paragraphs(paragraphs)],
        len(unique_spans),
        warnings,
    )


async def get_document(
    session: AsyncSession, document_id: UUID, *, lock: bool = False
) -> LibraryDocument:
    query = select(LibraryDocument).where(LibraryDocument.id == document_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    document = (await session.execute(query)).scalar_one_or_none()
    if document is None:
        raise ApiError(404, "document_missing", "Document not found.")
    return document


async def _by_digest(
    session: AsyncSession, kind: DocumentKind, sha256: str
) -> LibraryDocument | None:
    query = select(LibraryDocument).where(
        LibraryDocument.kind == kind, LibraryDocument.sha256 == sha256
    )
    return (await session.execute(query)).scalar_one_or_none()


def _confirm_existing_classification(document: LibraryDocument, classification: str) -> None:
    if document.classification != classification:
        raise ApiError(
            409,
            "document_classification_conflict",
            f"These bytes already exist with {document.classification} classification. "
            "Open the existing version. Re-upload cannot change its consent.",
        )


async def preview(
    session: AsyncSession,
    kind: DocumentKind,
    filename: str,
    payload: bytes,
    *,
    classification: Literal["private", "synthetic", "public"] = "private",
) -> LibraryDocument:
    sha256 = hashlib.sha256(payload).hexdigest()
    existing = await _by_digest(session, kind, sha256)
    if existing is not None:
        _confirm_existing_classification(existing, classification)
        if existing.status != "canceled":
            return existing
    await session.rollback()
    extracted = await extract_pdf(payload)
    pages = extracted["pages"]
    prepared = _prepare(pages, kind)
    if len(prepared.index_texts) > 500:
        raise ApiError(
            422, "pdf_index_limit", "Split this PDF into fewer than 500 passages per file."
        )
    row = insert(LibraryDocument).values(
        kind=kind,
        classification=classification,
        filename=filename,
        sha256=sha256,
        content_sha256=hashlib.sha256(prepared.canonical.encode()).hexdigest(),
        parser_version=extracted["parser_version"],
        status="review",
        raw_pdf=payload,
        pages=pages,
        page_count=len(pages),
        warnings=prepared.warnings,
        item_count=prepared.item_count,
    )
    restored_fields = (
        "filename",
        "raw_pdf",
        "pages",
        "page_count",
        "warnings",
        "item_count",
        "parser_version",
        "content_sha256",
        "status",
    )
    await session.execute(
        row.on_conflict_do_update(
            constraint="uq_library_document_digest",
            set_={name: getattr(row.excluded, name) for name in restored_fields},
            where=LibraryDocument.status == "canceled",
        )
    )
    await session.commit()
    document = await _by_digest(session, kind, sha256)
    assert document is not None
    _confirm_existing_classification(document, classification)
    return document


# "X/2026/1. Issued 1 October 2026." is a header line, not a reference.
_HOLDS_DATE_LINE = re.compile(
    r"[.;,|][ \t]*(?:issued|issue date|date of issue|effective|in force from)\b.*\d{4}",
    re.IGNORECASE,
)


def _require_reference_only(number: str | None) -> None:
    if _HOLDS_DATE_LINE.search(number or ""):
        raise ApiError(
            422,
            "circular_number_has_dates",
            "The circular number also holds a date. Keep only the reference; "
            "the dates have their own fields.",
        )


async def _validate_review(
    session: AsyncSession, document: LibraryDocument, review: DocumentReview
) -> ReviewedPredecessor:
    if document.kind == "circular":
        if document.classification == "public" and not review.source_url:
            raise ApiError(
                422,
                "public_source_required",
                "Record the official SEBI HTTPS source before publishing.",
            )
        return await _validate_circular_review(session, document, review)

    if (
        not review.version
        or review.circular_number
        or review.issue_date
        or review.regulator
        or review.previous_circular_id
    ):
        raise ApiError(422, "policy_metadata", "Enter a policy title and version.")
    candidates = (
        (
            await session.execute(
                select(PolicyPack).where(func.lower(PolicyPack.name) == review.title.lower())
            )
        )
        .scalars()
        .all()
    )
    if any(pack.version.casefold() == review.version.casefold() for pack in candidates):
        raise ApiError(409, "policy_exists", "This policy title and version already exist.")
    if not candidates and not (review.previous_id or review.previous_policy_pack_id):
        return ReviewedPredecessor()

    previous_pack_id = review.previous_policy_pack_id
    if review.previous_id:
        previous_pack_id = (await get_document(session, review.previous_id)).policy_pack_id
    if previous_pack_id is None or not any(pack.id == previous_pack_id for pack in candidates):
        raise ApiError(422, "policy_previous_version", "Select a previous version of this policy.")
    previous = (
        await session.execute(
            select(LibraryDocument)
            .options(defer(LibraryDocument.pages))
            .where(LibraryDocument.policy_pack_id == previous_pack_id)
        )
    ).scalar_one_or_none()
    successor = (
        await session.execute(
            select(LibraryDocument.id)
            .where(LibraryDocument.previous_policy_pack_id == previous_pack_id)
            .limit(1)
        )
    ).scalar_one_or_none()
    if successor is not None:
        raise ApiError(409, "policy_version_branch", "Select the latest version of this policy.")
    if review.effective_from:
        latest_effective = await session.scalar(
            select(func.max(LibraryDocument.effective_from)).where(
                LibraryDocument.policy_pack_id.in_([pack.id for pack in candidates])
            )
        )
        if latest_effective and review.effective_from <= latest_effective:
            raise ApiError(
                422, "policy_version_date", "The new effective date must follow the previous one."
            )
    return ReviewedPredecessor(
        document_id=previous.id if previous else None, policy_pack_id=previous_pack_id
    )


async def _validate_circular_review(
    session: AsyncSession, document: LibraryDocument, review: DocumentReview
) -> ReviewedPredecessor:
    number = normalise_reference(review.circular_number or "")
    if not number or review.version or review.previous_id or review.previous_policy_pack_id:
        raise ApiError(422, "circular_metadata", "Enter a usable circular number.")
    _require_reference_only(review.circular_number)

    rows = await session.execute(
        select(
            Circular.id, Circular.circular_number, Circular.checksum, Circular.source_version_number
        ).order_by(Circular.source_version_number.desc(), Circular.id)
    )
    matching = []
    for row in rows:
        if row.checksum == document.sha256:
            raise ApiError(
                409,
                "circular_duplicate_file",
                "This original is already indexed.",
                {"circular_id": row.id, "circular_version_number": row.source_version_number},
            )
        if normalise_reference(row.circular_number) == number:
            matching.append(row)
    if not matching and not review.previous_circular_id:
        return ReviewedPredecessor()
    if not matching:
        raise ApiError(422, "circular_previous_version", "Select a version with the same number.")
    if len({row.circular_number for row in matching}) > 1:
        raise ApiError(
            409,
            "circular_number_ambiguous",
            "More than one stored identity normalizes to this number. Their sources are retained.",
        )
    latest = matching[0]
    if review.previous_circular_id != latest.id:
        raise ApiError(
            409,
            "circular_exists",
            "This number is already indexed. Confirm the latest version as the predecessor.",
            {"circular_id": latest.id, "circular_version_number": latest.source_version_number},
        )
    if not review.effective_from or not review.issue_date:
        raise ApiError(
            422,
            "circular_version_dates",
            "Confirm the issue and effective dates of the revision before indexing.",
        )
    previous = await session.get(Circular, latest.id)
    assert previous is not None
    predecessor = (
        await session.execute(
            select(LibraryDocument.id, LibraryDocument.effective_from).where(
                LibraryDocument.circular_id == latest.id
            )
        )
    ).one_or_none()
    new_cutover = max(review.issue_date, review.effective_from)
    old_anchor = max(
        (
            d
            for d in (previous.issue_date, predecessor.effective_from if predecessor else None)
            if d
        ),
        default=None,
    )
    if old_anchor and new_cutover <= old_anchor:
        raise ApiError(
            422, "circular_version_order", "The revision must take effect after its predecessor."
        )
    if review.effective_to and review.effective_to <= new_cutover:
        raise ApiError(
            422, "circular_version_period", "The version must be in force after its issue date."
        )
    return ReviewedPredecessor(
        document_id=predecessor.id if predecessor else None, circular=previous
    )


async def _index_circular(
    session: AsyncSession,
    document: LibraryDocument,
    review: DocumentReview,
    source: PreparedSource,
    vectors: list[list[float]],
    previous: Circular | None,
) -> int:
    assert review.circular_number is not None
    circular = await CircularRepository(session).add(
        Circular(
            circular_number=previous.circular_number if previous else review.circular_number,
            source_version_number=previous.source_version_number + 1 if previous else 1,
            title=review.title,
            issue_date=review.issue_date,
            department=review.department,
            source_url=review.source_url,
            full_text=source.canonical,
            page_count=document.page_count,
            checksum=document.sha256,
        )
    )
    paragraphs = await _save_paragraphs(session, circular.id, source.paragraphs)
    chunks = await _save_chunks(session, circular.id, source.paragraphs, paragraphs)
    for chunk, vector in zip(chunks, vectors, strict=True):
        chunk.embedding = vector
    await _index_obligations(session, circular.id, paragraphs)

    lookup, _ = await source_lookup(session)
    # A document-level reviewed date does not establish a specific edge's effective date.
    await build_graph_for_circular(
        session,
        circular.id,
        lookup,
        {},
        GraphReport(),
        own_number=normalise_reference(circular.circular_number),
        issue_date=circular.issue_date,
    )
    return circular.id


async def _index_obligations(
    session: AsyncSession, circular_id: int, paragraphs: list[Paragraph]
) -> None:
    rows: dict[tuple[int, int], Obligation] = {}
    for paragraph in paragraphs:
        for item in extract_obligations_by_rule(paragraph.text):
            start = paragraph.char_start + item.char_start
            end = paragraph.char_start + item.char_end
            timing = stated_timing(item.text)
            rows[start, end] = Obligation(
                # A retention period is not a deadline, and there is no column for it.
                deadline=next((d for d in timing.deadline if len(d) <= 255), None),
                condition="; ".join(timing.condition) or None,
                circular_id=circular_id,
                paragraph_id=paragraph.id,
                text=item.text,
                actor=item.actor,
                action=item.action,
                modality=item.modality,
                char_start=start,
                char_end=end,
                extractor=EXTRACTOR_NAME,
            )
    await ObligationRepository(session).add_all(list(rows.values()))


async def _index_policy(
    session: AsyncSession,
    review: DocumentReview,
    source: PreparedSource,
    vectors: list[list[float]],
) -> int:
    assert review.version is not None
    repo = PolicyRepository(session)
    pack = await repo.add_pack(
        PolicyPack(
            name=review.title, version=review.version, description=review.scope, is_synthetic=False
        )
    )
    counts = Counter(p.para_number for p in source.paragraphs)
    rows = []
    for index, (p, vector) in enumerate(zip(source.paragraphs, vectors, strict=True)):
        number = p.para_number
        if not number or counts[number] > 1:
            number = f"p{p.page_number}-{p.order_index + 1}"
        rows.append(
            PolicyClause(
                policy_pack_id=pack.id,
                order_index=index,
                clause_number=number,
                heading_path=p.heading_path,
                text=p.text,
                char_start=p.char_start,
                char_end=p.char_end,
                embedding=vector,
            )
        )
    await repo.add_clauses(rows)
    return pack.id


async def _record_failure(
    session: AsyncSession, document_id: UUID, token: UUID, reason: str
) -> None:
    await session.rollback()
    document = await get_document(session, document_id, lock=True)
    if document.attempt == token:
        document.attempt = None
        document.status = "failed"
        document.error = reason
    await session.commit()


async def save_review(
    session: AsyncSession, document_id: UUID, review: DocumentReview
) -> LibraryDocument:
    document = await get_document(session, document_id, lock=True)
    if document.status not in {"review", "failed"}:
        raise ApiError(409, "document_review_locked", "Only an unpublished draft can be edited.")
    await _validate_review(session, document, review)
    document.reviewed_metadata = review.model_dump(mode="json")
    await session.commit()
    return document


async def publish(
    session: AsyncSession, document_id: UUID, review: DocumentReview
) -> LibraryDocument:
    document = await get_document(session, document_id, lock=True)
    body = review.model_dump(mode="json")
    if document.status in _PUBLISHED and document.reviewed_metadata is not None:
        saved = DocumentReview.model_validate(document.reviewed_metadata)
        if saved.model_dump(mode="json") == body:
            return document
    if document.status not in _MUTABLE:
        raise ApiError(409, "document_immutable", "This version cannot be republished.")

    now = datetime.now(UTC)
    if (
        document.status == "indexing"
        and document.started_at
        and now - document.started_at < _INDEX_LEASE
    ):
        raise ApiError(409, "document_indexing", "Indexing is still in progress.")
    if document.warnings and not review.accept_partial:
        raise ApiError(
            422, "document_partial_review", "Confirm the extraction warnings before indexing."
        )
    await _validate_review(session, document, review)
    prepared = _prepare(document.pages, document.kind)
    token = uuid4()
    document.attempt = token
    document.started_at = now
    document.reviewed_metadata = body
    document.status = "indexing"
    document.error = None
    await session.commit()

    try:
        vectors = await run_embedding(embed_documents, prepared.index_texts)
        document = await get_document(session, document_id, lock=True)
        if document.attempt != token:
            raise ApiError(
                409, "document_index_interrupted", "This indexing attempt was canceled or replaced."
            )
        await CircularRepository(session).lock_corpus_writes()
        previous = await _validate_review(session, document, review)
        if document.kind == "circular":
            document.circular_id = await _index_circular(
                session, document, review, prepared, vectors, previous.circular
            )
        else:
            document.policy_pack_id = await _index_policy(session, review, prepared, vectors)
        document.previous_id = previous.document_id
        document.previous_circular_id = previous.circular.id if previous.circular else None
        document.previous_policy_pack_id = previous.policy_pack_id
        document.effective_from = review.effective_from
        document.effective_to = review.effective_to
        document.attempt = None
        document.indexed_at = datetime.now(UTC)
        document.embedding_revision = get_settings().embedding_model_revision
        document.status = "partial" if document.warnings else "ready"
        await session.flush()
        await session.refresh(document, ["circular_version_number"])
        await session.commit()
    except ApiError as exc:
        await _record_failure(session, document_id, token, exc.message)
        raise
    except IntegrityError:
        message = "Another upload has already published this version."
        await _record_failure(session, document_id, token, message)
        raise ApiError(409, "document_publish_conflict", message) from None
    except Exception as exc:
        message = "Indexing failed. Check local model readiness, then retry this draft."
        log.warning("document.indexing_failed", extra={"error_type": type(exc).__name__})
        await _record_failure(session, document_id, token, message)
        raise ApiError(503, "document_index_failed", message) from None
    return document


async def correct(
    session: AsyncSession, document_id: UUID, correction: DocumentCorrection
) -> LibraryDocument:
    """Change an indexed document's details without uploading it again.

    The source text, spans, vectors and version links are untouched, and finished
    assessments keep what they recorded. Every change is kept on the document.
    """
    await CircularRepository(session).lock_corpus_writes()
    document = await get_document(session, document_id, lock=True)
    if document.status not in _PUBLISHED or document.reviewed_metadata is None:
        raise ApiError(409, "document_not_indexed", "Only an indexed document can be corrected.")
    saved = DocumentReview.model_validate(document.reviewed_metadata)
    updated = saved.model_copy(update=correction.model_dump())
    before, after = saved.model_dump(mode="json"), updated.model_dump(mode="json")
    changed = {
        name: [before[name], after[name]]
        for name in DocumentCorrection.model_fields
        if before[name] != after[name]
    }
    if document.kind == "circular":
        changed |= await _correct_circular(session, document, saved, updated)
    else:
        await _correct_policy(session, document, saved, updated)
    if changed:
        now = datetime.now(UTC)
        document.reviewed_metadata = after
        document.effective_from = updated.effective_from
        document.effective_to = updated.effective_to
        document.corrections = [*document.corrections, {"at": now.isoformat(), "changed": changed}]
        document.corrected_at = now
    await session.commit()
    return document


async def _correct_circular(
    session: AsyncSession,
    document: LibraryDocument,
    saved: DocumentReview,
    updated: DocumentReview,
) -> dict[str, list[int]]:
    number = normalise_reference(updated.circular_number or "")
    if not number:
        raise ApiError(422, "circular_metadata", "Enter a usable circular number.")
    if document.classification == "public" and not updated.source_url:
        raise ApiError(
            422, "public_source_required", "Record the official SEBI HTTPS source first."
        )
    assert document.circular_id is not None
    circular = await session.get(Circular, document.circular_id)
    assert circular is not None
    successor = await session.scalar(
        select(LibraryDocument)
        .options(defer(LibraryDocument.pages))
        .where(LibraryDocument.previous_circular_id == circular.id)
    )
    renumbered = normalise_reference(saved.circular_number or "") != number
    # A record stored this way stays editable, so that it can be put right.
    if updated.circular_number != saved.circular_number:
        _require_reference_only(updated.circular_number)
    if renumbered:
        if successor is not None or document.previous_circular_id is not None:
            raise ApiError(
                409,
                "circular_number_fixed",
                "Versions of one circular share its number, so it cannot be changed here.",
            )
        rows = await session.execute(
            select(Circular.id, Circular.circular_number).where(Circular.id != circular.id)
        )
        if any(normalise_reference(row.circular_number) == number for row in rows):
            raise ApiError(409, "circular_exists", "Another circular already has this number.")

    cutover = max(filter(None, (updated.issue_date, updated.effective_from)), default=None)
    moved = (saved.issue_date, saved.effective_from) != (updated.issue_date, updated.effective_from)
    if moved and (successor is not None or document.previous_circular_id is not None):
        if not updated.issue_date or not updated.effective_from:
            raise ApiError(
                422, "circular_version_dates", "A circular version needs both of its dates."
            )
        if document.previous_circular_id is not None:
            previous = await session.get(Circular, document.previous_circular_id)
            previous_from = await session.scalar(
                select(LibraryDocument.effective_from).where(
                    LibraryDocument.circular_id == document.previous_circular_id
                )
            )
            assert previous is not None and cutover is not None
            anchor = max(filter(None, (previous.issue_date, previous_from)), default=None)
            if anchor and cutover <= anchor:
                raise ApiError(
                    422,
                    "circular_version_order",
                    "The revision must take effect after its predecessor.",
                )
        if successor is not None and successor.circular_id is not None:
            later = await session.get(Circular, successor.circular_id)
            assert later is not None and cutover is not None
            limit = max(filter(None, (later.issue_date, successor.effective_from)), default=None)
            if limit and cutover >= limit:
                raise ApiError(
                    422,
                    "circular_version_order",
                    "This version must take effect before its successor.",
                )
    if updated.effective_to and cutover and updated.effective_to <= cutover:
        raise ApiError(
            422, "circular_version_period", "The version must be in force after its issue date."
        )

    reissued = circular.issue_date != updated.issue_date
    circular.title = updated.title
    circular.department = updated.department
    circular.issue_date = updated.issue_date
    if renumbered:
        assert updated.circular_number is not None
        circular.circular_number = updated.circular_number
    await session.flush()
    if renumbered or reissued:
        await CitationRepository(session).delete_from(circular.id)
        await SupersessionRepository(session).delete_from(circular.id)
        lookup, _ = await source_lookup(session)
        await build_graph_for_circular(
            session,
            circular.id,
            lookup,
            {},
            GraphReport(),
            own_number=normalise_reference(circular.circular_number),
            issue_date=circular.issue_date,
        )
    return await _reread_obligations(session, document, circular.id)


async def _reread_obligations(
    session: AsyncSession, document: LibraryDocument, circular_id: int
) -> dict[str, list[int]]:
    """Apply the current extraction rules while nothing has been assessed against them."""
    assessed = await session.scalar(
        select(func.count(Assessment.id)).where(Assessment.circular_id == circular_id)
    )
    if assessed:
        return {}
    repo = ObligationRepository(session)
    current = sorted(
        (row.char_start, row.char_end, row.extractor)
        for row in await repo.list_for_circular(circular_id)
    )
    paragraphs = await ParagraphRepository(session).list_for_circular(circular_id)
    fresh = sorted(
        (
            paragraph.char_start + item.char_start,
            paragraph.char_start + item.char_end,
            EXTRACTOR_NAME,
        )
        for paragraph in paragraphs
        for item in extract_obligations_by_rule(paragraph.text)
    )
    if current == fresh:
        return {}
    await repo.delete_for_circular(circular_id)
    await _index_obligations(session, circular_id, paragraphs)
    document.item_count = len(fresh)
    return {"obligations": [len(current), len(fresh)]}


async def _correct_policy(
    session: AsyncSession,
    document: LibraryDocument,
    saved: DocumentReview,
    updated: DocumentReview,
) -> None:
    if updated.circular_number or updated.issue_date or updated.regulator:
        raise ApiError(422, "policy_metadata", "A policy has no circular number or issue date.")
    assert document.policy_pack_id is not None
    pack = await session.get(PolicyPack, document.policy_pack_id)
    assert pack is not None
    successor = await session.scalar(
        select(LibraryDocument)
        .options(defer(LibraryDocument.pages))
        .where(LibraryDocument.previous_policy_pack_id == pack.id)
        .order_by(LibraryDocument.effective_from)
        .limit(1)
    )
    if updated.title != saved.title:
        if successor is not None or document.previous_policy_pack_id is not None:
            raise ApiError(
                409,
                "policy_title_fixed",
                "Versions of one policy share its title, so it cannot be changed here.",
            )
        clash = await session.scalar(
            select(PolicyPack.id).where(
                PolicyPack.id != pack.id,
                func.lower(PolicyPack.name) == updated.title.lower(),
            )
        )
        if clash is not None:
            raise ApiError(409, "policy_exists", "Another policy already has this title.")
    if updated.effective_from != saved.effective_from:
        earlier = None
        if document.previous_policy_pack_id is not None:
            earlier = await session.scalar(
                select(LibraryDocument.effective_from).where(
                    LibraryDocument.policy_pack_id == document.previous_policy_pack_id
                )
            )
        start = updated.effective_from
        if (earlier and (not start or start <= earlier)) or (
            successor is not None
            and successor.effective_from
            and (not start or start >= successor.effective_from)
        ):
            raise ApiError(
                422, "policy_version_date", "Keep the versions of this policy in date order."
            )
    pack.name = updated.title
    pack.description = updated.scope


async def cancel(session: AsyncSession, document_id: UUID) -> LibraryDocument:
    document = await get_document(session, document_id, lock=True)
    if document.status == "canceled":
        return document
    if document.status not in _MUTABLE:
        raise ApiError(
            409, "document_published", "Archive a published document to retain its evidence."
        )
    document.raw_pdf = None
    document.pages = []
    document.warnings = []
    document.reviewed_metadata = None
    document.content_sha256 = None
    document.error = None
    document.attempt = None
    document.started_at = None
    document.page_count = 0
    document.item_count = 0
    document.status = "canceled"
    await session.commit()
    return document


async def archive(session: AsyncSession, document_id: UUID) -> LibraryDocument:
    document = await get_document(session, document_id, lock=True)
    if document.status == "archived":
        return document
    if document.status not in _PUBLISHED:
        raise ApiError(409, "document_not_indexed", "Only a published document can be archived.")
    await lock_mode_update(session)
    document.status = "archived"
    document.archived_at = datetime.now(UTC)
    await session.commit()
    return document


async def retention(session: AsyncSession, document_id: UUID) -> DocumentRetention:
    document = await get_document(session, document_id)
    assessments = reports = 0
    filters = []
    if document.circular_id is not None:
        filters.append(Assessment.circular_id == document.circular_id)
    if document.policy_pack_id is not None:
        filters.append(
            or_(
                Assessment.policy_pack_id == document.policy_pack_id,
                Assessment.analysis.contains({"policy_pack_ids": [document.policy_pack_id]}),
            )
        )
    if filters:
        assessments = (await session.scalar(select(func.count(Assessment.id)).where(*filters))) or 0
        reports = (
            await session.scalar(
                select(func.count(ReportRevision.id))
                .join(Assessment, ReportRevision.assessment_id == Assessment.id)
                .where(*filters)
            )
        ) or 0
    if filters or document.status in _PUBLISHED | {"archived"}:
        return DocumentRetention(
            archive_allowed=document.status in _PUBLISHED,
            delete_allowed=False,
            assessments=assessments,
            reports=reports,
            reason="Published sources are retained for pinned evidence. Archive hides new results.",
        )
    allowed = document.status in {"review", "failed", "canceled"}
    return DocumentRetention(
        archive_allowed=False,
        delete_allowed=allowed,
        assessments=0,
        reports=0,
        reason="Deletion removes the draft and its original."
        if allowed
        else "Cancel active indexing before deleting this draft.",
    )


async def delete_draft(session: AsyncSession, document_id: UUID, confirm_sha256: str) -> None:
    document = await get_document(session, document_id, lock=True)
    if document.sha256 != confirm_sha256:
        raise ApiError(
            409, "document_delete_mismatch", "Confirm the current original before deleting."
        )
    if (
        document.status not in {"review", "failed", "canceled"}
        or document.circular_id is not None
        or document.policy_pack_id is not None
    ):
        raise ApiError(
            409, "document_delete_locked", "Only an unpublished, idle draft can be deleted."
        )
    await session.delete(document)
    await session.commit()
