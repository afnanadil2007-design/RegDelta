"""Source eligibility shared by discovery and date-scoped analysis."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, case, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.db.models.corpus import Circular, Paragraph, Supersession
from app.db.models.documents import LibraryDocument, archived_circular, inactive_circular_revision
from app.db.models.enums import REMOVES_FROM_FORCE


def regulatory_today() -> date:
    """Use the regulator's calendar for an omitted date."""
    return datetime.now(ZoneInfo("Asia/Kolkata")).date()


def circular_exclusion(
    day: date, *, allow_unknown_issue: bool = False, include_out_of_force: bool = False
) -> ColumnElement[str | None]:
    """Reason a circular cannot supply evidence on a date, or SQL NULL.

    Library intervals are half-open. A recorded removal continues to apply
    after its issuer is archived or its own effective period ends.
    """
    unavailable: tuple[tuple[ColumnElement[bool], str], ...] = (
        (archived_circular(Circular.id), "source_unavailable"),
        (Circular.issue_date > day, "future_circular"),
    )
    if not allow_unknown_issue:
        unavailable += ((Circular.issue_date.is_(None), "publication_date_unknown"),)
    if include_out_of_force:
        return case(*unavailable)

    issuer = aliased(Circular)
    edges = (
        select(
            Supersession.superseding_circular_id.label("issuer"),
            Supersession.superseded_circular_id.label("target"),
        )
        .join(issuer, issuer.id == Supersession.superseding_circular_id)
        .join(Paragraph, Paragraph.id == Supersession.evidence_paragraph_id)
        .where(
            Supersession.superseded_circular_id.is_not(None),
            Supersession.resolved.is_(True),
            Supersession.supersession_type.in_(REMOVES_FROM_FORCE),
            Supersession.effective_date_source.in_(("explicit_date", "issue_date_from_source")),
            Paragraph.circular_id == issuer.id,
            Supersession.effective_date <= day,
            issuer.issue_date <= day,
            ~exists().where(
                LibraryDocument.circular_id == issuer.id, LibraryDocument.effective_from > day
            ),
        )
        .distinct()
        .cte()
    )
    reach = select(edges.c.issuer.label("origin"), edges.c.target).cte(recursive=True)
    # UNION eliminates repeated pairs and terminates even when the data contains a cycle.
    reach = reach.union(
        select(reach.c.origin, edges.c.target)
        .select_from(reach)
        .join(edges, edges.c.issuer == reach.c.target)
    )
    cycles = select(reach.c.origin).where(reach.c.origin == reach.c.target)
    competing = select(edges.c.target).group_by(edges.c.target).having(func.count() > 1)
    blocked_targets = select(edges.c.target).where(edges.c.issuer.not_in(cycles))

    return case(
        *unavailable,
        (
            exists().where(
                LibraryDocument.circular_id == Circular.id,
                or_(LibraryDocument.effective_from > day, LibraryDocument.effective_to <= day),
            ),
            "source_outside_period",
        ),
        (inactive_circular_revision(Circular.id, day), "source_version_replaced"),
        (or_(Circular.id.in_(cycles), Circular.id.in_(competing)), "source_temporal_ambiguity"),
        (Circular.id.in_(blocked_targets), "source_superseded"),
    )


async def circular_exclusion_reason(
    session: AsyncSession, circular_id: int, day: date
) -> str | None:
    """Check a known circular before using it in an assessment."""
    return await session.scalar(select(circular_exclusion(day)).where(Circular.id == circular_id))
